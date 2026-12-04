"""A graph product must be refreshed as a graph, not as a bundle.

Pulse was written against OKF, and its five stages all operate on
`helix_concepts` and the compiled bundle. Attaching a Neo4j product to a Pulse
policy did not fail — it ran those five stages, wrote a bundle nothing reads,
reported success, and left the graph exactly as stale as it found it. A green
run over an unrefreshed graph is the worst available outcome, because it is the
one nobody investigates.

These tests pin the branch. They also pin the SKIPPED list for the graph
vocabulary, for the same reason the OKF planner pins its own: a run that did
nothing because nothing moved and a run that did nothing because its policy
forbade the layer are indistinguishable without it.

The expensive direction is guarded twice over. Row movement must cost a graph
product NOTHING — the graph holds what the estate means and where its data
lives, never the data, so a billion-row table is one node and a thousand rows
changing cannot make it wrong.
"""
from __future__ import annotations

from app.pulse.product import (
    GRAPH_METHODS, LAYERS, STAGE_CONTEXT, STAGE_GRAPH_PRUNE, STAGE_GRAPH_RECORDS,
    STAGE_GRAPH_SCHEMA, STAGE_MEANING, STAGE_PUBLISH, STAGE_TECHNICAL_FULL,
    STAGE_TECHNICAL_INDEX, plan, plans_a_graph,
)

ALL_LAYERS = {layer: True for layer in LAYERS}
GRAPH = "neo4j_graphrag"

OKF_STAGES = {
    STAGE_TECHNICAL_FULL, STAGE_TECHNICAL_INDEX, STAGE_MEANING,
    STAGE_CONTEXT, STAGE_PUBLISH,
}


def _detected(*, structural=0, row_level=0, documents=0, removed=()):
    """A detection result in the shapes `detect()` actually produces.

    Removals are filed under `structural` because that is where `detect()` puts
    them — a test that invented a separate list would pass against a planner
    that could never work on real input.
    """
    items = [
        {"kind": "schema_change", "entity": f"public.t{i}",
         "connection": "Graph HR Core"}
        for i in range(structural)
    ]
    items += [
        {"kind": "object_removed", "entity": name, "op": "object_removed",
         "connection": "Graph HR Core"}
        for name in removed
    ]
    return {
        "structural": items,
        "row_level": [
            {"kind": "row_change", "entity": f"public.t{i}",
             "connection": "Graph HR Core"}
            for i in range(row_level)
        ],
        "documents": [
            {"title": f"doc{i}.txt", "path": f"context/documents/doc{i}.txt"}
            for i in range(documents)
        ],
        "counts": {
            "structural": structural + len(removed), "row_level": row_level,
            "documents": documents, "unpublished_context": 0,
        },
    }


def _stages(items):
    return {s["stage"] for s in items}


def _why(items, stage):
    return next(s["why"] for s in items if s["stage"] == stage)


# --------------------------------------------------------------------------- #
#  The branch itself
# --------------------------------------------------------------------------- #

def test_the_default_is_okf_so_every_caller_that_predates_this_is_unchanged():
    """`method` defaults to None, and None must mean exactly what it meant.

    Every call site written before the graph path passes two positional
    arguments. If that started planning graph stages the OKF products would
    stop being refreshed, which is a far worse failure than the one this
    feature fixes.
    """
    chosen, _ = plan(_detected(structural=1), ALL_LAYERS)
    assert _stages(chosen) <= OKF_STAGES
    assert not _stages(chosen) & {
        STAGE_GRAPH_SCHEMA, STAGE_GRAPH_RECORDS, STAGE_GRAPH_PRUNE,
    }


def test_an_okf_method_named_explicitly_plans_the_okf_stages():
    chosen, _ = plan(_detected(structural=1), ALL_LAYERS, method="okf_files")
    assert STAGE_TECHNICAL_FULL in _stages(chosen)
    assert STAGE_GRAPH_SCHEMA not in _stages(chosen)


def test_a_graph_method_plans_only_graph_stages():
    chosen, _ = plan(_detected(structural=1), ALL_LAYERS, method=GRAPH)
    assert _stages(chosen) & {STAGE_GRAPH_SCHEMA}
    assert not _stages(chosen) & OKF_STAGES, (
        "a graph product must never be handed a bundle stage — it would write "
        "a bundle nothing reads and report success"
    )


def test_a_method_nobody_recognises_is_not_treated_as_a_graph():
    """`pg_edges` and `fuseki_rdf` are also not OKF, and also not this pipeline.

    The test that matters is membership, not inequality: `!= okf_files` would
    hand a third method the graph plan, which is how an unrelated product
    starts having its Neo4j graph refreshed.
    """
    assert plans_a_graph(GRAPH)
    for other in ("okf_files", "pg_edges", "fuseki_rdf", "", None, "nonsense"):
        assert not plans_a_graph(other), other
    assert GRAPH_METHODS == {GRAPH}


# --------------------------------------------------------------------------- #
#  What each change class costs
# --------------------------------------------------------------------------- #

def test_rows_moving_costs_a_graph_product_nothing():
    """THE ONE THAT PAYS FOR THE FEATURE.

    Row movement is the most common change class in any estate. The graph does
    not hold row values, so nothing in it can have gone stale — and a planner
    that re-projected on every row change would spend the whole budget on the
    one class of change that cannot matter.
    """
    chosen, skipped = plan(_detected(row_level=5000), ALL_LAYERS, method=GRAPH)
    assert chosen == [], "row movement must plan no graph work at all"
    assert "row values" in _why(skipped, STAGE_GRAPH_SCHEMA)


def test_structure_moving_re_projects_the_schema():
    chosen, _ = plan(_detected(structural=2), ALL_LAYERS, method=GRAPH)
    assert STAGE_GRAPH_SCHEMA in _stages(chosen)
    assert "re-projected" in _why(chosen, STAGE_GRAPH_SCHEMA)


def test_a_new_document_re_reads_only_the_documents():
    chosen, skipped = plan(_detected(documents=3), ALL_LAYERS, method=GRAPH)
    assert STAGE_GRAPH_RECORDS in _stages(chosen)
    assert STAGE_GRAPH_SCHEMA in _stages(skipped), (
        "a document cannot change a table's shape"
    )


def test_a_removal_plans_a_prune_and_nothing_else():
    chosen, _ = plan(_detected(removed=["public.payslips"]), ALL_LAYERS, method=GRAPH)
    assert STAGE_GRAPH_PRUNE in _stages(chosen)
    assert STAGE_GRAPH_SCHEMA not in _stages(chosen), (
        "an object being removed is not a reason to re-project the ontology"
    )
    assert "public.payslips" in _why(chosen, STAGE_GRAPH_PRUNE), (
        "the object is named, because a count sends nobody anywhere"
    )


def test_nothing_moving_plans_nothing_and_says_why_for_every_stage():
    chosen, skipped = plan(_detected(), ALL_LAYERS, method=GRAPH)
    assert chosen == []
    assert _stages(skipped) == {
        STAGE_GRAPH_SCHEMA, STAGE_GRAPH_RECORDS, STAGE_GRAPH_PRUNE,
    }, "every stage that did not run must say so, or a quiet estate and a " \
       "misconfigured policy look identical"


# --------------------------------------------------------------------------- #
#  The policy still gates the layers
# --------------------------------------------------------------------------- #

def test_a_policy_that_excludes_the_technical_layer_skips_schema_and_prune():
    scopes = {"technical": False, "meaning": True, "context": True}
    chosen, skipped = plan(
        _detected(structural=1, removed=["public.gone"]), scopes, method=GRAPH,
    )
    assert STAGE_GRAPH_SCHEMA in _stages(skipped)
    assert STAGE_GRAPH_PRUNE in _stages(skipped)
    assert "does not refresh the technical layer" in _why(skipped, STAGE_GRAPH_SCHEMA)
    assert chosen == []


def test_a_policy_that_excludes_meaning_skips_the_only_model_driven_stage():
    scopes = {"technical": True, "meaning": False, "context": True}
    chosen, skipped = plan(_detected(documents=2), scopes, method=GRAPH)
    assert STAGE_GRAPH_RECORDS in _stages(skipped)
    assert "does not refresh the meaning layer" in _why(skipped, STAGE_GRAPH_RECORDS)
    assert chosen == []


# --------------------------------------------------------------------------- #
#  The contract the executor depends on
# --------------------------------------------------------------------------- #

def test_every_stage_the_planner_can_emit_is_orderable():
    """`refresh._ORDER.index()` sorts the plan, and raises on a stage it does
    not know — in the middle of a run, after the work was already decided.

    So every stage either planner can produce must be in that tuple. This is
    the cheapest possible guard against the most annoying possible failure.
    """
    from app.pulse.refresh import _ORDER

    seen = set()
    for method in (None, "okf_files", GRAPH):
        for detected in (
            _detected(structural=2),
            _detected(row_level=10),
            _detected(documents=2),
            _detected(removed=["public.gone"]),
            _detected(structural=1, documents=1, removed=["public.gone"]),
        ):
            chosen, skipped = plan(detected, ALL_LAYERS, method=method)
            seen |= _stages(chosen) | _stages(skipped)

    missing = sorted(seen - set(_ORDER))
    assert not missing, f"stages the executor cannot order: {missing}"


def test_the_executor_maps_every_graph_stage():
    """A planned stage with no executor entry raises `ValueError` at run time."""
    from app.pulse.refresh import _GRAPH_STAGES

    assert set(_GRAPH_STAGES) == {
        STAGE_GRAPH_SCHEMA, STAGE_GRAPH_RECORDS, STAGE_GRAPH_PRUNE,
    }


def test_the_graph_planner_never_plans_a_publish():
    """A graph product has nothing to swap.

    Dev writes into the live graph; UAT and prod read the version-scoped copy
    `snapshot_graph` took at freeze time. A publish stage here would either do
    nothing or move a released version, and only one of those is merely useless.
    """
    chosen, _ = plan(
        _detected(structural=3, documents=2, removed=["public.gone"]),
        ALL_LAYERS, method=GRAPH,
    )
    assert STAGE_PUBLISH not in _stages(chosen)
