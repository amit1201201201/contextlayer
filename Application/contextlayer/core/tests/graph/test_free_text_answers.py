"""A reviewer's own words are never replaced by a machine's reading of them.

The third option on the pause exists because two buttons could not hold what a
reviewer actually knows -- *"same person, but payroll wins"*, *"only from
2024"*, *"ask Priya, she owns this"*. Each of those was previously flattened
into whichever button was nearest, and the knowledge was lost at the exact
moment somebody volunteered it.

Two properties make that safe, and both are asserted here rather than trusted:
the model may only choose from the decisions that already exist, and an answer
it cannot read parks the question instead of picking the closest match.
"""

from __future__ import annotations

import ast
import inspect
import textwrap

from app.graph import reconcile


def test_the_model_cannot_invent_an_eighth_decision() -> None:
    """`_INTERPRETABLE` is the seven, plus an explicit way to decline."""
    assert reconcile._INTERPRETABLE == reconcile.DECISIONS | {"unclear"}, (
        "the interpreter's vocabulary has drifted from the decisions the "
        "system can actually record"
    )


def test_unclear_parks_rather_than_guessing() -> None:
    """An answer about something else must not become a decision.

    A reader with no way to say "this does not settle it" will always find
    something to settle, so the escape has to exist AND has to land on park.
    """
    src = textwrap.dedent(inspect.getsource(reconcile.interpret))
    tree = ast.parse(src)

    returns = [
        n for n in ast.walk(tree)
        if isinstance(n, ast.Return) and isinstance(n.value, ast.Dict)
    ]
    assert returns, "interpret no longer returns dicts -- check this test"

    actions = set()
    for node in returns:
        for k, v in zip(node.value.keys, node.value.values):
            if (isinstance(k, ast.Constant) and k.value == "action"
                    and isinstance(v, ast.Constant)):
                actions.add(v.value)

    assert actions == {"park"}, (
        "every hard-coded return in `interpret` must be `park`. Any other "
        f"literal is the function deciding something itself: {sorted(actions)}"
    )


def test_an_unreadable_answer_is_flagged_not_hidden() -> None:
    """`interpreted=False` is what tells the caller to stop.

    Without it a parked answer is indistinguishable from a deliberate park, and
    the compose flow would resume past a checkpoint nobody actually settled.
    """
    src = textwrap.dedent(inspect.getsource(reconcile.interpret))
    tree = ast.parse(src)

    flags = {
        v.value
        for n in ast.walk(tree) if isinstance(n, ast.Return)
        and isinstance(n.value, ast.Dict)
        for k, v in zip(n.value.keys, n.value.values)
        if isinstance(k, ast.Constant) and k.value == "interpreted"
        and isinstance(v, ast.Constant)
    }
    assert False in flags, (
        "no path reports `interpreted: False`, so a caller cannot tell a "
        "confident reading from a failed one"
    )


def test_the_route_stores_the_words_verbatim() -> None:
    """`reason` must be the human's text, not the model's paraphrase."""
    from app.api import reconcile_routes

    src = textwrap.dedent(inspect.getsource(reconcile_routes.answer_proposal))
    tree = ast.parse(src)

    decide_calls = [
        n for n in ast.walk(tree)
        if isinstance(n, ast.Call) and getattr(n.func, "attr", None) == "decide"
    ]
    assert decide_calls, "the answer route no longer records a decision"

    for call in decide_calls:
        reason = next((k.value for k in call.keywords if k.arg == "reason"), None)
        assert isinstance(reason, ast.Attribute) and reason.attr == "answer", (
            "`reason` must be `body.answer` -- the reviewer's exact words. "
            "Storing the interpretation here would erase what they said and "
            "leave only what a model made of it."
        )
