"""A2A calls are authenticated (G4): the internal secret, or an API key of the called agent.

Before this, `/api/a2a/{id}/rpc` ran any agent as whoever X-User-Id named and never looked at x-api-key.
"""
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import HTTPException

from conftest import requires_agentcore_api, run_async

SECRET = "internal-test-secret"


def _http(secret=None):
    return SimpleNamespace(headers={"X-Internal-Secret": secret} if secret else {})


@pytest.fixture
def a2a(monkeypatch):
    from agentcore.api import a2a
    from agentcore.services.auth import org_status

    agent = SimpleNamespace(id=uuid4(), org_id=uuid4(), name="target")

    async def by_id(_id, _s):
        return agent

    async def active(_org):
        return True

    monkeypatch.setenv("AGENTCORE_INTERNAL_SECRET", SECRET)
    monkeypatch.setattr(a2a, "get_agent_by_id", by_id)
    monkeypatch.setattr(org_status, "org_is_active", active)
    return a2a, agent


def _call(a2a, http, user=None, key=None):
    from agentcore.schema.a2a_jsonrpc import JsonRpcRequest

    rpc = JsonRpcRequest(jsonrpc="2.0", method="no/such-method", id="1")  # stops after authentication
    return run_async(a2a.jsonrpc_endpoint("x", rpc, http, None, x_user_id=user, agent_api_key=key))


@requires_agentcore_api
def test_no_secret_and_no_key_is_refused(a2a):
    module, _agent = a2a
    for http in (_http(), _http("a-guess")):
        with pytest.raises(HTTPException) as refused:
            _call(module, http, user=str(uuid4()))
        assert refused.value.status_code == 401


@requires_agentcore_api
def test_the_internal_secret_vouches_for_the_user(a2a):
    module, _agent = a2a
    out = _call(module, _http(SECRET), user=str(uuid4()))
    assert out.error and "not found" in out.error.message.lower()        # past authentication, at the method


@requires_agentcore_api
def test_a_key_must_belong_to_the_called_agent(a2a):
    module, agent = a2a
    with pytest.raises(HTTPException) as refused:
        _call(module, _http(), key=SimpleNamespace(agent_id=uuid4(), created_by=uuid4()))
    assert refused.value.status_code == 403
    out = _call(module, _http(), user="spoofed", key=SimpleNamespace(agent_id=agent.id, created_by=uuid4()))
    assert out.error and "not found" in out.error.message.lower()


@requires_agentcore_api
def test_an_unset_secret_trusts_nobody(monkeypatch):
    from agentcore.services.auth.utils import is_internal_call

    monkeypatch.delenv("AGENTCORE_INTERNAL_SECRET", raising=False)
    assert not is_internal_call(_http(""))
    monkeypatch.setenv("AGENTCORE_INTERNAL_SECRET", SECRET)
    assert is_internal_call(_http(SECRET)) and not is_internal_call(_http(SECRET + "x"))


@requires_agentcore_api
@pytest.mark.parametrize("source,sends", [("Local Agent", True), ("Remote URL", False)])
def test_the_canvas_client_sends_the_secret_only_to_this_platform(monkeypatch, source, sends):
    from agentcore.components.agents.a2a_client_component import A2AClientComponent

    monkeypatch.setenv("AGENTCORE_INTERNAL_SECRET", SECRET)
    client = A2AClientComponent.__new__(A2AClientComponent)
    client.__dict__.update(agent_source=source, api_key="", _vertex=None, _user_id=None)
    headers = client._build_auth_headers(SimpleNamespace(authentication={}))
    assert (headers.get("X-Internal-Secret") == SECRET) is sends
