"""
Type reconciliation, and the registry constraint the validator now enforces.

The defect these cover: twenty packs installed reporting clean, carrying 98
edges the write path refuses. The install gate checked structure — dangling
endpoints, cycles, connectivity — and never asked whether an edge's endpoints
were node types the registry permits. The failure surfaced at accept, after
concepts had been written and before any relationship was.
"""

from __future__ import annotations

import pytest

from app.graph import pack_types, pack_validation

# The live registry's shape, reduced to what these tests exercise. Real runs
# read it from `helix_edge_type_registry`; pinning it here keeps the structural
# assertions independent of a database.
CONSTRAINTS: dict[str, tuple[list[str], list[str]]] = {
    "part_of": ([], []),
    "derived_from": ([], []),
    "owned_by": ([], []),
    "measures": (["Metric"], ["Entity"]),
    "governs": (["Business Rule"], ["Metric", "Entity", "Process"]),
    "serves": (["Skill"], []),
    "grounded_in": ([], ["Source Table", "Document"]),
}


def _c(path: str, node_type: str = "Entity") -> dict:
    return {"path": path, "title": path.title(), "description": "x",
            "node_type": node_type}


def _e(src: str, edge_type: str, tgt: str) -> dict:
    return {"edge_type": edge_type, "from_path": src, "to_path": tgt}


# --------------------------------------------------------------------------
#  Promotion — the edge is evidence about its source
# --------------------------------------------------------------------------
def test_a_generic_concept_is_promoted_to_the_type_its_edge_demands():
    """`X measures Y` says X is a Metric, in the only way an OWL file can."""
    concepts = [_c("los"), _c("encounter")]
    edges = [_e("los", "measures", "encounter")]

    out_c, out_e, stats = pack_types.reconcile_types(concepts, edges, CONSTRAINTS)

    by_path = {c["path"]: c for c in out_c}
    assert by_path["los"]["node_type"] == "Metric"
    assert by_path["encounter"]["node_type"] == "Entity", "the target is not promoted"
    assert len(out_e) == 1, "the edge is now legal and survives"
    assert stats["promoted"] == 1


def test_a_hand_typed_concept_is_never_overwritten():
    """A node type an author set is a decision, and inference must not win.

    Without this, a pack author who deliberately typed something `Entity` would
    silently get a `Business Rule`, and the pack they reviewed is not the pack
    that installed.
    """
    concepts = [_c("cap", "Glossary Term"), _c("claim")]
    edges = [_e("cap", "governs", "claim")]

    out_c, out_e, stats = pack_types.reconcile_types(concepts, edges, CONSTRAINTS)

    assert {c["path"]: c["node_type"] for c in out_c}["cap"] == "Glossary Term"
    assert stats["promoted"] == 0
    assert out_e == [], "the edge stays illegal and is dropped, not silently re-typed"


def test_ambiguity_demotes_rather_than_guesses():
    """A concept sourcing both `governs` and `measures` cannot be both types.

    The type backing more edges wins; the losing edges are dropped and counted.
    Keeping one and quietly re-typing the other would make the graph assert
    something the source never said.
    """
    concepts = [_c("thing"), _c("a"), _c("b"), _c("m")]
    edges = [
        _e("thing", "governs", "a"),
        _e("thing", "governs", "b"),   # Business Rule: 2 edges
        _e("thing", "measures", "m"),  # Metric: 1 edge
    ]

    out_c, out_e, stats = pack_types.reconcile_types(concepts, edges, CONSTRAINTS)

    assert {c["path"]: c["node_type"] for c in out_c}["thing"] == "Business Rule"
    assert len(out_e) == 2
    assert all(e["edge_type"] == "governs" for e in out_e)
    assert stats["dropped_ambiguous"] == 1


def test_promotion_is_deterministic_when_edge_counts_tie():
    """A reinstalled pack must be byte-identical, so a tie cannot depend on
    dict ordering."""
    concepts = [_c("thing"), _c("a"), _c("m")]
    edges = [_e("thing", "governs", "a"), _e("thing", "measures", "m")]

    runs = {
        pack_types.reconcile_types(
            [dict(c) for c in concepts], [dict(e) for e in edges], CONSTRAINTS,
        )[0][0]["node_type"]
        for _ in range(5)
    }
    assert len(runs) == 1, f"tie broken inconsistently across runs: {runs}"


def test_a_target_constraint_drops_the_edge_rather_than_promoting_the_target():
    """`grounded_in` must point at a Source Table or Document.

    Promoting the TARGET would claim the concept is grounded in something we
    never read — a stronger assertion than the source made.
    """
    concepts = [_c("metric"), _c("mystery")]
    edges = [_e("metric", "grounded_in", "mystery")]

    out_c, out_e, stats = pack_types.reconcile_types(concepts, edges, CONSTRAINTS)

    assert {c["path"]: c["node_type"] for c in out_c}["mystery"] == "Entity"
    assert out_e == []
    assert stats["dropped_illegal"] == 1


def test_an_unregistered_edge_type_is_dropped_and_named():
    concepts = [_c("a"), _c("b")]
    _, out_e, stats = pack_types.reconcile_types(
        concepts, [_e("a", "invented_verb", "b")], CONSTRAINTS)

    assert out_e == []
    assert any("invented_verb" in k for k in stats["drops"])


def test_an_any_to_any_edge_promotes_nothing():
    """`part_of` constrains neither end, so it is no evidence about either."""
    concepts = [_c("a"), _c("b")]
    out_c, out_e, stats = pack_types.reconcile_types(
        concepts, [_e("a", "part_of", "b")], CONSTRAINTS)

    assert all(c["node_type"] == "Entity" for c in out_c)
    assert len(out_e) == 1
    assert stats["promoted"] == 0


def test_reconcile_does_not_mutate_its_inputs():
    """A caller reports before-and-after, which requires the before to survive."""
    concepts = [_c("los"), _c("encounter")]
    edges = [_e("los", "measures", "encounter")]

    pack_types.reconcile_types(concepts, edges, CONSTRAINTS)

    assert concepts[0]["node_type"] == "Entity"
    assert len(edges) == 1


def test_describe_reports_the_loss():
    """A pack shipping fewer relationships than its source must say so.

    Silence here reads as a faithful import.
    """
    _, _, stats = pack_types.reconcile_types(
        [_c("thing"), _c("a"), _c("m")],
        [_e("thing", "governs", "a"), _e("thing", "measures", "m")],
        CONSTRAINTS,
    )
    note = pack_types.describe(stats)
    assert "dropped" in note
    assert "Business Rule" in note


# --------------------------------------------------------------------------
#  The validator gate
# --------------------------------------------------------------------------
def test_validate_flags_a_constraint_violation_as_blocking():
    report = pack_validation.validate(
        [_c("los", "Glossary Term"), _c("encounter")],
        [_e("los", "measures", "encounter")],
        CONSTRAINTS,
    )
    assert not report.ok
    codes = {f.code for f in report.blocking}
    assert "edge_type_violation" in codes
    assert any("Metric" in s for f in report.blocking for s in f.subjects), (
        "the finding must name the type the registry requires, or an author "
        "cannot act on it"
    )


def test_validate_without_constraints_skips_the_check_rather_than_passing_it():
    """Structural tests run without a database. Absent constraints must not read
    as 'no violations found' — that is a silent pass on an unasked question."""
    report = pack_validation.validate(
        [_c("los", "Glossary Term"), _c("encounter")],
        [_e("los", "measures", "encounter")],
        None,
    )
    assert "edge_type_violation" not in {f.code for f in report.findings}


def test_a_reconciled_pack_passes_the_validator_it_previously_failed():
    """The end-to-end property: reconcile, then validate, is clean."""
    concepts = [_c("los"), _c("encounter"), _c("cap"), _c("claim")]
    edges = [_e("los", "measures", "encounter"), _e("cap", "governs", "claim")]

    assert not pack_validation.validate(concepts, edges, CONSTRAINTS).ok

    out_c, out_e, _ = pack_types.reconcile_types(concepts, edges, CONSTRAINTS)
    assert pack_validation.validate(out_c, out_e, CONSTRAINTS).ok


@pytest.mark.parametrize("edge_type,expected", [
    ("measures", "Metric"),
    ("governs", "Business Rule"),
    ("serves", "Skill"),
])
def test_each_single_source_constraint_promotes_to_that_type(edge_type, expected):
    out_c, out_e, _ = pack_types.reconcile_types(
        [_c("src"), _c("tgt")], [_e("src", edge_type, "tgt")], CONSTRAINTS)

    assert {c["path"]: c["node_type"] for c in out_c}["src"] == expected
    assert len(out_e) == 1
