"""Published canvas agents bound to this app (`helix bind agent <name>`), through the platform.

    from agenthelix import agents

    reply = agents.invoke("hr-triage", "My laptop was stolen, what now?")
    reply["output"], reply["session_id"]          # pass session_id back to continue the conversation

    for piece in agents.stream("hr-triage", "My laptop was stolen, what now?"):
        print(piece, end="")                      # the answer as it is written

The platform runs the agent's UAT or PROD release, never its draft: UAT for local, DEV and UAT runs, and PROD for
PROD. LangChain and LangGraph: `agenthelix.langchain.agent_runnable("hr-triage")`.
"""
from __future__ import annotations

import json
from collections.abc import Iterator
from urllib.parse import quote

from . import _gateway, trace
from ._gateway import HelixError

__all__ = ["HelixError", "invoke", "stream"]


def invoke(agent: str, input: str, *, session_id: str | None = None) -> dict:  # noqa: A002
    """{"output", "session_id"}."""
    with trace.span(f"agent {agent}", kind="agent", input=input) as span:
        out = _gateway.request("POST", f"/agents/{quote(agent, safe='')}/invoke",
                               {"input": input} | ({"session_id": session_id} if session_id else {}), timeout=300)
        span.output = out.get("output")
    return out


def stream(agent: str, input: str, *, session_id: str | None = None) -> Iterator[str]:  # noqa: A002
    """The agent's answer as it is written, piece by piece. A refusal or a failed run raises HelixError."""
    with trace.span(f"agent {agent}", kind="agent", input=input) as span:
        response = _gateway.request("POST", f"/agents/{quote(agent, safe='')}/stream",
                                    {"input": input} | ({"session_id": session_id} if session_id else {}),
                                    stream=True, timeout=300)
        parts = []
        with response:
            for raw_line in response:
                line = raw_line.decode("utf-8").strip()
                if not line.startswith("data: "):
                    continue
                event = json.loads(line[6:])
                if event.get("type") == "token":
                    parts.append(event.get("text") or "")
                    yield event.get("text") or ""
                elif event.get("type") == "error":
                    raise HelixError(502, event.get("message") or "the agent could not run")
                elif event.get("type") == "end":
                    span.output = event.get("output") or "".join(parts)
                    if not parts and event.get("output"):   # an agent that does not stream answers in one piece
                        yield event["output"]
                    return
