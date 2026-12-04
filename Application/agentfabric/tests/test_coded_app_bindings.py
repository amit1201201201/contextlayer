"""SDK plan, Phase 2: bindings. An app uses an MCP server or a context product only when it is bound for its stage,
still shared with the app's department or organisation, and offered at that stage. PROD gets the UAT bindings when a
promotion is approved; an organisation-wide resource makes that the super admin's call."""
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import HTTPException

from conftest import requires_agentcore_api, run_async

ORG, DEPT, OTHER = uuid4(), uuid4(), uuid4()


def _app():
    return SimpleNamespace(id=uuid4(), org_id=ORG, dept_id=DEPT, name="hr-bot", created_by=uuid4())


def _server(**kw):
    base = {"id": str(uuid4()), "server_name": "jira", "org_id": str(ORG), "dept_id": None, "visibility": "public",
            "public_scope": "department", "public_dept_ids": [str(DEPT)], "approval_status": "approved",
            "environments": ["uat", "prod"]}
    return base | kw


# ----------------------------------------------------------------------------- the rule
@requires_agentcore_api
def test_an_app_may_use_only_what_is_shared_with_it_and_offered_at_its_stage():
    from agentcore.services.coded_apps.bindings import mcp_refusal, org_wide, stage_of

    app = _app()
    assert mcp_refusal(_server(), app, "uat") is None
    assert mcp_refusal(_server(org_id=str(OTHER)), app, "uat") == "not_visible"            # another organisation's
    assert mcp_refusal(_server(visibility="private"), app, "uat") == "not_visible"         # a person's
    assert mcp_refusal(_server(public_dept_ids=[str(OTHER)]), app, "uat") == "not_visible"  # another department's
    assert mcp_refusal(_server(approval_status="pending"), app, "uat") == "not_visible"
    assert mcp_refusal(_server(environments=["uat"]), app, "prod") == "wrong_stage"
    assert mcp_refusal(_server(public_scope="organization", public_dept_ids=[]), app, "prod") is None
    assert org_wide(_server(public_scope="organization")) and not org_wide(_server())
    assert [stage_of(e) for e in ("local", "dev", "uat", "prod")] == ["uat", "uat", "uat", "prod"]


# ----------------------------------------------------------------------------- an in-memory binding table
class _Table:
    def __init__(self):
        self.rows = []

    async def live(self, _session, app_id, stage, kind=None):
        return [r for r in self.rows if r.app_id == app_id and r.stage == stage and r.revoked_at is None
                and (kind is None or r.resource_type == kind)]


class _Session:
    def __init__(self, table):
        self.table, self.users = table, {}

    def add(self, row):
        if row not in self.table.rows and hasattr(row, "resource_type"):
            self.table.rows.append(row)

    async def commit(self):
        pass

    async def flush(self):
        pass

    async def get(self, _cls, key):
        return self.users.get(key) or next((r for r in self.table.rows if getattr(r, "id", None) == key), None)

    async def exec(self, _query):   # the guardrail catalogue: empty unless a test pins one
        return SimpleNamespace(all=lambda: [], first=lambda: None)


@pytest.fixture
def world(monkeypatch):
    from agentcore.api import coded_apps
    from agentcore.services.coded_apps import bindings

    table, app = _Table(), _app()
    monkeypatch.setattr(bindings, "live", table.live)

    async def allowed(_user, _action):
        return None

    async def the_app(_s, _u, _id):
        return app

    monkeypatch.setattr(coded_apps, "_require", allowed)
    monkeypatch.setattr(coded_apps, "_app", the_app)
    monkeypatch.setattr(coded_apps, "_audit", lambda *a, **k: None)
    return SimpleNamespace(table=table, app=app, session=_Session(table), coded_apps=coded_apps)


def _bind(world, monkeypatch, server, tools=()):
    from agentcore.api.coded_apps import BindingIn

    async def visible(_s, _u, _name):
        return server

    monkeypatch.setattr(world.coded_apps, "_visible_mcp", visible)
    user = SimpleNamespace(id=uuid4(), role="developer")
    return run_async(world.coded_apps.bind(world.app.id, BindingIn(kind="mcp", name="jira", tools=list(tools)),
                                           world.session, user))


@requires_agentcore_api
def test_binding_writes_one_uat_row_and_binding_again_changes_it(world, monkeypatch):
    server = _server()
    out = _bind(world, monkeypatch, server, ["search"])
    assert out["stage"] == "uat" and out["tools"] == ["search"] and len(world.table.rows) == 1
    out = _bind(world, monkeypatch, server, ["search", "get"])
    assert out["tools"] == ["get", "search"] and len(world.table.rows) == 1


@requires_agentcore_api
def test_a_server_not_shared_with_the_app_cannot_be_bound(world, monkeypatch):
    with pytest.raises(HTTPException) as refused:
        _bind(world, monkeypatch, _server(public_dept_ids=[str(OTHER)]))
    assert refused.value.status_code == 403 and refused.value.detail["code"] == "not_visible"
    assert world.table.rows == []


# ----------------------------------------------------------------------------- PROD
def _promote(world, monkeypatch, servers, role):
    from agentcore.services import mcp_service_client

    async def fetch(server_id):
        return servers.get(server_id)

    monkeypatch.setattr(mcp_service_client, "get_mcp_server_via_service", fetch)
    return run_async(world.coded_apps._bindings_to_prod(world.session, SimpleNamespace(id=uuid4(), role=role),
                                                        world.app))


@requires_agentcore_api
def test_an_approved_promotion_copies_the_uat_bindings_to_prod(world, monkeypatch):
    server = _server()
    _bind(world, monkeypatch, server, ["search"])
    _promote(world, monkeypatch, {server["id"]: server}, "department_admin")
    prod = [r for r in world.table.rows if r.stage == "prod" and r.revoked_at is None]
    assert len(prod) == 1 and prod[0].config == {"tools": ["search"]} and prod[0].approved_by is not None
    _promote(world, monkeypatch, {server["id"]: server}, "department_admin")       # promoted again: replaced
    assert len([r for r in world.table.rows if r.stage == "prod" and r.revoked_at is None]) == 1


@requires_agentcore_api
def test_prod_pins_each_guardrails_version_until_the_next_promotion(world, monkeypatch):
    guard = uuid4()

    async def versions(_s, _app):
        return [(guard, "pii-mask", "v-7")]

    monkeypatch.setattr(world.coded_apps, "_guardrail_versions", versions)
    _promote(world, monkeypatch, {}, "department_admin")
    pins = [r for r in world.table.rows if r.resource_type == "guardrail" and r.revoked_at is None]
    assert [(p.stage, p.resource_id, p.pinned_version) for p in pins] == [("prod", str(guard), "v-7")]


@requires_agentcore_api
def test_a_prod_guardrail_check_runs_the_pinned_version(monkeypatch):
    from agentcore.api import coded_app_llm
    from agentcore.services import guardrail_service_client
    from agentcore.services.coded_apps import bindings

    app, used = _app(), {}
    guard = SimpleNamespace(id=uuid4(), name="pii-mask")

    async def caller(_r, _s):
        return app, "prod"

    async def pinned(_s, _a, _e, kind, wanted):
        return SimpleNamespace(pinned_version="v-7") if (kind, wanted) == ("guardrail", str(guard.id)) else None

    async def apply(text, guardrail_id, environment=None, guardrail_version_id=None):
        used.update(environment=environment, version=guardrail_version_id)
        return {"action": "passthrough", "output_text": text}

    async def record(*_a, **_k):
        return None

    class _Guards:
        async def exec(self, _q):
            return SimpleNamespace(all=lambda: [guard])

        async def commit(self):
            pass

    monkeypatch.setattr(coded_app_llm, "_caller", caller)
    monkeypatch.setattr(coded_app_llm, "_guardrail_usable", lambda _row, _app: True)
    monkeypatch.setattr(coded_app_llm, "_record", record)
    monkeypatch.setattr(bindings, "find", pinned)
    monkeypatch.setattr(guardrail_service_client, "apply_nemo_guardrail_via_service", apply)
    out = run_async(coded_app_llm.check_guardrail(_Body({"text": "hi", "guardrail": "pii-mask"}), _Guards()))
    assert out["action"] == "passthrough" and used == {"environment": "prod", "version": "v-7"}


@requires_agentcore_api
def test_prod_refuses_a_binding_it_cannot_serve(world, monkeypatch):
    server = _server(environments=["uat"])
    _bind(world, monkeypatch, server)
    with pytest.raises(HTTPException) as refused:
        _promote(world, monkeypatch, {server["id"]: server}, "super_admin")
    assert refused.value.status_code == 409 and "not offered in PROD" in str(refused.value.detail)


@requires_agentcore_api
def test_an_organisation_wide_resource_needs_the_super_admin_for_prod(world, monkeypatch):
    server = _server(public_scope="organization", public_dept_ids=[])
    _bind(world, monkeypatch, server)
    with pytest.raises(HTTPException) as refused:
        _promote(world, monkeypatch, {server["id"]: server}, "department_admin")
    assert refused.value.status_code == 403
    _promote(world, monkeypatch, {server["id"]: server}, "super_admin")
    assert any(r.stage == "prod" for r in world.table.rows)


# ----------------------------------------------------------------------------- the gateway
def _gateway(monkeypatch, binding, server=None, env="uat"):
    from agentcore.api import coded_app_llm
    from agentcore.services import mcp_service_client
    from agentcore.services.coded_apps import bindings

    app, calls = _app(), []

    async def caller(_r, _s):
        return app, env

    async def find(_s, _a, _e, _kind, _name):
        return binding

    async def server_row(_id):
        return server

    async def tools(_id):
        return [{"name": "search", "input_schema": {"type": "object"}}, {"name": "delete_everything"}]

    async def invoke(_id, name, arguments):
        calls.append((name, arguments))
        return {"success": True, "content": [{"type": "text", "text": "ok"}]}

    async def record(*_a, **_k):
        return None

    async def not_limited(*_a):
        return 0

    monkeypatch.setattr(coded_app_llm, "_caller", caller)
    monkeypatch.setattr(bindings, "find", find)
    monkeypatch.setattr(mcp_service_client, "get_mcp_server_via_service", server_row)
    monkeypatch.setattr(mcp_service_client, "list_tools_via_service", tools)
    monkeypatch.setattr(mcp_service_client, "invoke_tool_via_service", invoke)
    monkeypatch.setattr(coded_app_llm, "_record", record)
    monkeypatch.setattr(coded_app_llm, "_gate", not_limited)
    return coded_app_llm, app, calls


class _Body:
    def __init__(self, body):
        self.body, self.headers = body, {}

    async def json(self):
        return self.body


class _Nothing:
    async def commit(self):
        pass


@requires_agentcore_api
def test_the_gateway_refuses_an_unbound_server(monkeypatch):
    gateway, _app_, _calls = _gateway(monkeypatch, None)
    out = run_async(gateway.mcp_proxy("jira", _Body({"method": "tools/list"}), _Nothing()))
    assert out.status_code == 403 and b"not_bound" in out.body


@requires_agentcore_api
def test_the_gateway_serves_only_the_bindings_tools(monkeypatch):
    binding = SimpleNamespace(resource_id="s1", config={"tools": ["search"]})
    gateway, app, calls = _gateway(monkeypatch, binding, None)
    app_server = _server(org_id=str(app.org_id), public_dept_ids=[str(app.dept_id)])
    gateway, app, calls = _gateway(monkeypatch, binding, app_server)
    listed = run_async(gateway.mcp_proxy("jira", _Body({"id": 1, "method": "tools/list"}), _Nothing()))
    assert [t["name"] for t in listed["result"]["tools"]] == ["search"]
    refused = run_async(gateway.mcp_proxy("jira", _Body({"id": 2, "method": "tools/call", "params": {
        "name": "delete_everything", "arguments": {}}}), _Nothing()))
    assert refused["error"]["code"] == -32602 and calls == []
    done = run_async(gateway.mcp_proxy("jira", _Body({"id": 3, "method": "tools/call", "params": {
        "name": "search", "arguments": {"q": "bugs"}}}), _Nothing()))
    assert done["result"]["isError"] is False and calls == [("search", {"q": "bugs"})]


@requires_agentcore_api
def test_the_gateway_rechecks_the_server_on_every_call(monkeypatch):
    binding = SimpleNamespace(resource_id="s1", config={})
    gateway, app, _calls = _gateway(monkeypatch, binding, _server(visibility="private"))
    out = run_async(gateway.mcp_proxy("jira", _Body({"method": "tools/list"}), _Nothing()))
    assert out.status_code == 403 and b"not_visible" in out.body


@requires_agentcore_api
def test_a_context_call_uses_the_apps_credential_and_retries_once_on_401(monkeypatch):
    import httpx

    from agentcore.services.coded_apps import context_broker

    binding = SimpleNamespace(resource_id=str(uuid4()), resource_name="HR Policy", client_id="hlx_x", stage="uat")
    gateway, _app_, _calls = _gateway(monkeypatch, binding)
    minted, posted = [], []

    async def token(_b, fresh=False):
        minted.append(fresh)
        return "fresh" if fresh else "stale"

    class _Client:
        def __init__(self, *a, **k):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def post(self, url, json, headers):
            posted.append(headers["Authorization"])
            ok = headers["Authorization"] == "Bearer fresh"
            return httpx.Response(200 if ok else 401, json={"jsonrpc": "2.0", "id": 1, "result": {"content": []}}
                                  if ok else {"error": "expired"})

    monkeypatch.setattr(context_broker, "token", token)
    monkeypatch.setattr(httpx, "AsyncClient", _Client)
    out = run_async(gateway.context_proxy("HR Policy", _Body({"id": 1, "method": "tools/call", "params": {
        "name": "ask_question", "arguments": {"question": "?"}}}), _Nothing()))
    assert out.status_code == 200 and minted == [False, True] and posted == ["Bearer stale", "Bearer fresh"]
