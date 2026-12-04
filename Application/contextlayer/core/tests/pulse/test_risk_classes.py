"""The gate, on the vocabulary the database can actually store.

The defect: Pulse had two meaning-level tables whose intersection was EMPTY.
`events.MEANING_LEVEL` matched the `helix_change_events.kind` CHECK;
`derive.MEANING_LEVEL` matched nothing storable. The live route used the second,
so every genuinely captured event classified as data-level and the gate could
not fire from a real event — only from a hand-authored request body.

The first test here is the one that could not pass before: a captured event of
each storable kind must reach a decision.
"""
from __future__ import annotations

import pytest

from app.pulse import events, risk


# --------------------------------------------------------------------------- #
#  The regression
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("kind", ["row_change", "schema_change", "doc_added",
                                  "doc_modified", "doc_removed"])
def test_every_storable_event_kind_reaches_a_decision(kind):
    """Every kind the CHECK permits, classified.

    Previously a captured `schema_change` was tested against a table containing
    `column_added` / `table_removed` / `passage_changed` and matched none of
    them, so it flowed as data-level — the gate was unreachable from capture.
    """
    cls, why = risk.classify(kind, {"added": ["x"]})
    assert cls in risk.ORDER
    assert why and len(why) > 20, "a class with no reason is a number to interpret"


def test_the_classifier_covers_the_databases_own_check_set():
    """Asserted against the constraint, not against a copy of it.

    The two vocabularies drifted precisely because nothing tied either to the
    CHECK. This ties one.
    """
    from pathlib import Path
    import re

    src = Path("app/models/connect.py").read_text(encoding="utf-8")
    m = re.search(r"kind IN \(([^)]*)\)", src)
    assert m, "could not find the helix_change_events.kind CHECK"
    storable = {k.strip().strip("'") for k in m.group(1).split(",")}

    for kind in storable:
        cls, _ = risk.classify(kind, {})
        assert cls in risk.ORDER, f"{kind} is storable and unclassified"


def test_the_old_derive_vocabulary_is_no_longer_the_gate():
    """`column_added` and friends are not event KINDS — they are detail.

    They were the right distinctions in the wrong place: as kinds the CHECK
    constrains, rather than as a reading of what an event says.
    """
    assert "column_added" not in events.MEANING_LEVEL
    # And the granularity survived the move.
    added, _ = risk.classify("schema_change", {"added": ["salary_band"]})
    removed, _ = risk.classify("schema_change", {"removed": ["salary_band"]})
    assert added != removed, (
        "A column added and a column removed collapsed to one class — which is "
        "exactly the distinction the old vocabulary existed to make."
    )


# --------------------------------------------------------------------------- #
#  The four classes
# --------------------------------------------------------------------------- #
def test_a_row_change_is_a_safe_refresh():
    """The graph never held the value, so nothing it asserts can be wrong."""
    cls, _ = risk.classify("row_change", {})
    assert cls == risk.SAFE_REFRESH
    assert cls in risk.AUTOMATIC


def test_a_new_column_proposes_and_does_not_apply():
    cls, why = risk.classify("schema_change", {"change": "object_added",
                                               "columns": ["bonus_pct"]})
    assert cls == risk.PROPOSAL_ONLY
    assert cls in risk.AUTOMATIC, "proposing is safe; it writes candidates"
    assert "propos" in why.lower()


def test_a_removed_column_requires_review():
    """Refreshing cannot fix a definition whose column vanished."""
    cls, why = risk.classify("schema_change", {"removed": ["grade_code"]})
    assert cls == risk.REVIEW_REQUIRED
    assert cls not in risk.AUTOMATIC
    assert "grade_code" in why, "the reason must name what actually went"


def test_a_removed_object_is_blocked_not_merely_reviewed():
    """Everything grounded in it now cites something that does not exist."""
    cls, _ = risk.classify("schema_change", {"change": "object_removed"})
    assert cls == risk.BLOCKED


def test_a_removed_document_is_blocked():
    cls, _ = risk.classify("doc_removed", {})
    assert cls == risk.BLOCKED


def test_an_edited_document_requires_review():
    """Only a reader can say whether the definition still matches its source."""
    cls, _ = risk.classify("doc_modified", {})
    assert cls == risk.REVIEW_REQUIRED


# --------------------------------------------------------------------------- #
#  The conservative defaults
# --------------------------------------------------------------------------- #
def test_a_schema_change_of_unknown_shape_is_not_assumed_safe():
    """"We cannot tell what changed" is not evidence that nothing did."""
    cls, why = risk.classify("schema_change", {})
    assert cls == risk.REVIEW_REQUIRED
    assert "does not say how" in why


def test_an_unrecognised_kind_is_not_assumed_safe():
    cls, _ = risk.classify("something_new", {})
    assert cls == risk.REVIEW_REQUIRED


def test_a_batch_takes_the_worst_class_not_the_common_one():
    """THE property that makes debouncing safe.

    Ten thousand row changes and one dropped column is a review-required batch.
    Anything that let the majority win would be a mechanism for hiding exactly
    the event that mattered — and debouncing means batches like this are the
    normal case, not the edge case.
    """
    batch = [{"kind": "row_change", "detail": {}} for _ in range(10_000)]
    batch.append({"kind": "schema_change", "detail": {"removed": ["net_amount"]}})

    cls, reasons = risk.for_events(batch)
    assert cls == risk.REVIEW_REQUIRED
    assert any("net_amount" in r for r in reasons), (
        "the deciding reason must survive truncation of the reason list"
    )


def test_escalation_never_relaxes():
    for a in risk.ORDER:
        for b in risk.ORDER:
            out = risk.escalate(a, b)
            assert risk.ORDER.index(out) >= max(risk.ORDER.index(a), risk.ORDER.index(b))


def test_only_the_two_safe_classes_may_run_unattended():
    """The gate, as data rather than as a branch somebody can forget."""
    assert risk.AUTOMATIC == {risk.SAFE_REFRESH, risk.PROPOSAL_ONLY}
    assert risk.REVIEW_REQUIRED not in risk.AUTOMATIC
    assert risk.BLOCKED not in risk.AUTOMATIC
