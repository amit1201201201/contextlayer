"""What a model returns is not always JSON with nothing around it.

Every case here is a shape that reached a caller in production and was reported
as "could not be parsed as JSON" -- accurate, and indistinguishable from a model
that returned nonsense. The old three-line heuristic (first `{` to last `}`) is
right for prose-then-object and wrong for everything else.
"""

from __future__ import annotations

import json

import pytest

from app.model.jsonish import parse_object


# --------------------------------------------------------------------------- #
# The shapes that used to fail
# --------------------------------------------------------------------------- #

def test_reasoning_that_discusses_braces_before_answering():
    """THE reported failure.

    A reasoning model's working names the very keys it is about to emit, so the
    first `{` is in a SENTENCE. First-to-last then spans prose plus object and
    parses as neither.
    """
    raw = (
        'First I should decide what goes in {"description": ...}. The user '
        "asked for a summary, so I will produce:\n"
        '{"description": "A framework document.", "sections": ["Ratings"]}'
    )
    # The old heuristic, stated plainly, so the regression is visible.
    start, end = raw.find("{"), raw.rfind("}")
    with pytest.raises(json.JSONDecodeError):
        json.loads(raw[start:end + 1])

    assert parse_object(raw) == {
        "description": "A framework document.",
        "sections": ["Ratings"],
    }


def test_think_wrapper_is_working_not_answer():
    raw = (
        "<think>The outline needs {sections}. I'll use three.</think>\n"
        '{"outline": ["a", "b", "c"]}'
    )
    assert parse_object(raw) == {"outline": ["a", "b", "c"]}


def test_fenced_answer_wins_over_surrounding_prose():
    raw = (
        "Considering {options} here.\n"
        '```json\n{"needs_data": true, "sql": "SELECT 1"}\n```\n'
        "Let me know if that helps."
    )
    assert parse_object(raw)["sql"] == "SELECT 1"


def test_brace_inside_a_string_is_not_a_nesting_level():
    """Counting raw braces ends the span in the middle of a value."""
    raw = '{"note": "use {curly} braces", "n": 1}'
    assert parse_object(raw) == {"note": "use {curly} braces", "n": 1}


def test_escaped_quote_does_not_end_the_string():
    raw = r'{"quote": "she said \"hello\" {twice}", "n": 2}'
    assert parse_object(raw)["n"] == 2


# --------------------------------------------------------------------------- #
# Choosing among several objects
# --------------------------------------------------------------------------- #

def test_require_picks_the_object_the_caller_wants():
    """A response may hold several objects. `require` says which one."""
    raw = (
        '{"scratch": "a longer object that is not the answer at all, padded"}\n'
        '{"records": [{"subject": "A"}]}'
    )
    assert parse_object(raw, require=lambda o: "records" in o) == {
        "records": [{"subject": "A"}]
    }


def test_without_require_the_longest_object_wins():
    """A fragment discussed before the answer should not beat the answer."""
    raw = '{"a": 1} and then the real one {"a": 1, "b": 2, "c": 3}'
    assert parse_object(raw) == {"a": 1, "b": 2, "c": 3}


def test_require_that_matches_nothing_returns_none():
    assert parse_object('{"a": 1}', require=lambda o: "records" in o) is None


# --------------------------------------------------------------------------- #
# What it deliberately does NOT do
# --------------------------------------------------------------------------- #

def test_truncated_output_is_not_repaired():
    """A cut-off object is missing data. Completing it invents content the
    model never produced, and the caller would report success."""
    assert parse_object('{"records": [{"subject": "A"}, {"subj') is None


def test_a_bare_array_is_not_an_object():
    """Callers all do `.get(...)`. Returning a list would fail at the caller."""
    assert parse_object('[{"a": 1}]') is None


def test_a_scalar_is_not_an_object():
    assert parse_object('"just a string"') is None
    assert parse_object("42") is None


def test_nothing_in_returns_none_not_an_exception():
    for empty in (None, "", "   ", "no json here at all"):
        assert parse_object(empty) is None


def test_only_thinking_and_no_answer_returns_none():
    assert parse_object("<think>I am still deciding {this}.</think>") is None


# --------------------------------------------------------------------------- #
# The ordinary cases must keep working
# --------------------------------------------------------------------------- #

def test_a_clean_object_needs_no_recovery():
    assert parse_object('{"a": 1}') == {"a": 1}


def test_prose_then_object_still_works():
    """What the old heuristic was written for."""
    assert parse_object('Here you go: {"a": 1}') == {"a": 1}


def test_an_object_carrying_text_is_read_from_dot_text():
    """Model results arrive as an object with `.text`, not a bare string."""

    class Result:
        text = '{"a": 1}'

    assert parse_object(Result()) == {"a": 1}


def test_nested_objects_survive_intact():
    raw = 'thinking {about} it: {"outer": {"inner": {"deep": [1, 2]}}}'
    assert parse_object(raw)["outer"]["inner"]["deep"] == [1, 2]
