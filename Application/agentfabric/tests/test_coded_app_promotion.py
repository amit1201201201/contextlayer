"""PROD promotion of coded apps (plan 4.1): PROD runs the UAT digests, and nothing reaches it without the approver --
except an admin's own release (root, super admin, the app's department admin), as for agents.

The session stand-in answers each query with the rows given for its table; filtering is the real code's job
and is covered end to end in the browser and CLI checks.
"""
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import HTTPException

from conftest import requires_agentcore_api, run_async


class Rows:
    def __init__(self, rows):
        self.rows = rows

    def first(self):
        return self.rows[0] if self.rows else None

    def all(self):
        return self.rows


class Session:
    def __init__(self, objects, rows):
        self.objects, self.rows, self.added, self.committed = objects, rows, [], False

    async def get(self, cls, key):
        return self.objects.get((cls.__name__, key))

    async def exec(self, query):
        return Rows(self.rows.get(query.column_descriptions[0]["entity"].__name__, []))

    def add(self, obj):
        self.added.append(obj)

    async def commit(self):
        self.committed = True


def _world(digest="sha256:aaa"):
    from agentcore.services.database.models.coded_app.model import (
        CodedApp, CodedAppPromotion, CodedAppService, CodedAppVersion)

    approver, developer = SimpleNamespace(id=uuid4(), role="department_admin"), SimpleNamespace(id=uuid4(), role="developer")
    app = CodedApp(id=uuid4(), name="hr-assist", org_id=uuid4())
    version = CodedAppVersion(id=uuid4(), app_id=app.id, number=3,
                              manifest={"name": "hr-assist", "services": {"api": {"path": "api"}}})
    request = CodedAppPromotion(id=uuid4(), app_id=app.id, version_id=version.id, org_id=app.org_id,
                                digests={"api": "sha256:aaa"}, access=[{"email": "a@x.io", "object_id": "o1"}],
                                requested_by=developer.id, request_to=approver.id)
    session = Session(
        {("CodedAppPromotion", request.id): request, ("CodedApp", app.id): app, ("CodedAppVersion", version.id): version},
        {"CodedAppService": [CodedAppService(version_id=version.id, kind="service", name="api",
                                             image_digest=digest, status="built")]})
    return session, request, approver, developer


@pytest.fixture
def started(monkeypatch):
    from agentcore.api import coded_apps

    async def quiet(*_a, **_k):
        return None

    monkeypatch.setattr(coded_apps, "upsert_approval_notification", quiet)
    runs = []
    monkeypatch.setattr(coded_apps.pipeline, "start", runs.append)
    return runs


@requires_agentcore_api
def test_only_the_approver_decides(started):
    from agentcore.api import coded_apps

    session, request, _, developer = _world()
    with pytest.raises(HTTPException) as refused:
        run_async(coded_apps.decide(session, developer, str(request.id), True, "looks good"))
    assert refused.value.status_code == 403
    assert request.decision is None and started == []


@requires_agentcore_api
def test_approval_deploys_the_uat_digests_to_prod_with_the_requested_access(started):
    from agentcore.api import coded_apps

    session, request, approver, _ = _world()
    done = run_async(coded_apps.decide(session, approver, str(request.id), True, "tested in UAT"))
    deployment = next(o for o in session.added if type(o).__name__ == "CodedAppDeployment")
    access = [o for o in session.added if type(o).__name__ == "CodedAppAccess"]
    assert done["status"] == "approved" and request.decision == "approved"
    assert deployment.environment == "prod" and deployment.version_id == request.version_id
    assert [(a.environment, a.email) for a in access] == [("prod", "a@x.io")]
    assert started == [deployment.id] and request.deployment_id == deployment.id


@requires_agentcore_api
def test_rejection_leaves_prod_alone(started):
    from agentcore.api import coded_apps

    session, request, approver, _ = _world()
    run_async(coded_apps.decide(session, approver, str(request.id), False, "not yet"))
    assert request.decision == "rejected" and started == []
    assert not any(type(o).__name__ == "CodedAppDeployment" for o in session.added)


@requires_agentcore_api
def test_images_that_differ_from_what_uat_tested_are_refused(started):
    from agentcore.api import coded_apps

    session, request, approver, _ = _world(digest="sha256:bbb")
    with pytest.raises(HTTPException) as refused:
        run_async(coded_apps.decide(session, approver, str(request.id), True, "ok"))
    assert refused.value.status_code == 409 and started == []


@requires_agentcore_api
def test_prod_is_never_deployed_directly():
    from agentcore.api import coded_apps

    with pytest.raises(HTTPException) as refused:
        coded_apps._env("prod", deploy=True)
    assert refused.value.status_code == 400 and "helix promote" in refused.value.detail
    assert coded_apps._env("prod") == "prod"   # but it can be read and configured


@requires_agentcore_api
def test_who_releases_to_prod_without_a_request(monkeypatch):
    """The same people who deploy an agent to PROD directly (api/publish.py ADMIN_ROLES)."""
    from agentcore.api import coded_apps
    from agentcore.services.auth import dept_admin

    mine, other = uuid4(), uuid4()

    async def administers(_session, _user_id):
        return [mine]

    monkeypatch.setattr(dept_admin, "scopes_administered_by", administers)
    app = SimpleNamespace(dept_id=mine)
    who = lambda role: SimpleNamespace(id=uuid4(), role=role)  # noqa: E731
    assert run_async(coded_apps._prod_direct(None, who("root"), app))
    assert run_async(coded_apps._prod_direct(None, who("super_admin"), app))
    assert run_async(coded_apps._prod_direct(None, who("department_admin"), app))
    assert not run_async(coded_apps._prod_direct(None, who("department_admin"), SimpleNamespace(dept_id=other)))
    assert not run_async(coded_apps._prod_direct(None, who("developer"), app))


def test_an_admins_release_is_approved_by_them_and_deploys_like_an_approval():
    from pathlib import Path

    src = (Path(__file__).resolve().parents[1] / "backend" / "base" / "agentcore" / "api" / "coded_apps.py").read_text(
        encoding="utf-8")
    promote = src[src.index("async def promote("):src.index("@router.get(\"/{app_id}/promotions\")")]
    assert "direct = await _prod_direct(session, user, app)" in promote
    assert "dep = await _release(session, user, app, version, request)" in promote   # the approval's own release
    assert '"promotion_direct"' in promote
