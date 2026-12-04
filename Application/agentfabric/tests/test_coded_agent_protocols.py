"""SDK plan, Phase 4: coded agents over A2A and MCP, for whoever may chat with the app (or Agent Fabric itself)."""
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import HTTPException

from conftest import requires_agentcore_api, run_async

SECRET = "internal-test-secret"


class _Req:
    def __init__(self, body=None, headers=None):
        self.body, self.headers, self.cookies = body or {}, headers or {}, {}

    async def json(self):
        return self.body


@pytest.fixture
def agent(monkeypatch):
    from agentcore.api import coded_agent_protocols as protocols
    from agentcore.api import coded_agents

    target = SimpleNamespace(agent_name="hr-bot", agent_description="Answers HR questions", version_number=4)
    asked = []

    async def targets(_s, _user, app_id=None, environment=None):
        return [target]

    async def call(_t, *, input_value, session_id, user_id=None, user_email=None):
        asked.append(input_value)
        return f"answer to {input_value}", False, []

    monkeypatch.setenv("AGENTCORE_INTERNAL_SECRET", SECRET)
    monkeypatch.setattr(coded_agents, "_targets", targets)
    monkeypatch.setattr(coded_agents, "call", call)
    return protocols, asked


INTERNAL = {"X-Internal-Secret": SECRET}


@requires_agentcore_api
def test_nobody_unsigned_reaches_a_coded_agent(agent):
    protocols, _asked = agent
    with pytest.raises(HTTPException) as refused:
        run_async(protocols.coded_agent_card(uuid4(), _Req(), None))
    assert refused.value.status_code == 401


@requires_agentcore_api
def test_a2a_card_and_message_send(agent):
    from agentcore.schema.a2a_jsonrpc import A2ASendResult

    protocols, asked = agent
    card = run_async(protocols.coded_agent_card(uuid4(), _Req(headers=INTERNAL), None))
    assert card.name == "hr-bot" and card.supported_methods == ["message/send"] and "/rpc?env=prod" in card.url
    out = run_async(protocols.coded_agent_rpc(uuid4(), _Req({"jsonrpc": "2.0", "id": 7, "method": "message/send",
        "params": {"message": {"type": "text", "text": "leave policy?"}}}, INTERNAL), None))
    result = A2ASendResult(**out["result"])                       # what the canvas A2A client parses
    assert result.task.status == "completed" and result.content.text == "answer to leave policy?"
    assert asked == ["leave policy?"]


@requires_agentcore_api
def test_mcp_offers_one_ask_tool(agent):
    protocols, _asked = agent
    listed = run_async(protocols.coded_agent_mcp(uuid4(), _Req({"id": 1, "method": "tools/list"}, INTERNAL), None))
    assert [t["name"] for t in listed["result"]["tools"]] == ["ask"]
    called = run_async(protocols.coded_agent_mcp(uuid4(), _Req({"id": 2, "method": "tools/call", "params": {
        "name": "ask", "arguments": {"input": "hi"}}}, INTERNAL), None))
    assert called["result"]["content"][0]["text"] == "answer to hi" and called["result"]["isError"] is False
