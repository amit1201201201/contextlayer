"""Coded-app operations (plan 4.2): what deleting and the dev sandbox expiry take out of Azure, and nothing more."""
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import HTTPException

from conftest import requires_agentcore_api, run_async


@pytest.fixture
def azure_calls(monkeypatch):
    """Record every removal call instead of making it; the app has parts in dev, uat and prod."""
    from agentcore.services.coded_apps import azure

    calls = []
    app = SimpleNamespace(id=uuid4(), name="hr-assist")
    parts = [{"name": f"hr-assist-api-{e}", "tags": {"helix-app-id": str(app.id), "helix-env": e}}
             for e in ("dev", "uat", "prod")]

    async def container_apps(app_id, env=None):
        return [p for p in parts if env is None or p["tags"]["helix-env"] == env]

    def recorder(name, result):
        async def call(arg):
            calls.append((name, arg))
            return result
        return call

    async def nothing(*_args, **_kwargs):   # no jobs or queues in this app (6.1 parts have their own checks)
        return []

    monkeypatch.setattr(azure, "container_apps", container_apps)
    monkeypatch.setattr(azure, "jobs", nothing)
    monkeypatch.setattr(azure, "queues", nothing)
    monkeypatch.setattr(azure, "delete_container_app", recorder("container", None))
    monkeypatch.setattr(azure, "delete_identity", recorder("identity", True))
    monkeypatch.setattr(azure, "delete_secrets", recorder("secrets", ["ca-x-uat-db"]))
    monkeypatch.setattr(azure, "delete_repositories", recorder("repos", ["apps/x/hr-assist-api"]))
    monkeypatch.setattr(azure, "delete_blobs", recorder("blobs", 3))
    monkeypatch.setattr(azure, "remove_redirect_uris", recorder("callbacks", []))
    return app, calls


@requires_agentcore_api
def test_dev_expiry_removes_only_the_dev_containers(azure_calls):
    from agentcore.services.coded_apps import pipeline

    app, calls = azure_calls
    removed = run_async(pipeline.remove(app, ["dev"]))
    assert calls == [("container", "hr-assist-api-dev")]       # no identity, secret, image or source touched
    assert removed == ["container app hr-assist-api-dev"]


@requires_agentcore_api
def test_delete_removes_everything_the_app_owns(azure_calls):
    from agentcore.services.coded_apps import pipeline

    app, calls = azure_calls
    run_async(pipeline.remove(app))
    kinds = [k for k, _ in calls]
    assert kinds.count("container") == 3 and kinds.count("identity") == 3
    assert ("secrets", f"ca-{app.id.hex}-") in calls                  # only this app's secrets
    assert ("repos", f"apps/{app.id.hex[:12]}/") in calls
    assert ("blobs", f"apps/{app.id}/") in calls
    assert ("callbacks", ["https://hr-assist-dev.", "https://hr-assist-uat.", "https://hr-assist-prod."]) in calls


@requires_agentcore_api
def test_delete_needs_the_name_typed(monkeypatch):
    from agentcore.api import coded_apps
    from agentcore.services.database.models.coded_app.model import CodedApp

    app = CodedApp(id=uuid4(), name="hr-assist", org_id=uuid4())

    class Session:
        async def get(self, cls, key):
            return app

    async def must_not_run(*_a, **_k):
        raise AssertionError("nothing may be removed without the name")

    monkeypatch.setattr(coded_apps.pipeline, "remove", must_not_run)
    root = SimpleNamespace(id=uuid4(), role="root")
    with pytest.raises(HTTPException) as refused:
        run_async(coded_apps.delete_app(app.id, Session(), root, confirm="hr-asist"))
    assert refused.value.status_code == 400 and "confirm=hr-assist" in refused.value.detail


@requires_agentcore_api
def test_the_organisation_vcpu_quota(monkeypatch):
    """Other apps' live environments count; the environment being replaced does not; UAT is capped at 10 replicas."""
    from agentcore.api import coded_apps
    from agentcore.services.coded_apps import pipeline
    from agentcore.services.database.models.coded_app.model import CodedApp, CodedAppVersion

    def manifest(size, replicas):
        return {"name": "quota-test", "services": {"api": {"path": "api", "size": size, "max-replicas": replicas}}}

    app, other = CodedApp(id=uuid4(), name="hr", org_id=uuid4()), uuid4()
    live = [(SimpleNamespace(app_id=other, environment="prod"), manifest("M", 2)),     # 2 vCPU
            (SimpleNamespace(app_id=app.id, environment="uat"), manifest("L", 10))]    # replaced: not counted

    class Session:
        async def exec(self, _query):
            return SimpleNamespace(all=lambda: live)

    from agenthelix.spec import Manifest
    assert pipeline.full_scale_vcpu(Manifest.model_validate(manifest("S", 30)), "uat") == 5.0   # 0.5 x capped 10
    monkeypatch.setenv("CODED_APPS_ORG_MAX_VCPU", "4")
    run_async(coded_apps._check_vcpu(Session(), app, "uat", CodedAppVersion(manifest=manifest("M", 2))))  # 2 + 2
    with pytest.raises(HTTPException) as over:
        run_async(coded_apps._check_vcpu(Session(), app, "uat", CodedAppVersion(manifest=manifest("M", 3))))  # 2 + 3
    assert over.value.status_code == 409 and "needs 3 vCPU" in over.value.detail and "2 of 4" in over.value.detail


@requires_agentcore_api
def test_secrets_are_deleted_and_recovered_with_the_async_clients_own_waiting(monkeypatch):
    """azure-keyvault's async client waits inside delete/recover and returns the result, which has no .wait()."""
    from azure.core.exceptions import ResourceExistsError

    from agentcore.services.coded_apps import azure

    calls = []

    class Vault:
        exists = True

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            return False

        async def delete_secret(self, name):
            calls.append(("delete", name))
            return SimpleNamespace(name=name)          # a DeletedSecret: no .wait()

        async def recover_deleted_secret(self, name):
            calls.append(("recover", name))
            return SimpleNamespace(name=name)

        async def set_secret(self, name, value):
            if Vault.exists:
                Vault.exists = False
                raise ResourceExistsError("soft-deleted")
            calls.append(("set", name))

    monkeypatch.setattr(azure, "_vault", Vault)
    run_async(azure.delete_secret("ca-x-uat-db"))
    run_async(azure.set_secret("ca-x-uat-db", "v"))
    assert calls == [("delete", "ca-x-uat-db"), ("recover", "ca-x-uat-db"), ("set", "ca-x-uat-db")]
