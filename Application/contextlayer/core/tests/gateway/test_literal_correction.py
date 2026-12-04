"""A near-miss filter value is corrected, never invented.

Shown `component: ['Base salary', 'Income tax', 'Pension contribution']` and
asked about pensions, the planner writes `component = 'Pension'`. It found the
right column and truncated the value; the query is valid, returns nothing, and
raises no error. Telling the model harder does not fix it -- it had the list.

So the correction is a rule rather than a request, and the bar is high enough
that it cannot become a guess.
"""

from __future__ import annotations

from app.gateway.hybrid import _correct_literals

VOCAB = {"component": ["Base salary", "Income tax", "Pension contribution"]}


def test_a_unique_prefix_is_completed() -> None:
    out = _correct_literals("SELECT a FROM t WHERE l.component = 'Pension'", VOCAB)
    assert out is not None and "Pension contribution" in out


def test_case_is_ignored() -> None:
    out = _correct_literals("SELECT a FROM t WHERE l.component = 'pension'", VOCAB)
    assert out is not None and "Pension contribution" in out


def test_an_ambiguous_fragment_is_left_alone() -> None:
    """Two candidates is not a near miss, it is a question."""
    assert _correct_literals("SELECT a FROM t WHERE l.component = 'a'", VOCAB) is None


def test_an_exact_value_is_not_rewritten() -> None:
    assert _correct_literals(
        "SELECT a FROM t WHERE l.component = 'Income tax'", VOCAB
    ) is None


def test_an_unrelated_value_is_left_alone() -> None:
    """Nothing like it means the empty result is the honest answer."""
    assert _correct_literals(
        "SELECT a FROM t WHERE l.component = 'Bonus'", VOCAB
    ) is None


def test_a_column_with_no_vocabulary_is_untouched() -> None:
    assert _correct_literals(
        "SELECT a FROM t WHERE l.other = 'Pension'", VOCAB
    ) is None


def test_unparseable_sql_does_not_raise() -> None:
    assert _correct_literals("this is not sql", VOCAB) is None
