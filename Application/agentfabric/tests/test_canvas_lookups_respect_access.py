"""Canvas nodes use only resources their agent's owner may use (G3).

Before this, the MCP node took any server by name, the Database Connector listed and opened every connected
connector in every organisation, and the model check let a build through when the user's scope could not be read.
"""
from contextlib import asynccontextmanager
from types import SimpleNamespace
from uuid import uuid4

from conftest import requires_agentcore_api, run_async

ORG_A, ORG_B, DEPT_A = uuid4(), uuid4(), uuid4()
OWNER = uuid4()


# ----------------------------------------------------------------------------- MCP node
def _server(org, name="github"):
    return {"id": str(uuid4()), "server_name": name, "mode": "sse", "org_id": str(org), "visibility": "public",
            "public_scope": "organization", "approval_status": "approved"}


def _mcp_node(monkeypatch, servers):
    from agentcore.components.mcp import mcp_node
    from agentcore.components.models import _rbac_helpers
    from agentcore.services import deps, mcp_service_client
    from agentcore.services.auth import scope_membership

    class _Session:
        async def get(self, _cls, _id):
            return SimpleNamespace(id=OWNER, role="developer", username="dev")

    @asynccontextmanager
    async def session_scope():
        yield _Session()

    async def fetch(active_only=False):
        return servers

    async def memberships(_s, _uid, pairs=False):
        return {ORG_A}, [(ORG_A, DEPT_A)]

    monkeypatch.setattr(mcp_service_client, "fetch_mcp_servers_async", fetch)
    monkeypatch.setattr(deps, "session_scope", session_scope)
    monkeypatch.setattr(scope_membership, "scope_memberships", memberships)
    monkeypatch.setattr(_rbac_helpers, "agent_owner_id", lambda _c: str(OWNER))
    return mcp_node.MCPToolsNode.__new__(mcp_node.MCPToolsNode)


@requires_agentcore_api
def test_the_mcp_node_uses_only_a_server_its_owner_may_use(monkeypatch):
    other_orgs = _server(ORG_B)
    node = _mcp_node(monkeypatch, [other_orgs])
    assert run_async(node._resolve_server_id("github")) is None

    mine = _server(ORG_A)
    node = _mcp_node(monkeypatch, [other_orgs, mine])
    assert run_async(node._resolve_server_id("github")) == mine["id"]


# ----------------------------------------------------------------------------- Database Connector
def _connector(org, visibility="public", scope="organization", created_by=None):
    return SimpleNamespace(org_id=org, dept_id=None, visibility=visibility, public_scope=scope,
                           public_dept_ids=None, created_by=created_by or uuid4())


@requires_agentcore_api
def test_the_connector_rule_is_the_connectors_pages(monkeypatch):
    from agentcore.components.models import _rbac_helpers
    from agentcore.components.tools.database_connector import _access_rule

    monkeypatch.setattr(_rbac_helpers, "get_user_memberships_sync",
                        lambda _u: ("developer", "dev", {ORG_A}, {DEPT_A}))
    allowed = _access_rule(str(OWNER))
    assert allowed(_connector(ORG_A))
    assert not allowed(_connector(ORG_B))                                   # another organisation's
    assert not allowed(_connector(ORG_A, visibility="private"))             # a colleague's private one
    assert allowed(_connector(ORG_A, visibility="private", created_by=OWNER))
    assert not _access_rule(None)(_connector(ORG_A))                        # nobody may use nothing


# ----------------------------------------------------------------------------- model RBAC
@requires_agentcore_api
def test_the_model_check_fails_closed(monkeypatch):
    from agentcore.components.models import _rbac_helpers

    def unreachable(_u):
        raise ConnectionError("db down")

    monkeypatch.setattr(_rbac_helpers, "get_user_memberships_sync", unreachable)
    assert _rbac_helpers.check_model_access_sync({"id": "m"}, str(OWNER)) is False
    monkeypatch.setattr(_rbac_helpers, "get_user_memberships_sync", lambda _u: ("", "", set(), set()))
    assert _rbac_helpers.check_model_access_sync({"id": "m"}, str(OWNER)) is False
