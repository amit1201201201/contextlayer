"""The Playground and the MCP tool are two doors onto ONE implementation.

A person rehearsing a question in the Playground and an Agent Fabric agent
calling `ask_with_live_data` must get the same answer to the same question.
That is only true while both call the same function, and nothing in the type
system says they must: they are different routes, in different modules, with
different auth, and each would work perfectly well with its own copy.

This codebase has already paid for that shape once. Accepting an ontology pack
had two paths -- `ontology_routes.accept_synthesis` and `build/accept.py` --
and a fix applied to one left the other quietly wrong.

So the property is asserted rather than assumed. When the catalogue learned to
say which business entity each table records, and the planner learned to choose
a table by it, both surfaces got it in the same commit because there is only one
place to put it. A second implementation would have taken the fix on one door
and left an agent answering from `employees` while a person answered from
`absence_records`.
"""
from __future__ import annotations

import inspect

import pytest

pytestmark = pytest.mark.graph


def _src(fn) -> str:
    return inspect.getsource(fn)


def test_the_playground_asks_through_hybrid():
    from app.api import playground_routes

    src = _src(playground_routes.playground_ask)
    assert "hybrid.ask(" in src, (
        "the Playground no longer answers through the shared pipeline"
    )


def test_the_mcp_live_tool_asks_through_hybrid():
    from app.api import mcp_routes

    dispatch = getattr(mcp_routes, "_dispatch", None) or getattr(mcp_routes, "dispatch")
    src = _src(dispatch)
    assert "ask_with_live_data" in src
    assert "hybrid.ask(" in src, (
        "the MCP tool has grown its own answering path; a fix to one door now "
        "leaves the other wrong"
    )


def test_both_reach_the_same_catalogue():
    """The specific thing that would silently diverge.

    `records_entities` is what tells the planner which table holds the subject
    of a question. It is built in `hybrid._catalogue`, so any caller of
    `hybrid.ask` gets it and no caller can opt out.
    """
    from app.gateway import hybrid

    assert "records_entities" in _src(hybrid._source_card)
    assert "entities_by_table" in _src(hybrid._catalogue)
    # And the planner is actually told to use it. A field nobody reads is a
    # field that will be deleted by whoever next tidies this file.
    assert "records_entities" in hybrid.PLANNER_PROMPT


def test_the_semantic_only_tool_is_deliberately_separate():
    """`ask_question` answers WITHOUT live rows, and that is a different
    question rather than a worse version of the same one. Asserted so the two
    are not "unified" by someone reading the test above too enthusiastically:
    a consumer without `data:query` must not be handed a SQL-backed answer.
    """
    from app.api import mcp_routes

    dispatch = getattr(mcp_routes, "_dispatch", None) or getattr(mcp_routes, "dispatch")
    src = _src(dispatch)
    ask_q = src.index('if tool == "ask_question"')
    ask_live = src.index('if tool == "ask_with_live_data"')
    assert ask_q < ask_live
    between = src[ask_q:ask_live]
    assert "modes.ask(" in between
    assert "hybrid.ask(" not in between, (
        "the no-live-data tool now reads live rows; a grant without "
        "`data:query` is being answered as though it had one"
    )
