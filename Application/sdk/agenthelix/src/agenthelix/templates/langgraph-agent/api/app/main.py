"""__APP__: a LangGraph team on Agent Helix.

A supervisor routes each request to its workers. Every model, tool and agent call goes through the platform, so the
organisation's policy applies to each one. To add workers:
- a bound MCP server: `helix bind mcp jira`, then `mcp_tools("jira")`;
- a published canvas agent: `helix bind agent hr-triage`, then `agent_runnable("hr-triage")`.

Steps are traced to the app page and to Observability.
"""
import logging
import os

from fastapi import FastAPI, Header, HTTPException
from fastapi.responses import StreamingResponse
from langgraph.prebuilt import create_react_agent

from agenthelix import agent
from agenthelix.langchain import ChatHelix, HelixTracer
from agenthelix.patterns import supervisor

logging.basicConfig(level=os.environ.get("LOG_LEVEL", "info").upper())
app = FastAPI(title="__APP__")


def team():
    model = ChatHelix()
    writer = create_react_agent(model, [], prompt="You write clear, short answers from what the team found.")
    workers = {"writer": writer}
    # workers["researcher"] = create_react_agent(model, mcp_tools("jira"))    # after `helix bind mcp jira`
    # workers["triage"] = agent_runnable("hr-triage")                          # after `helix bind agent hr-triage`
    return supervisor(model, workers)


TEAM = team()


def answer(question: str, caller: dict | None = None) -> str:
    # Who is asking (from the platform), so the team can answer "my leave balance" for the right person.
    who = f"The person asking is {caller.get('name') or caller.get('email')} ({caller.get('email')}).\n\n" if caller else ""
    out = TEAM.invoke({"messages": [("user", who + question)]}, config={"callbacks": [HelixTracer()]})
    return out["messages"][-1].content


@app.get("/health")
def health():
    return {"status": "ok"}


@app.post("/invoke")
def invoke(body: dict, authorization: str = Header(None)):
    if not agent.authorized(authorization):
        raise HTTPException(401)
    return {"output": answer(body["input"], agent.caller(body))}


@app.post("/stream")
def stream(body: dict, authorization: str = Header(None)):
    if not agent.authorized(authorization):
        raise HTTPException(401)
    return StreamingResponse(agent.events([answer(body["input"], agent.caller(body))]), media_type="text/event-stream")
