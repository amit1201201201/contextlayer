"""Coded agents in orchestration chat (plan 5.3): the call follows the agent contract and streams like a canvas agent."""
import json
from types import SimpleNamespace
from uuid import uuid4

import httpx

from conftest import requires_agentcore_api, run_async


def _target():
    from agentcore.api.coded_agents import CodedAgentTarget

    return CodedAgentTarget(id=uuid4(), agent_id=uuid4(), agent_name="hr-agent", agent_description=None,
                            org_id=uuid4(), dept_id=None, version_number=1, environment="uat",
                            url="https://hr-agent-uat.example", deployed_by=None)


def _fake(monkeypatch, handler):
    from agentcore.api import coded_agents

    async def key(_target):
        return "hxa_secret"

    real = httpx.AsyncClient
    monkeypatch.setattr(coded_agents, "_key", key)
    monkeypatch.setattr(coded_agents.httpx, "AsyncClient",
                        lambda **kw: real(transport=httpx.MockTransport(handler), **kw))


@requires_agentcore_api
def test_streamed_tokens_reach_the_chat_like_a_canvas_agents(monkeypatch):
    from agentcore.api import coded_agents

    seen = []

    def agent(request):
        seen.append((request.url.path, request.headers["authorization"], json.loads(request.content)["input"]))
        body = "".join(f"data: {json.dumps(e)}\n\n" for e in (
            {"type": "token", "text": "Hel"}, {"type": "token", "text": "lo"}, {"type": "end", "output": "Hello"}))
        return httpx.Response(200, text=body, headers={"content-type": "text/event-stream"})

    _fake(monkeypatch, agent)
    tokens = []
    events = SimpleNamespace(on_token=lambda data: tokens.append(data["chunk"]))
    text, interrupted, blocks = run_async(coded_agents.call(
        _target(), input_value="hi", session_id="s1", stream=True, event_manager=events,
        agent_id="ignored", env="1", version="v1"))    # the canvas arguments are accepted and ignored
    assert (text, interrupted, blocks) == ("Hello", False, []) and tokens == ["Hel", "lo"]
    assert seen == [("/stream", "Bearer hxa_secret", "hi")]


@requires_agentcore_api
def test_an_agent_without_stream_answers_through_invoke(monkeypatch):
    from agentcore.api import coded_agents

    def agent(request):
        if request.url.path == "/stream":
            return httpx.Response(404)
        return httpx.Response(200, json={"output": "one piece"})

    _fake(monkeypatch, agent)
    events = SimpleNamespace(on_token=lambda data: None)
    assert run_async(coded_agents.call(_target(), input_value="hi", session_id="s", stream=True,
                                       event_manager=events))[0] == "one piece"


@requires_agentcore_api
def test_the_orchestrator_sends_coded_agents_down_their_own_path(monkeypatch):
    from agentcore.api import coded_agents, orchestrator

    async def coded(target, **kw):
        return f"coded:{kw['input_value']}", False, []

    async def canvas(**kw):
        return "canvas", False, []

    monkeypatch.setattr(coded_agents, "call", coded)
    monkeypatch.setattr(orchestrator, "_orch_call_run_api", canvas)
    assert run_async(orchestrator._orch_call(_target(), input_value="hi", session_id="s"))[0] == "coded:hi"
    assert run_async(orchestrator._orch_call(SimpleNamespace(agent_name="canvas"), input_value="hi"))[0] == "canvas"
