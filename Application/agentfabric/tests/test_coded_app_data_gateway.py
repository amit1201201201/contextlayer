"""SDK plan, Phase 3: connectors, knowledge bases, graphs and OCR through the gateway.

Apps name a bound resource; the gateway resolves credentials, indexes, namespaces and graph ids itself, re-checks
access on every call, and enforces the binding's mode (decision 6: writes allowed, no approval, never DDL).
"""
import os
from types import SimpleNamespace
from uuid import uuid4

import pytest

from conftest import requires_agentcore_api, run_async

ORG, DEPT, OTHER = uuid4(), uuid4(), uuid4()


def _app():
    return SimpleNamespace(id=uuid4(), org_id=ORG, dept_id=DEPT, name="hr-bot", created_by=uuid4())


def _connector(**kw):
    base = dict(id=uuid4(), name="hr-db", org_id=ORG, dept_id=None, visibility="public", public_scope="department",
                public_dept_ids=[str(DEPT)], status="connected", provider="postgresql")
    return SimpleNamespace(**(base | kw))


def _store(**kw):
    base = dict(id=uuid4(), name="hr/handbook", org_id=ORG, dept_id=None, environment="uat", index_name="hr",
                namespace="handbook", provider="Pinecone")
    return SimpleNamespace(**(base | kw))


# ----------------------------------------------------------------------------- rules
@requires_agentcore_api
def test_what_an_app_may_reach():
    from agentcore.services.coded_apps.bindings import connector_refusal, store_refusal

    app = _app()
    assert connector_refusal(_connector(), app) is None
    assert connector_refusal(_connector(visibility="private"), app) == "not_visible"
    assert connector_refusal(_connector(public_dept_ids=[str(OTHER)]), app) == "not_visible"
    assert connector_refusal(_connector(status="error"), app) == "not_connected"
    assert store_refusal(_store(), app, "uat") is None
    assert store_refusal(_store(org_id=OTHER), app, "uat") == "not_visible"
    assert store_refusal(_store(dept_id=OTHER), app, "uat") == "not_visible"
    assert store_refusal(_store(), app, "prod") == "wrong_stage"


@requires_agentcore_api
@pytest.mark.parametrize("sql,ok", [
    ("update staff set grade = 'G6' where id = 1", True),
    ("insert into staff (name) values ('x')", True),
    ("drop table staff", False),
    ("delete from staff; drop table staff", False),
    ("update staff set grade = 'G6' -- sneaky", False),
    ("create table x (id int)", False),
])
def test_a_write_binding_runs_one_plain_dml_statement_only(sql, ok):
    from agentcore.services.coded_apps.connector_actions import _write_refusal

    assert (_write_refusal(sql) is None) is ok


# ----------------------------------------------------------------------------- a real query (local Postgres)
@pytest.fixture
def local_db(monkeypatch):
    from sqlalchemy.engine import make_url

    from agentcore.services.coded_apps import connector_actions

    raw = os.environ.get("DATABASE_URL") or os.environ.get("AGENTCORE_DATABASE_URL")
    if not raw:
        pytest.skip("no database")
    url = make_url(raw)
    params = {"host": url.host, "port": url.port or 5432, "dbname": url.database, "user": url.username,
              "password": url.password, "connect_timeout": 15, "options": "-c statement_timeout=30000"}
    monkeypatch.setattr(connector_actions, "_db_params", lambda _row: params)
    import psycopg2

    conn = psycopg2.connect(**params)
    conn.autocommit = True
    table = f"helix_probe_{uuid4().hex[:8]}"
    with conn.cursor() as cur:
        cur.execute(f"CREATE TABLE {table} (id int, name text)")
        cur.execute(f"INSERT INTO {table} SELECT g, 'n' || g FROM generate_series(1, 5) g")
    yield connector_actions, table
    with conn.cursor() as cur:
        cur.execute(f"DROP TABLE IF EXISTS {table}")
    conn.close()


@requires_agentcore_api
def test_a_read_binding_selects_with_a_row_cap_and_cannot_write(local_db):
    actions, table = local_db
    out = actions.run_query(_connector(), f"select id, name from {table} order by id", 3)
    assert out["columns"] == ["id", "name"] and out["rows"] == [[1, "n1"], [2, "n2"], [3, "n3"]] and out["truncated"]
    with pytest.raises(actions.ActionRefused):
        actions.run_query(_connector(), f"delete from {table}")
    assert len(actions.run_query(_connector(), f"select * from {table}")["rows"]) == 5   # nothing deleted


@requires_agentcore_api
def test_a_write_binding_changes_rows_but_never_the_schema(local_db):
    actions, table = local_db
    assert actions.run_query(_connector(), f"delete from {table} where id > 3", write=True)["rowcount"] == 2
    with pytest.raises(actions.ActionRefused):
        actions.run_query(_connector(), f"drop table {table}", write=True)
    assert len(actions.run_query(_connector(), f"select * from {table}")["rows"]) == 3


# ----------------------------------------------------------------------------- the gateway routes
class _Body:
    def __init__(self, body):
        self.body, self.headers = body, {}

    async def json(self):
        return self.body


class _Session:
    def __init__(self, row=None):
        self.row = row

    async def get(self, _cls, _id):
        return self.row

    async def commit(self):
        pass


def _gateway(monkeypatch, binding, env="uat"):
    from agentcore.api import coded_app_gateway_data as gw
    from agentcore.services.coded_apps import bindings

    app = _app()

    async def caller(_r, _s):
        return app, env

    async def find(_s, _a, _e, _kind, _name):
        return binding

    async def nothing(*_a, **_k):
        return 0

    monkeypatch.setattr(gw, "_caller", caller)
    monkeypatch.setattr(bindings, "find", find)
    monkeypatch.setattr(gw, "_record", nothing)
    monkeypatch.setattr(gw, "_gate", nothing)
    return gw, app


@requires_agentcore_api
def test_an_unbound_connector_is_refused(monkeypatch):
    gw, _app_ = _gateway(monkeypatch, None)
    out = run_async(gw.connector_action("hr-db", "query", _Body({"sql": "select 1"}), _Session()))
    assert out.status_code == 403 and b"not_bound" in out.body


@requires_agentcore_api
def test_sending_mail_needs_a_write_binding(monkeypatch):
    gw, _app_ = _gateway(monkeypatch, SimpleNamespace(resource_id=str(uuid4()), config={"mode": "read"}))
    out = run_async(gw.connector_action("hr-outlook", "send", _Body({"to": ["a@b.c"], "subject": "x"}),
                                        _Session(_connector(provider="outlook"))))
    assert out.status_code == 403 and b"read_only_binding" in out.body


@requires_agentcore_api
def test_retrieval_uses_the_catalogues_index_and_namespace_never_the_apps(monkeypatch):
    from agentcore.services import pinecone_service_client

    binding = SimpleNamespace(resource_id=str(uuid4()), config={"embedding": "te3"})
    gw, _app_ = _gateway(monkeypatch, binding)
    searched = {}

    async def embed(_s, _a, _e, model, text):
        return [0.1, 0.2]

    async def search(**kw):
        searched.update(kw)
        return {"results": [{"text": "90 days", "score": 0.9}]}

    monkeypatch.setattr(gw, "_embed", embed)
    monkeypatch.setattr(pinecone_service_client, "async_search_via_service", search)
    out = run_async(gw.retrieval_search("hr/handbook", _Body({"query": "probation?", "namespace": "someone-elses"}),
                                        _Session(_store())))
    assert out["results"][0]["text"] == "90 days"
    assert (searched["index_name"], searched["namespace"]) == ("hr", "handbook")      # the app's namespace ignored
    assert searched["query_embedding"] == [0.1, 0.2]


@requires_agentcore_api
def test_a_knowledge_base_of_another_department_is_refused_at_call_time(monkeypatch):
    gw, _app_ = _gateway(monkeypatch, SimpleNamespace(resource_id=str(uuid4()), config={"embedding": "te3"}))
    out = run_async(gw.retrieval_search("hr/handbook", _Body({"query": "q"}), _Session(_store(dept_id=OTHER))))
    assert out.status_code == 403 and b"not_visible" in out.body


@requires_agentcore_api
def test_ocr_reads_a_document_or_says_it_is_not_configured(monkeypatch):
    import base64

    from agentcore.services.documents import ocr

    gw, _app_ = _gateway(monkeypatch, None)
    doc = {"content_base64": base64.b64encode(b"%PDF-1.4 scan").decode(), "filename": "scan.pdf"}
    monkeypatch.setattr(ocr, "is_ocr_configured", lambda: False)
    assert run_async(gw.ocr_read(_Body(doc), _Session())).status_code == 503

    async def read(data):
        return "Claim 42"

    monkeypatch.setattr(ocr, "is_ocr_configured", lambda: True)
    monkeypatch.setattr(ocr, "ocr_office_bytes", read)
    assert run_async(gw.ocr_read(_Body(doc), _Session())) == {"text": "Claim 42", "characters": 8}


# ----------------------------------------------------------------------------- graphs are tracked
@requires_agentcore_api
def test_graphs_in_a_snapshot_are_found_for_tracking():
    from agentcore.services.graph_catalogue import graph_ids

    node = lambda t, v: {"data": {"type": t, "node": {"template": {"graph_kb_id": {"value": v}}}}}  # noqa: E731
    snapshot = {"nodes": [node("Neo4jGraphStore", "hr_graph"), node("Neo4jGraphStore", "hr_graph"),
                          node("Pinecone", "x"), node("Neo4jGraphStore", "")]}
    assert graph_ids(snapshot) == ["hr_graph", "default"]


# ----------------------------------------------------------------------------- PROD
@requires_agentcore_api
def test_prod_reads_a_knowledge_bases_prod_copy_under_the_same_name(monkeypatch):
    from fastapi import HTTPException

    from agentcore.api import coded_apps
    from agentcore.services.coded_apps import bindings

    app, uat_id = _app(), uuid4()
    binding = SimpleNamespace(id=uuid4(), resource_type="vector_db", resource_id=str(uat_id),
                              resource_name="hr/handbook", stage="uat")

    async def live(_s, _app_id, stage, kind=None):
        return [binding] if stage == "uat" else []

    class _Copies:
        def __init__(self, copy):
            self.copy = copy

        async def exec(self, _q):
            return SimpleNamespace(first=lambda: self.copy)

    monkeypatch.setattr(bindings, "live", live)
    with pytest.raises(HTTPException) as refused:
        run_async(coded_apps._prod_plan(_Copies(None), app))
    assert refused.value.status_code == 409 and "no PROD copy" in str(refused.value.detail)
    copy = _store(environment="prod", name="hr/handbook_prod_v3")
    org_wide, prod_ids = run_async(coded_apps._prod_plan(_Copies(copy), app))
    assert not org_wide and prod_ids == {binding.id: str(copy.id)}


# ----------------------------------------------------------------------------- canvas agents (Phase 4)
def _release(**kw):
    base = dict(id=uuid4(), agent_id=uuid4(), org_id=ORG, dept_id=DEPT, dept_ids=None, visibility="PRIVATE",
                version_number=3)
    return SimpleNamespace(**(base | kw))


@requires_agentcore_api
def test_an_app_runs_only_a_release_shared_with_it():
    from agentcore.services.coded_apps.bindings import agent_refusal

    app = _app()
    assert agent_refusal(_release(), app) is None
    assert agent_refusal(None, app) == "not_released"
    assert agent_refusal(_release(org_id=OTHER), app) == "not_visible"
    assert agent_refusal(_release(dept_id=OTHER), app) == "not_visible"
    assert agent_refusal(_release(dept_id=OTHER, dept_ids=[str(DEPT)]), app) is None
    assert agent_refusal(_release(dept_id=OTHER, visibility="PUBLIC"), app) is None


@requires_agentcore_api
def test_invoke_runs_the_release_never_the_draft(monkeypatch):
    from agentcore.api import orchestrator
    from agentcore.services.coded_apps import bindings

    release = _release()
    gw, app = _gateway(monkeypatch, SimpleNamespace(resource_id=str(release.agent_id), config={}), env="prod")
    ran = {}

    async def live(_s, agent_id, stage):
        ran["stage"] = stage
        return release

    async def run(**kw):
        ran.update(kw)
        return "Report it to IT.", False, []

    monkeypatch.setattr(bindings, "live_release", live)
    monkeypatch.setattr(orchestrator, "_orch_call_run_api", run)
    out = run_async(gw.agent_invoke("hr-triage", _Body({"input": "laptop stolen"}), _Session()))
    assert out["output"] == "Report it to IT." and out["stage"] == "prod" and out["version"] == 3
    assert ran["stage"] == "prod" and ran["env"] == "2" and ran["version"] == "v3"
    assert ran["user_id"] == str(app.created_by)                    # the app owner's run


# ----------------------------------------------------------------------------- agents.stream (step 2)
@requires_agentcore_api
@pytest.mark.parametrize("fails", [False, True])
def test_a_bound_agent_streams_through_the_gateway(monkeypatch, fails):
    import json

    from agentcore.api import coded_app_gateway_data as gw
    from agentcore.api import orchestrator

    async def prepared(_name, _request, _session):
        return _app(), "uat", SimpleNamespace(version_number=3), "uat", "s1", {"input_value": "hi"}

    async def run(**kw):
        kw["event_manager"].on_token(data={"chunk": "Hel"})
        if fails:
            raise RuntimeError("pod down")
        kw["event_manager"].on_token(data={"chunk": "lo"})
        return "Hello", False, []

    recorded = []

    async def record(*args):
        recorded.append(args[5])

    monkeypatch.setattr(gw, "_agent_run", prepared)
    monkeypatch.setattr(orchestrator, "_orch_call_run_api", run)
    monkeypatch.setattr(gw, "_record", record)
    response = run_async(gw.agent_stream("hr-triage", None, None))

    async def drain():
        return [json.loads(chunk[6:]) async for chunk in response.body_iterator]

    events = run_async(drain())
    if fails:
        assert events[0] == {"type": "token", "text": "Hel"} and events[-1]["type"] == "error"
        assert "pod down" in events[-1]["message"] and recorded == [False]
    else:
        assert events == [{"type": "token", "text": "Hel"}, {"type": "token", "text": "lo"},
                          {"type": "end", "output": "Hello", "session_id": "s1"}]
        assert recorded == [True]
