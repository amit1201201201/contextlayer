"""Phase 4: LangGraph patterns. A stub model stands in for ChatHelix's routing decisions."""
import pytest

pytest.importorskip("langgraph")

from langchain_core.messages import AIMessage  # noqa: E402
from langchain_core.runnables import RunnableLambda  # noqa: E402

from agenthelix.patterns import hierarchical, supervisor, worker_pool  # noqa: E402


class _Router:
    """Routes to each named worker in turn, then FINISHes with what the last worker said."""

    def __init__(self, plan):
        self.plan, self.calls = list(plan), 0

    def with_structured_output(self, schema):
        def decide(messages):
            self.calls += 1
            if self.plan:
                return schema(next=self.plan.pop(0))
            return schema(next="FINISH", answer=f"final: {messages[-1].content}")
        return RunnableLambda(decide)


def _worker(reply):
    return RunnableLambda(lambda state: {"messages": [AIMessage(reply)]})


def test_the_supervisor_routes_then_answers():
    team = supervisor(_Router(["researcher", "writer"]), {"researcher": _worker("found 3 tickets"),
                                                         "writer": _worker("3 open HR tickets")})
    out = team.invoke({"messages": [("user", "summarise")]})
    names = [getattr(m, "name", None) for m in out["messages"]]
    assert names[1:] == ["researcher", "writer", "supervisor"]
    assert out["messages"][-1].content == "final: 3 open HR tickets"


def test_the_supervisor_stops_at_the_step_limit():
    team = supervisor(_Router(["writer"] * 10), {"writer": _worker("again")}, max_turns=2)
    assert "step limit" in team.invoke({"messages": [("user", "loop")]})["messages"][-1].content


def test_hierarchical_and_worker_pool():
    teams = hierarchical(_Router(["hr", "hr-a"]), {"hr": {"hr-a": _worker("a")}})
    assert teams.invoke({"messages": [("user", "x")]})["messages"][-1].name == "supervisor"
    assert worker_pool(lambda n: n * n).invoke({"items": [3, 1, 2]})["results"] == [9, 1, 4]
