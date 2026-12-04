"""The typed-extraction contract: parse deterministically, discard honestly."""

from __future__ import annotations

from app.autopilot.extraction_prompts import (
    DONE_MARK,
    FIELD_DELIM,
    MORE_MARK,
    RECORD_DELIM,
    parse_typed_records,
    typed_extraction_prompt,
)

D = FIELD_DELIM


def rec(*parts: str) -> str:
    return D.join(parts)


def test_prompt_carries_registry_types_and_verbs_and_passage_ids():
    p = typed_extraction_prompt(
        node_types=["Entity", "Business Rule"],
        edge_verbs=["governs", "measures"],
        passages=[{"id": "p-1", "text": "Lactate above 2.0 requires escalation."}],
    )
    assert "governs, measures" in p
    assert "[passage p-1]" in p
    assert "PROPOSAL" in p  # the covenant is stated to the model


def test_well_formed_records_parse_into_typed_drafts():
    raw = RECORD_DELIM.join([
        rec("business_rule", "Lactate escalation", "Escalate within 30 minutes",
            "Sepsis Committee", "p-1", '"Lactate above 2.0 requires escalation."'),
        rec("relationship", "Prescription", "governs", "Dispensing", "p-2",
            '"Every prescription governs one dispensing event."'),
    ]) + DONE_MARK
    out = parse_typed_records(raw, allowed_verbs={"governs"})
    assert out.discarded == 0 and not out.truncated
    rule, rel = (r.as_draft() for r in out.records)
    assert rule["title"] == "Lactate escalation"
    assert rule["authority"] == "Sepsis Committee"
    assert rule["quote"].startswith("Lactate above")
    assert rel["verb"] == "governs" and rel["from"] == "Prescription"


def test_unsanctioned_verb_is_discarded_not_repaired():
    raw = rec("relationship", "A", "contraindicates", "B", "p-1", '"A contraindicates B."')
    out = parse_typed_records(raw, allowed_verbs={"governs"})
    assert out.records == [] and out.discarded == 1


def test_record_without_evidence_is_discarded():
    # No quote: an assertion, not a proposal.
    raw = rec("entity", "Patient", "A person receiving care", "p-1", '""')
    out = parse_typed_records(raw)
    assert out.records == [] and out.discarded == 1


def test_wrong_arity_and_unknown_kind_are_counted():
    raw = RECORD_DELIM.join([
        rec("entity", "Patient", "p-1", '"short"'),          # missing a field
        rec("community_report", "x", "y", "p-1", '"z"'),      # GraphRAG kind Helix has no home for
    ])
    out = parse_typed_records(raw)
    assert out.records == [] and out.discarded == 2


def test_more_marker_reports_truncation_to_the_caller():
    raw = rec("entity", "Drug", "A formulary agent", "p-3", '"Agents are listed."') + MORE_MARK
    out = parse_typed_records(raw)
    assert out.truncated is True and len(out.records) == 1
