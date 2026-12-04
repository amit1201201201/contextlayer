"""Coded apps: the pure parts of the deploy pipeline that guard security and routing.

The cloud path (build, deploy, health gate, sign-in) is confirmed end to end against the
sandbox; these pin the decisions that must not regress silently.
"""
import io
import tarfile
import zipfile

import pytest

from agentcore.services.coded_apps import pipeline
from agentcore.services.coded_apps.azure import Config


def _archive(tmp_path, entries):
    path = tmp_path / "src.tar.gz"
    with tarfile.open(path, "w:gz") as tar:
        for name, data in entries:
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return path


def test_unpack_keeps_files_inside_the_destination(tmp_path):
    pipeline.unpack(_archive(tmp_path, [("helix.yaml", b"name: ok\n"), ("api/main.py", b"x = 1\n")]), tmp_path / "out")
    assert (tmp_path / "out" / "api" / "main.py").read_text() == "x = 1\n"


def test_unpack_refuses_paths_that_escape(tmp_path):
    with pytest.raises(Exception):
        pipeline.unpack(_archive(tmp_path, [("../escape.txt", b"x")]), tmp_path / "out")
    assert not (tmp_path / "escape.txt").exists()


def test_unpack_turns_absolute_paths_into_relative_ones(tmp_path):
    pipeline.unpack(_archive(tmp_path, [("/etc/passwd", b"x")]), tmp_path / "out")
    assert (tmp_path / "out" / "etc" / "passwd").is_file()   # inside the destination, never /etc


def _zip(tmp_path, entries):
    path = tmp_path / "repo.zip"
    with zipfile.ZipFile(path, "w") as zf:
        for name, data in entries:
            zf.writestr(name, data)
    return path


def test_a_github_style_zip_is_found_inside_its_top_folder_and_repacked_without_ignored_files(tmp_path):
    archive = _zip(tmp_path, [("repo-main/helix.yaml", "name: ok\n"), ("repo-main/api/main.py", "x = 1\n"),
                              ("repo-main/.venv/lib/big.py", "junk\n")])
    assert pipeline.is_zip(archive)
    root = pipeline.unpack_zip(archive, tmp_path / "out")
    assert root.name == "repo-main"
    pipeline.pack_source(root, tmp_path / "source.tar.gz")
    with tarfile.open(tmp_path / "source.tar.gz") as tar:
        assert sorted(tar.getnames()) == ["api/main.py", "helix.yaml"]   # .venv is never uploaded


@pytest.mark.parametrize("name", ["../escape.txt", "/abs.txt", "C:/win.txt"])
def test_a_zip_entry_that_escapes_is_refused(tmp_path, name):
    with pytest.raises(ValueError):
        pipeline.unpack_zip(_zip(tmp_path, [("helix.yaml", "name: ok\n"), (name, "x")]), tmp_path / "out")


def test_secrets_become_references_never_values():
    env = pipeline._env_vars({"DB": "${secret:db-url}", "LEVEL": "info"}, {"db-url": "ca-x-uat-db-url"})
    assert {"name": "DB", "secretRef": "db-url"} in env
    assert {"name": "LEVEL", "value": "info"} in env
    with pytest.raises(pipeline.Failed):  # a secret inside a larger string cannot be a reference
        pipeline._env_vars({"DSN": "postgres://u:${secret:pw}@h/db"}, {"pw": "x"})


def test_edge_routes_whole_segments_and_longest_prefix_first():
    conf = pipeline.edge_conf({"web": "w.internal", "api": "a.internal"},
                              [("/", "web"), ("/api", "api")], {"api": "/health"})
    assert "location = /api {" in conf and "location /api/ {" in conf   # never /apix
    assert conf.index("location /api/") < conf.index("location / {")
    assert "location = /.helix/health/api { proxy_pass https://a.internal/health;" in conf


def test_an_empty_access_list_lets_nobody_in():
    cfg = Config(*["x"] * 9)
    ids = pipeline.auth_body(cfg=cfg, signed_in=True, allowed=[], open_paths=["/healthz"])
    allowed = ids["properties"]["identityProviders"]["azureActiveDirectory"]["validation"]
    assert allowed["defaultAuthorizationPolicy"]["allowedPrincipals"]["identities"] == [
        "00000000-0000-0000-0000-000000000000"]


def test_a_public_app_turns_sign_in_off_without_naming_a_secret():
    body = pipeline.auth_body(cfg=Config(*["x"] * 9), signed_in=False, allowed=[], open_paths=[])
    assert body == {"properties": {"platform": {"enabled": False}}}


def test_a_release_step_runs_as_a_job_with_what_a_service_gets():
    """Plan 6.3: same image, variables, secrets and identity as a service; run once, never retried."""
    from types import SimpleNamespace

    from agenthelix.spec import parse

    from agentcore.services.coded_apps import pipeline

    manifest = parse("""
name: shop
services:
  api: {path: api, route: /}
release:
  migrate:
    path: api
    command: alembic upgrade head
    env: {DATABASE_URL: "${secret:db}", MODE: strict}
secrets: [db]
""")
    cfg = SimpleNamespace(vault_url="https://kv.vault.azure.net", login_server="acr.azurecr.io", pull_identity_id="pull")
    app = SimpleNamespace(name="shop", id="11111111-1111-1111-1111-111111111111", org_id="o")
    body = pipeline.job_body(cfg=cfg, environment={"id": "env", "location": "x"}, app=app, env="uat", name="migrate",
                             part=manifest.release["migrate"], image="acr.azurecr.io/r@sha256:1", version=4,
                             secret_refs={"db": "ca-x-uat-db"}, identity_id="id-app", domain="d", services=["api"],
                             platform_key="ca-x-uat-helix-api-key", gateway_url=None, trigger=pipeline.MANUAL)
    config, container = body["properties"]["configuration"], body["properties"]["template"]["containers"][0]
    assert config["triggerType"] == "Manual" and config["replicaRetryLimit"] == 0
    assert {s["name"] for s in config["secrets"]} == {"db", "helix-api-key"}
    env = {e["name"]: e for e in container["env"]}
    assert env["DATABASE_URL"] == {"name": "DATABASE_URL", "secretRef": "db"} and env["MODE"]["value"] == "strict"
    assert env["HELIX_PART"]["value"] == "migrate" and env["HELIX_SERVICE_API_URL"]["value"].startswith("https://shop-api-uat")
    assert container["command"] == ["sh", "-c", "exec alembic upgrade head"]
    assert pipeline.built_parts(manifest) == ["api", "migrate"]      # a PROD promotion pins both images


def test_jobs_run_on_a_schedule_per_queue_message_or_on_demand():
    """Plan 6.1: the three triggers a job can have."""
    from types import SimpleNamespace

    from agenthelix.spec import parse

    from agentcore.services.coded_apps import pipeline

    manifest = parse("""
name: inv
jobs:
  nightly: {path: w, schedule: "0 2 * * *", command: python report.py}
  process: {path: w, scale_on: "queue:invoices", command: python process.py}
  backfill: {path: w, command: python backfill.py}
""")
    cfg = SimpleNamespace(storage_account="st")
    queues = {"invoices": "inv-invoices-uat"}
    nightly, _ = pipeline.job_trigger(manifest.jobs["nightly"], cfg, queues, "id-app", "uat")
    assert nightly["triggerType"] == "Schedule" and nightly["scheduleTriggerConfig"]["cronExpression"] == "0 2 * * *"
    process, said = pipeline.job_trigger(manifest.jobs["process"], cfg, queues, "id-app", "uat")
    scale = process["eventTriggerConfig"]["scale"]
    assert process["triggerType"] == "Event" and scale["minExecutions"] == 0 and scale["maxExecutions"] == 10
    assert scale["rules"][0]["type"] == "azure-queue" and scale["rules"][0]["identity"] == "id-app"   # no keys
    assert scale["rules"][0]["metadata"] == {"accountName": "st", "queueName": "inv-invoices-uat", "queueLength": "1"}
    assert "none while it is empty" in said
    assert pipeline.job_trigger(manifest.jobs["backfill"], cfg, queues, "id-app", "uat")[0] is pipeline.MANUAL
    assert pipeline.built_parts(manifest) == ["nightly", "process", "backfill"]


def test_websocket_services_keep_quiet_connections_for_an_hour():
    """Plan 6.2: a voice call or live session can pause for minutes without the entry point hanging up."""
    from agentcore.services.coded_apps import pipeline

    conf = pipeline.edge_conf({"web": "web.internal", "voice": "voice.internal"}, [("/", "web"), ("/voice", "voice")],
                              {}, long_lived={"voice"})
    voice = [line for line in conf.splitlines() if "location" in line and "/voice" in line]
    web = [line for line in conf.splitlines() if "location / " in line]
    assert voice and all("proxy_read_timeout 3600s" in line and "proxy_send_timeout 3600s" in line for line in voice)
    assert "proxy_read_timeout 300s" in web[0]


from conftest import requires_agentcore_api, run_async  # noqa: E402


@requires_agentcore_api
def test_every_deploy_lets_the_owner_and_the_deployer_in(monkeypatch):
    """The owner and whoever deploys get on the environment's access list, as `helix access add` would; someone
    with no account in the apps' Entra directory gets a note saying how to invite them, and nobody is added twice."""
    from types import SimpleNamespace
    from uuid import uuid4

    from agentcore.services.coded_apps import azure, pipeline

    owner, deployer, outsider = uuid4(), uuid4(), uuid4()
    people = {owner: SimpleNamespace(email="owner@pwc.com", username="owner@pwc.com"),
              deployer: SimpleNamespace(email=None, username="dev@pwc.com"),
              outsider: SimpleNamespace(email="guestless@pwc.com", username="guestless@pwc.com")}

    async def find_user(email):
        return {"owner@pwc.com": "oid-owner", "dev@pwc.com": "oid-dev"}.get(email)

    class Row(SimpleNamespace):
        app_id = environment = None

    class _S:
        def __init__(self):
            self.added = []

        async def exec(self, _q):
            return SimpleNamespace(all=lambda: [r for r in self.added if getattr(r, "object_id", None)])

        async def get(self, _model, uid):
            return people.get(uid)

        def add(self, row):
            self.added.append(row)

        async def commit(self):
            pass

    monkeypatch.setattr(azure, "find_user", find_user)
    monkeypatch.setattr(pipeline, "select", lambda *_a: SimpleNamespace(where=lambda *_b: None))
    s, app = _S(), SimpleNamespace(id=uuid4(), org_id=uuid4())
    notes = run_async(pipeline.owner_access(s, app, "dev", [owner, deployer, outsider, owner], Row, Row))
    access = sorted(r.email for r in s.added if getattr(r, "object_id", None))
    assert access == ["dev@pwc.com", "owner@pwc.com"]
    assert len(notes) == 1 and "guestless@pwc.com" in notes[0] and "invite them as a guest" in notes[0]
    again = run_async(pipeline.owner_access(s, app, "dev", [owner], Row, Row))
    assert again == [] and sorted(r.email for r in s.added if getattr(r, "object_id", None)) == access
