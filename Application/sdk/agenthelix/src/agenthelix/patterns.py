"""Multi-agent patterns on LangGraph, for the platform's models, tools and agents (SDK plan, Phase 4).

    from agenthelix.langchain import ChatHelix, agent_runnable, mcp_tools
    from agenthelix.patterns import hierarchical, supervisor, worker_pool
    from langgraph.prebuilt import create_react_agent

    researcher = create_react_agent(ChatHelix(), mcp_tools("jira"))
    triage = agent_runnable("hr-triage")                          # a published canvas agent
    team = supervisor(ChatHelix(), {"researcher": researcher, "triage": triage})
    team.invoke({"messages": [("user", "Summarise open HR tickets")]})

- **supervisor:** one model routes the conversation to one worker at a time, and answers itself when done.
- **hierarchical:** a supervisor of supervisors, one per team.
- **worker_pool:** the same worker over many inputs, in parallel.

Every model, tool and agent call inside goes through the gateway, so policy applies per call. Run them with
`config={"callbacks": [HelixTracer()]}` to trace each step.
"""
from __future__ import annotations

import operator
from typing import Annotated, Any, Literal, TypedDict

from langchain_core.messages import AIMessage, SystemMessage
from langgraph.graph import END, START, MessagesState, StateGraph
from langgraph.types import Command, Send
from pydantic import BaseModel, Field, create_model

__all__ = ["hierarchical", "supervisor", "worker_pool"]

FINISH = "FINISH"


class _Team(MessagesState):
    turns: int


def supervisor(model, workers: dict[str, Any], *, prompt: str | None = None, max_turns: int = 8):
    """A graph taking and returning {"messages": [...]}.

    Each worker is any runnable over {"messages": [...]}: a `create_react_agent`, `agent_runnable(...)`, or another
    supervisor. The supervisor sees every reply, then picks the next worker or answers.
    """
    if not workers:
        raise ValueError("supervisor() needs at least one worker")
    names = list(workers)
    route = create_model("Route", next=(Literal[tuple(names + [FINISH])], Field(  # type: ignore[valid-type]
        description=f"The worker to act next, or {FINISH} when the request is answered.")),
        answer=(str, Field("", description=f"With {FINISH}: the final answer to the user.")), __base__=BaseModel)
    router = model.with_structured_output(route)
    system = prompt or (f"You lead a team: {', '.join(names)}. Give the request to one of them at a time; when the "
                        f"conversation answers it, reply {FINISH} with the final answer.")

    def lead(state: _Team) -> Command:
        if state.get("turns", 0) >= max_turns:
            return Command(goto=END, update={"messages": [AIMessage("I could not finish within the step limit.",
                                                                    name="supervisor")]})
        choice = router.invoke([SystemMessage(system), *state["messages"]])
        if choice.next == FINISH:
            return Command(goto=END, update={"messages": [AIMessage(choice.answer or "Done.", name="supervisor")]})
        return Command(goto=choice.next, update={"turns": state.get("turns", 0) + 1})

    def work(name: str, worker):
        def run(state: _Team) -> Command:
            out = worker.invoke({"messages": state["messages"]})
            last = (out.get("messages") or [AIMessage("")])[-1] if isinstance(out, dict) else AIMessage(str(out))
            return Command(goto="supervisor", update={"messages": [AIMessage(last.content, name=name)]})
        return run

    graph = StateGraph(_Team)
    graph.add_node("supervisor", lead)
    for name, worker in workers.items():
        graph.add_node(name, work(name, worker))
    graph.add_edge(START, "supervisor")
    return graph.compile()


def hierarchical(model, teams: dict[str, dict[str, Any]], *, max_turns: int = 8):
    """A supervisor whose workers are teams, each led by its own supervisor."""
    return supervisor(model, {name: supervisor(model, members, max_turns=max_turns) for name, members in teams.items()},
                      max_turns=max_turns)


class _Pool(TypedDict, total=False):
    items: list
    item: Any
    index: int
    done: Annotated[list, operator.add]      # (index, result) pairs, in whatever order the workers finish
    results: list


def worker_pool(worker):
    """A graph taking {"items": [...]} and returning {"results": [...]} in the same order, each item run through
    `worker` (a runnable or a function) in parallel. LangGraph's `max_concurrency` config bounds it."""
    run = worker.invoke if hasattr(worker, "invoke") else worker

    def fan_out(state: _Pool):
        items = state.get("items") or []
        return [Send("work", {"item": item, "index": i}) for i, item in enumerate(items)] if items else ["gather"]

    def work(state: _Pool) -> dict:
        return {"done": [(state["index"], run(state["item"]))]}

    def gather(state: _Pool) -> dict:
        return {"results": [r for _, r in sorted(state.get("done") or [], key=lambda p: p[0])]}

    graph = StateGraph(_Pool)
    graph.add_node("work", work)
    graph.add_node("gather", gather)
    graph.add_conditional_edges(START, fan_out, ["work", "gather"])
    graph.add_edge("work", "gather")
    graph.add_edge("gather", END)
    return graph.compile()
