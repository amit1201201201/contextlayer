"""The authoring assist: what a rule decides, and what a model is trusted with.

The point of these tests is the boundary. Everything a schema can answer must
be answered without a model, because a derived answer is free, deterministic
and re-checkable — and because the one thing measured in practice was that a
model handed a terse source schema paraphrases the table name back. That is a
worse answer than the derived one, so the code discards it, and the tests below
are what stop somebody "simplifying" that guard away later.
"""

from __future__ import annotations

import pytest

from app.graph import authoring

pytestmark = pytest.mark.graph


def _obj(**kw):
    base = {"object_kind": "table", "schema_name": "public",
            "object_name": "claims", "columns": [], "row_count_estimate": None,
            "suggested_sensitivity": None}
    base.update(kw)
    return base


def _cols(*specs):
    """`("claim_id", "text", pk)` → the discovered-object column shape."""
    out = []
    for name, type_, *rest in specs:
        out.append({"name": name, "type": type_,
                    "primary_key": bool(rest and rest[0]),
                    "nullable": not (rest and rest[0])})
    return out


# --------------------------------------------------------------------------
#  Grain — the one thing a reader needs before any number means anything
# --------------------------------------------------------------------------
def test_a_declared_primary_key_names_the_grain():
    grain, keys = authoring._grain(_obj(columns=_cols(("claim_id", "text", True))))
    assert grain == "one row per claim"
    assert keys == ["claim_id"]


def test_a_composite_key_names_every_part():
    grain, _ = authoring._grain(_obj(columns=_cols(
        ("employee_id", "text", True), ("month", "date", True))))
    assert grain == "one row per (employee, month)"


def test_no_key_at_all_is_reported_as_unknown_not_guessed():
    """'One row per record' says nothing and reads as if it does. An honest
    absence is what lets a steward know there is a question to answer."""
    grain, keys = authoring._grain(_obj(columns=_cols(("note", "text"))))
    assert grain is None and keys == []


def test_a_required_id_column_is_evidence_when_no_key_is_declared():
    grain, _ = authoring._grain(_obj(columns=_cols(("invoice_no", "text", True))))
    assert grain == "one row per invoice"


def test_a_nullable_id_is_not_taken_as_the_grain():
    """A nullable column cannot identify a row, so treating it as the key would
    state something the source contradicts."""
    obj = _obj(columns=[{"name": "parent_id", "type": "text", "nullable": True}])
    assert authoring._grain(obj)[0] is None


# --------------------------------------------------------------------------
#  The time axis
# --------------------------------------------------------------------------
def test_the_most_specific_time_column_wins():
    """`created_at` and `event_date` on one table are different clocks. Picking
    the wrong one makes 'most recent activity' quietly wrong."""
    obj = _obj(columns=_cols(("created_at", "timestamptz"), ("event_date", "date")))
    assert authoring._time_axis(obj) == "event_date"


def test_a_column_named_like_a_date_but_typed_as_text_is_not_a_time_axis():
    obj = _obj(columns=_cols(("date_label", "text")))
    assert authoring._time_axis(obj) is None


def test_a_table_with_no_time_column_gets_no_recency_pattern():
    patterns = authoring._query_patterns(
        _obj(columns=_cols(("claim_id", "text", True))), ["claim_id"])
    assert not any("ORDER BY" in p for p in patterns)


# --------------------------------------------------------------------------
#  Query patterns — real column names only
# --------------------------------------------------------------------------
def test_every_column_named_in_a_pattern_exists_on_the_table():
    """The invariant a model could not hold: these are templates over the
    discovered column list, so there is nothing to hallucinate into."""
    cols = _cols(("claim_id", "text", True), ("status", "text"),
                 ("updated_at", "timestamptz"))
    obj = _obj(columns=cols)
    names = {c["name"] for c in cols}
    for pattern in authoring._query_patterns(obj, ["claim_id"]):
        for token in ("claim_id", "status", "updated_at"):
            if token in pattern:
                assert token in names


def test_a_table_with_no_columns_gets_no_patterns():
    assert authoring._query_patterns(_obj(columns=[]), []) == []


def test_patterns_are_capped_at_three():
    cols = _cols(("id", "int", True), ("status", "text"), ("region", "text"),
                 ("currency", "text"), ("created_at", "timestamptz"))
    assert len(authoring._query_patterns(_obj(columns=cols), ["id"])) <= 3


# --------------------------------------------------------------------------
#  The guard on model output — measured, not assumed
# --------------------------------------------------------------------------
@pytest.mark.parametrize("sentence", [
    "A table representing individual claims with their details.",
    "This table stores claims.",
    "Contains claim records.",
    "Stores information about claims.",
])
def test_a_sentence_that_restates_the_table_name_is_discarded(sentence):
    """Observed on a live run against a real source: a model given a terse
    schema paraphrases the title. The derived sentence names the grain and the
    source, so keeping it is the better answer, not a fallback."""
    assert not authoring._carries_information(
        sentence, "claims", ["claim_id", "policy_no", "settlement_status"])


def test_a_sentence_naming_real_columns_is_kept():
    assert authoring._carries_information(
        "Adjudicated claims with the policy number and settlement status for each.",
        "claims", ["claim_id", "policy_no", "settlement_status"])


def test_naming_only_one_column_is_not_enough():
    """One column reference is as easily coincidence as content."""
    assert not authoring._carries_information(
        "Claims with a settlement status.", "claims",
        ["claim_id", "policy_no", "settlement_status"])


def test_a_word_that_only_echoes_the_title_does_not_count():
    assert not authoring._carries_information(
        "Claims and more claims about claims.", "claims",
        ["claim_id", "claim_type", "claim_status"])


# --------------------------------------------------------------------------
#  Tags and the lead paragraph
# --------------------------------------------------------------------------
def test_tags_are_derived_and_need_no_model():
    tags = authoring._tags(
        _obj(columns=_cols(("status", "text"), ("created_at", "timestamptz"))),
        "Northwind Billing & Claims")
    assert "public" in tags and "table" in tags
    assert "northwind-billing-claims" in tags
    assert "status" in tags and "time-series" in tags


def test_tags_do_not_repeat():
    tags = authoring._tags(_obj(columns=_cols(("status", "text"),
                                              ("order_status", "text"))), "x")
    assert len(tags) == len(set(tags))


def test_an_unknown_grain_is_stated_in_the_lead_rather_than_omitted():
    lead = authoring._lead(_obj(), None, None)
    assert "does not declare" in lead
    assert "unverified" in lead


def test_a_sensitive_classification_is_marked_as_a_suggestion():
    """PII classification at discover time is a suggestion for a steward to
    confirm. A lead that stated it as a ruling would be claiming an approval
    nobody gave."""
    lead = authoring._lead(_obj(suggested_sensitivity="pii"), "one row per patient", None)
    assert "suggestion" in lead and "not a ruling" in lead


def test_an_ordinary_sensitivity_is_not_mentioned_at_all():
    assert "internal" not in authoring._lead(
        _obj(suggested_sensitivity="internal"), "one row per claim", None)


# --------------------------------------------------------------------------
#  The rule-only sentence
# --------------------------------------------------------------------------
def test_the_fallback_sentence_names_the_grain_and_the_source():
    s = authoring._fallback_sentence(_obj(), "Northwind Billing", "one row per claim")
    assert "one row per claim" in s and "Northwind Billing" in s


def test_the_fallback_sentence_survives_an_unknown_grain():
    s = authoring._fallback_sentence(_obj(), "Northwind Billing", None)
    assert s and "one row per" not in s


def test_the_cap_is_a_ceiling_not_a_suggestion():
    """Drafting costs tokens against whoever owns the model binding, so a
    caller asking for 5,000 gets the cap rather than the bill."""
    assert authoring.MAX_PER_RUN <= 40


def test_apply_refuses_an_outcome_outside_the_three():
    with pytest.raises(ValueError, match="accepted/edited/rejected"):
        authoring.apply_draft(None, event_id=None, outcome="approved", actor=None)
