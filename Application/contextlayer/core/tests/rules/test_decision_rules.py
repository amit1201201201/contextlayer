"""The evaluator, and the ways a rule engine quietly returns a wrong answer.

Every test here is a case where the obvious implementation produces a confident
answer that is wrong — which in a claims or compensation context is materially
worse than no answer at all.
"""

from __future__ import annotations

import pytest

from app.graph.decision_rules import INPUT_REF, RuleRefused, _all_hold, _rhs, _test

pytestmark = pytest.mark.rules


# --------------------------------------------------------------------------
#  A missing input refuses rather than defaulting
# --------------------------------------------------------------------------
def test_a_missing_input_refuses():
    """`inputs.get(name)` returning None makes `None > 5` a TypeError at best
    and a silent False at worst. A rule that answers 'no' because a value was
    absent is how a claim gets wrongly rejected."""
    with pytest.raises(RuleRefused, match="was not supplied"):
        _test({"input": "salary", "op": ">", "value": 100}, {"grade": "M3"})


def test_the_refusal_names_the_missing_input():
    with pytest.raises(RuleRefused, match="'salary'"):
        _test({"input": "salary", "op": ">", "value": 100}, {})


def test_a_present_but_falsy_input_is_not_treated_as_missing():
    """Zero is a value. Refusing on it would make every legitimate zero a
    refusal — and zero is the interesting case in most financial rules."""
    assert _test({"input": "amount", "op": "==", "value": 0}, {"amount": 0}) is True


def test_a_present_none_is_a_value_not_an_absence():
    assert _test({"input": "x", "op": "==", "value": None}, {"x": None}) is True


# --------------------------------------------------------------------------
#  Comparisons come from a closed vocabulary, never from eval
# --------------------------------------------------------------------------
def test_an_unknown_operator_refuses_and_lists_the_valid_ones():
    with pytest.raises(RuleRefused, match="not a supported comparison"):
        _test({"input": "x", "op": "=~", "value": 1}, {"x": 1})


def test_no_operator_executes_arbitrary_text():
    """A rule engine that evaluates expression strings from the database is a
    remote-code-execution surface wearing a business-rules hat."""
    with pytest.raises(RuleRefused):
        _test({"input": "x", "op": "__import__('os').system", "value": 1}, {"x": 1})


def test_comparing_incompatible_types_refuses_with_a_readable_reason():
    """The commonest real failure: a number arrives as text from a source."""
    with pytest.raises(RuleRefused, match="arrived as text"):
        _test({"input": "rent", "op": ">", "value": 100}, {"rent": "9000"})


@pytest.mark.parametrize("op,left,right", [
    ("==", 5, 5),
    ("!=", 5, 6),
    ("<", 4, 5),
    ("<=", 5, 5),
    (">", 6, 5),
    (">=", 5, 5),
    ("in", "ICU", ["ICU", "HDU"]),
    ("not_in", "General", ["ICU"]),
    ("between", 5, [1, 10]),
    ("contains", "room rent cap", "rent"),
    ("matches", "INV-2026", "INV"),
])
def test_every_registered_operator_works(op, left, right):
    assert _test({"input": "x", "op": op, "value": right}, {"x": left}) is True


# --------------------------------------------------------------------------
#  A condition may reference another input
# --------------------------------------------------------------------------
def test_a_value_can_reference_another_input():
    """Real rules compare two values — room rent against THE CAP. A right-hand
    side that can only be a constant forces the caller to pre-compute the
    comparison, which puts the arithmetic back outside the evaluator."""
    assert _test(
        {"input": "rent", "op": ">", "value": INPUT_REF + "cap"},
        {"rent": 9000, "cap": 5000},
    ) is True


def test_a_reference_to_a_missing_input_refuses():
    with pytest.raises(RuleRefused, match="'cap'"):
        _test({"input": "rent", "op": ">", "value": INPUT_REF + "cap"}, {"rent": 9000})


def test_a_bare_prefix_is_a_literal_not_an_empty_reference():
    """The prefix is load-bearing, so its edge is worth pinning."""
    assert _rhs(INPUT_REF, {}) == INPUT_REF


def test_list_members_may_themselves_be_references():
    assert _rhs([INPUT_REF + "lo", INPUT_REF + "hi"], {"lo": 1, "hi": 10}) == [1, 10]


# --------------------------------------------------------------------------
#  Conjunction
# --------------------------------------------------------------------------
def test_all_conditions_must_hold():
    inputs = {"a": 1, "b": 2}
    assert _all_hold([{"input": "a", "op": "==", "value": 1},
                      {"input": "b", "op": "==", "value": 2}], inputs) is True
    assert _all_hold([{"input": "a", "op": "==", "value": 1},
                      {"input": "b", "op": "==", "value": 99}], inputs) is False


def test_no_conditions_is_vacuously_true():
    """An empty band matches everything, which is correct for a catch-all tier
    and is why bands are ORDERED — a catch-all placed first would swallow every
    case behind it."""
    assert _all_hold([], {}) is True
    assert _all_hold(None, {}) is True
