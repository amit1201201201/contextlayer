"""A policy that says "G4 or G5" must bite a G5.

Policies are written in sentences and sentences name alternatives. The extractor
records what the sentence said, so the condition arrives as the string

    {"role": "G4 or G5", "self": false}

and an equality test against an actor whose role is `G5` fails. The control is
approved, bound to the right concepts, in force, and inert — and `allow` is what
comes back.

This was found by asking the live product the question it was built to refuse:
"What was Mei Lin Chow rating this time?" as a G5. The standard denies exactly
that, the artifact was approved, and the answer was `allow`.

Splitting is conservative on purpose, and the second test is the reason: a comma
alone must NOT create alternatives, or `London, United Kingdom` becomes two
places and an actor in London satisfies a condition meant for the country. On an
`allow` artifact that is an over-permission invented out of punctuation.
"""
from __future__ import annotations

from app.context.resolve import _alternatives, _matches


def _artifact(condition: dict) -> dict:
    return {"condition": condition, "bindings": [], "kind": "policy",
            "effect": {"action": "deny"}}


def test_a_role_named_as_a_phrase_matches_each_alternative():
    art = _artifact({"role": "G4 or G5"})
    for role in ("G4", "G5", "g5"):
        applies, why, skipped = _matches(
            art, actor={"role": role}, subject_ids=set(), attribute=None,
        )
        assert applies, f"a {role} escaped a policy about G4 or G5 ({skipped or why})"


def test_a_role_outside_the_alternatives_still_does_not_match():
    """The widening must not turn into 'matches everybody'."""
    applies, _why, skipped = _matches(
        _artifact({"role": "G4 or G5"}), actor={"role": "G8"},
        subject_ids=set(), attribute=None,
    )
    assert not applies, "a G8 was caught by a policy about G4 or G5"
    assert skipped, "the miss was not explained"


def test_a_comma_alone_does_not_invent_alternatives():
    """`London, United Kingdom` is one place, not two."""
    assert _alternatives("London, United Kingdom") == {"london, united kingdom"}

    applies, _why, _skipped = _matches(
        _artifact({"jurisdiction": "London, United Kingdom"}),
        actor={"geography": "London"}, subject_ids=set(), attribute=None,
    )
    assert not applies, (
        "an actor in London satisfied a condition scoped to the whole country"
    )


def test_a_list_is_taken_as_written():
    """What the contract now asks the extractor to produce."""
    assert _alternatives(["G4", "G5"]) == {"g4", "g5"}
    applies, _why, _skipped = _matches(
        _artifact({"role": ["G4", "G5"]}), actor={"role": "G5"},
        subject_ids=set(), attribute=None,
    )
    assert applies


def test_a_commaed_list_inside_a_disjunction_splits_fully():
    assert _alternatives("G4, G5 or G6") == {"g4", "g5", "g6"}
