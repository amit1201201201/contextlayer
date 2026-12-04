"""The derivation loop: what flows, what stops, and what must never multiply."""

from __future__ import annotations

import pytest

from app.pulse.derive import DEBOUNCE_SECONDS, MAX_DEPTH, MEANING_LEVEL, plan

pytestmark = pytest.mark.pulse


def test_a_row_change_is_not_meaning_level():
    """The most important entry in the table, asserted by its absence.

    A changed row is the source being the source — the graph never held that
    value, so nothing in it can now be wrong. Classifying it as meaning-level
    would gate every ordinary write and make the queue unusable within a day.
    """
    assert "row_changed" not in MEANING_LEVEL


@pytest.mark.parametrize("kind", [
    "column_added", "column_removed", "column_type_changed",
    "table_removed", "passage_changed", "document_removed",
])
def test_structural_and_document_changes_are_meaning_level(kind):
    assert kind in MEANING_LEVEL
    assert MEANING_LEVEL[kind], "every meaning-level kind must say WHY it stops"


def test_many_events_on_one_target_collapse_to_one_unit():
    """Ten thousand row changes in one table are one refresh. Without this the
    loop turns a routine bulk load into a self-inflicted outage, and the first
    production ETL finds it."""
    events = [{"kind": "row_changed", "resource": "db:public.patients"}] * 10_000

    planned, debounced = plan(None, lake_id="L", events=events)

    assert len(planned) == 1
    assert debounced == 9_999
    assert planned[0]["count"] == 10_000


def test_data_and_meaning_changes_on_one_target_do_not_collapse_together():
    """Two column additions debounce together. A column addition and a row
    change are different work with different outcomes and must stay apart —
    collapsing them would let a gated change hide inside a flowed one."""
    events = [
        {"kind": "row_changed", "resource": "t"},
        {"kind": "column_added", "resource": "t"},
        {"kind": "column_removed", "resource": "t"},
    ]

    planned, _ = plan(None, lake_id="L", events=events)

    assert len(planned) == 2
    meaning = [u for u in planned if u["meaning_level"]]
    assert len(meaning) == 1
    assert meaning[0]["count"] == 2


def test_different_targets_never_collapse():
    events = [{"kind": "row_changed", "resource": f"t{i}"} for i in range(5)]

    planned, debounced = plan(None, lake_id="L", events=events)

    assert len(planned) == 5
    assert debounced == 0


def test_an_empty_batch_plans_nothing():
    planned, debounced = plan(None, lake_id="L", events=[])
    assert planned == []
    assert debounced == 0


def test_the_debounce_key_is_stable_for_one_target():
    """The key dedupes queue items across runs. If it varied, every pass would
    raise a fresh item and the queue would multiply under a nightly load."""
    a, _ = plan(None, lake_id="L", events=[{"kind": "column_added", "resource": "t"}])
    b, _ = plan(None, lake_id="L", events=[{"kind": "column_added", "resource": "t"}])

    assert a[0]["debounce_key"] == b[0]["debounce_key"]


def test_the_debounce_key_differs_between_lakes():
    """Two lakes reading the same physical table must not share a queue item."""
    a, _ = plan(None, lake_id="L1", events=[{"kind": "column_added", "resource": "t"}])
    b, _ = plan(None, lake_id="L2", events=[{"kind": "column_added", "resource": "t"}])

    assert a[0]["debounce_key"] != b[0]["debounce_key"]


def test_a_passage_change_is_keyed_on_the_passage_not_the_resource():
    """Document events carry no `resource`, so keying on it alone would collapse
    every edited passage in a lake into one queue item."""
    events = [
        {"kind": "passage_changed", "passage_id": "p1"},
        {"kind": "passage_changed", "passage_id": "p2"},
    ]

    planned, debounced = plan(None, lake_id="L", events=events)

    assert len(planned) == 2
    assert debounced == 0


def test_the_bounds_are_stated_rather_than_implied():
    """Both are load-bearing: the window stops a bulk load becoming an outage,
    and the depth cap stops a cyclic graph hanging the worker."""
    assert DEBOUNCE_SECONDS > 0
    assert MAX_DEPTH >= 2
