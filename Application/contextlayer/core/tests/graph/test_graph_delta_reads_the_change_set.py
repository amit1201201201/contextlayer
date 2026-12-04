"""Reading a change set is where an incremental update gets dangerous.

Every other part of the delta is a MERGE, and a MERGE that runs on the wrong
input writes something harmless. The prune path DELETES, and it deletes from a
store with no undo — so what it deletes is decided entirely by these functions,
and each one of them is a way to remove the wrong thing.

The rules being pinned here:

  · A removal is only ever acted on with EXPLICIT evidence. A source that failed
    to read is not a source that is gone.
  · A reported object name is matched against what the graph actually holds,
    never against a key constructed from the name. A constructed key that
    happens to collide deletes somebody else's table.
  · Row movement reaches none of it.

These are pure functions over the dict `pulse.product.detect()` returns, which
is why they can be tested without a database, a Neo4j, or a model.
"""
from __future__ import annotations

from app.graph.graph_delta import (
    PRUNE, RECORDS, REMOVAL_KINDS, SCHEMA, STRUCTURAL_KINDS, changed_documents,
    match_source_keys, removed_objects, structural_moved,
)


def _detected(structural=(), row_level=(), documents=()):
    return {
        "structural": list(structural),
        "row_level": list(row_level),
        "documents": list(documents),
    }


# --------------------------------------------------------------------------- #
#  Removals — the only path that deletes
# --------------------------------------------------------------------------- #

def test_a_removal_is_recognised_by_kind():
    d = _detected(structural=[
        {"kind": "object_removed", "entity": "public.payslips"},
    ])
    assert removed_objects(d) == ["public.payslips"]


def test_a_removal_is_recognised_by_op_as_well_as_kind():
    """Capture tiers differ on which field carries the verb, and a removal that
    arrived with only `op` set must not be read as a schema change — that would
    re-project the ontology and leave the dead table standing."""
    d = _detected(structural=[
        {"kind": "schema_change", "op": "object_removed", "entity": "public.old"},
    ])
    assert removed_objects(d) == ["public.old"]


def test_a_schema_change_is_not_a_removal():
    d = _detected(structural=[
        {"kind": "schema_change", "entity": "public.payslips"},
    ])
    assert removed_objects(d) == []


def test_row_movement_is_never_a_removal():
    d = _detected(row_level=[
        {"kind": "row_change", "entity": "public.payslips"},
    ])
    assert removed_objects(d) == []
    assert not structural_moved(d)


def test_a_removal_with_no_name_is_dropped_rather_than_guessed_at():
    d = _detected(structural=[
        {"kind": "object_removed", "entity": ""},
        {"kind": "object_removed"},
    ])
    assert removed_objects(d) == []


def test_removals_are_deduplicated():
    """Capture is at-least-once. Two deliveries of one removal are one removal."""
    d = _detected(structural=[
        {"kind": "object_removed", "entity": "public.gone"},
        {"kind": "object_removed", "entity": "public.gone"},
    ])
    assert removed_objects(d) == ["public.gone"]


# --------------------------------------------------------------------------- #
#  Structure
# --------------------------------------------------------------------------- #

def test_structure_moving_is_seen():
    for kind in sorted(STRUCTURAL_KINDS):
        assert structural_moved(_detected(structural=[
            {"kind": kind, "entity": "public.t"},
        ])), kind


def test_a_removal_alone_is_not_a_reason_to_re_project():
    """Re-projecting is how the graph learns new shape. A table that is GONE
    has no shape to learn, and the prune is what answers it."""
    d = _detected(structural=[
        {"kind": "object_removed", "entity": "public.gone"},
    ])
    assert not structural_moved(d)


def test_an_unrecognised_kind_counts_as_structure():
    """`detect()` files what it does not recognise as structural, on the
    argument that a connector emitting a new kind has more likely found new
    shape than new rows. Treating the unknown as cheap is how a real change gets
    answered with nothing at all."""
    d = _detected(structural=[
        {"kind": "something_new", "entity": "public.t", "unrecognised": True},
    ])
    assert structural_moved(d)


def test_the_kind_sets_do_not_overlap():
    assert not (STRUCTURAL_KINDS & REMOVAL_KINDS)


def test_the_kinds_stay_in_step_with_the_pulse_planner():
    """`graph_delta` keeps its own copy so it is callable without Pulse. A copy
    that drifts is the reason to have this test rather than the reason not to
    have the copy."""
    from app.pulse.product import _ROW_LEVEL, _STRUCTURAL

    assert REMOVAL_KINDS <= _STRUCTURAL, (
        "detect() files removals under structural; if that stopped being true "
        "the prune path would never see one"
    )
    assert not (STRUCTURAL_KINDS & _ROW_LEVEL), (
        "a row-level kind must never be read as structure — it would re-project "
        "the ontology on every row that moved"
    )
    assert STRUCTURAL_KINDS - _STRUCTURAL <= {"source_added"}, (
        "source_added is synthesised by detect() rather than captured, so it is "
        "the one structural kind legitimately absent from _STRUCTURAL"
    )


# --------------------------------------------------------------------------- #
#  Documents
# --------------------------------------------------------------------------- #

def test_documents_are_read_as_concept_paths():
    """The path is what `graph_build._passages` reports as a passage's
    `document`, so it can be handed straight through as a filter."""
    d = _detected(documents=[
        {"title": "Leave policy", "path": "context/documents/leave.md"},
        {"title": "Pay policy", "path": "context/documents/pay.md"},
    ])
    assert changed_documents(d) == [
        "context/documents/leave.md", "context/documents/pay.md",
    ]


def test_a_document_with_no_path_is_skipped():
    d = _detected(documents=[{"title": "untitled"}, {"path": "  "}])
    assert changed_documents(d) == []


def test_documents_are_deduplicated():
    d = _detected(documents=[
        {"path": "context/documents/a.md"},
        {"path": "context/documents/a.md"},
    ])
    assert changed_documents(d) == ["context/documents/a.md"]


# --------------------------------------------------------------------------- #
#  Matching a reported name onto what the graph really holds
# --------------------------------------------------------------------------- #

KNOWN = ["public.payslips", "public.employees", "hr.contracts"]


def test_a_fully_qualified_name_matches():
    assert match_source_keys(KNOWN, ["public.payslips"]) == ["public.payslips"]


def test_a_bare_table_name_matches_its_qualified_key():
    """A connector may report `payslips` where the graph keys
    `public.payslips`. `graph_context` registers both forms as catalogue
    aliases for exactly this reason."""
    assert match_source_keys(KNOWN, ["payslips"]) == ["public.payslips"]


def test_matching_is_case_insensitive():
    assert match_source_keys(KNOWN, ["PUBLIC.Payslips"]) == ["public.payslips"]


def test_a_name_the_graph_does_not_hold_matches_nothing():
    """THE ONE THAT PREVENTS THE UNRECOVERABLE BUG. A name that matches nothing
    is dropped, never turned into a constructed key — a constructed key that
    happened to collide would delete a table somebody else owns."""
    assert match_source_keys(KNOWN, ["public.nonexistent"]) == []
    assert match_source_keys(KNOWN, ["payslips_backup"]) == []


def test_a_bare_name_does_not_match_a_different_schemas_table():
    """`contracts` matches `hr.contracts` and nothing else. If a second schema
    also had `contracts`, both would match — which is why the caller reports
    what it matched rather than deleting silently."""
    assert match_source_keys(KNOWN, ["contracts"]) == ["hr.contracts"]


def test_empty_inputs_are_answered_without_a_round_trip():
    assert match_source_keys([], ["public.payslips"]) == []
    assert match_source_keys(KNOWN, []) == []


def test_the_stage_names_are_stable():
    """`refresh._GRAPH_STAGES` maps Pulse's keys onto these three strings. A
    rename on either side that is not made on both produces a KeyError in the
    middle of a run."""
    assert (SCHEMA, RECORDS, PRUNE) == ("schema", "records", "prune")
