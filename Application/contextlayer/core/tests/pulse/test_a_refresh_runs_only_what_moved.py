"""A refresh must run the smallest set of stages that can be correct.

A full product build profiles every source, re-plans, re-compiles, re-synthesises
meaning and re-embeds everything. On a real estate that is minutes of model time
per run, and a two-day schedule that pays it every time is a schedule somebody
turns off — after which the product quietly stops being true, which is the exact
failure Pulse exists to prevent.

So the planner maps what ACTUALLY moved onto the stages that can be affected by
it. These tests pin that mapping, and — just as importantly — pin the SKIPPED
list, because a run that did nothing because nothing changed and a run that did
nothing because its policy forbade everything are indistinguishable without it.

The expensive direction is the one worth guarding. A row-level change that
triggers a full rebuild costs money and nobody notices; a structural change that
does NOT trigger one leaves the product answering from a shape that no longer
exists, and nobody notices that either.
"""
from __future__ import annotations

from app.pulse.product import (
    LAYERS, STAGE_CONTEXT, STAGE_MEANING, STAGE_PUBLISH, STAGE_TECHNICAL_FULL,
    STAGE_TECHNICAL_INDEX, plan,
)

ALL_LAYERS = {layer: True for layer in LAYERS}


def _detected(*, structural=0, row_level=0, documents=0, unpublished=0):
    """A detection result with the shapes `detect()` actually produces."""
    return {
        "structural": [
            {"kind": "schema_change", "entity": f"public.t{i}",
             "connection": "OKF HR Core"}
            for i in range(structural)
        ],
        "row_level": [
            {"kind": "row_change", "entity": f"public.t{i}",
             "connection": "OKF HR Core"}
            for i in range(row_level)
        ],
        "documents": [{"title": f"doc{i}.txt"} for i in range(documents)],
        "counts": {
            "structural": structural, "row_level": row_level,
            "documents": documents, "unpublished_context": unpublished,
        },
    }


def _stages(items):
    return {s["stage"] for s in items}


def _why(items, stage):
    return next(s["why"] for s in items if s["stage"] == stage)


# --------------------------------------------------------------------------- #
#  Nothing moved — the common case, and it must cost nothing
# --------------------------------------------------------------------------- #

def test_a_quiet_estate_runs_no_stages_at_all():
    chosen, skipped = plan(_detected(), ALL_LAYERS)
    assert chosen == [], "a refresh with nothing to do must do nothing"
    # Every layer is accounted for, so the run can say WHY it was quiet.
    assert _stages(skipped) == {
        STAGE_TECHNICAL_FULL, STAGE_MEANING, STAGE_CONTEXT,
    }


def test_nothing_changed_never_recompiles_the_bundle():
    """A recompile over an unchanged model produces an identical bundle at a new
    generation number — a version history that grows while nothing happens."""
    chosen, _ = plan(_detected(), ALL_LAYERS)
    assert STAGE_PUBLISH not in _stages(chosen)


# --------------------------------------------------------------------------- #
#  Rows moved — the cheap path
# --------------------------------------------------------------------------- #

def test_row_changes_reindex_and_do_not_rebuild():
    """A thousand rows changing does not change what a payslip MEANS."""
    chosen, skipped = plan(_detected(row_level=1000), ALL_LAYERS)

    assert STAGE_TECHNICAL_INDEX in _stages(chosen)
    assert STAGE_TECHNICAL_FULL not in _stages(chosen), (
        "row movement triggered a full rebuild — the expensive mistake"
    )
    assert STAGE_MEANING not in _stages(chosen), (
        "row movement triggered a re-synthesis, which is the single most "
        "expensive thing this pipeline can do for no result"
    )
    assert "no structural change" in _why(skipped, STAGE_MEANING)


def test_row_changes_alone_do_not_touch_context():
    chosen, skipped = plan(_detected(row_level=50), ALL_LAYERS)
    assert STAGE_CONTEXT not in _stages(chosen)
    assert "no new documents" in _why(skipped, STAGE_CONTEXT)


# --------------------------------------------------------------------------- #
#  Structure moved — the expensive path, and it must be taken
# --------------------------------------------------------------------------- #

def test_a_schema_change_rebuilds_and_carries_meaning_with_it():
    """A new column is new structure, and meaning reads structure."""
    chosen, _ = plan(_detected(structural=1), ALL_LAYERS)
    stages = _stages(chosen)

    assert STAGE_TECHNICAL_FULL in stages, (
        "a schema change did not rebuild — the product now answers from a "
        "shape that no longer exists"
    )
    assert STAGE_MEANING in stages
    assert STAGE_TECHNICAL_INDEX not in stages, (
        "a re-embed was planned alongside a full rebuild, which ends in INDEX"
    )
    assert STAGE_PUBLISH in stages


def test_a_schema_change_resyncs_context_because_its_bindings_moved():
    """Context binds to concepts, and a rebuild moves them."""
    chosen, _ = plan(_detected(structural=2), ALL_LAYERS)
    assert STAGE_CONTEXT in _stages(chosen)
    assert "rebuilt" in _why(chosen, STAGE_CONTEXT)


def test_an_unrecognised_change_kind_is_treated_as_structural():
    """A connector emitting a kind this module has not heard of is more likely
    to have found new structure than new rows, and treating the unknown as cheap
    is how a real change gets answered with a re-embed."""
    detected = _detected()
    detected["structural"] = [{"kind": "something_new", "entity": "x",
                               "connection": "c", "unrecognised": True}]
    detected["counts"]["structural"] = 1
    chosen, _ = plan(detected, ALL_LAYERS)
    assert STAGE_TECHNICAL_FULL in _stages(chosen)


# --------------------------------------------------------------------------- #
#  Documents — the context-only path
# --------------------------------------------------------------------------- #

def test_new_documents_refresh_context_and_nothing_else():
    """No amount of prose changes a table's shape."""
    chosen, skipped = plan(_detected(documents=3), ALL_LAYERS)
    stages = _stages(chosen)

    assert STAGE_CONTEXT in stages
    assert STAGE_PUBLISH in stages
    assert STAGE_TECHNICAL_FULL not in stages
    assert STAGE_TECHNICAL_INDEX not in stages
    assert STAGE_MEANING not in stages
    assert "no source change" in _why(skipped, STAGE_TECHNICAL_FULL)


def test_approved_but_unpublished_context_is_a_change():
    """Somebody approved a policy and the model has not been told.

    Without this, approving in the registry and then waiting for the schedule
    would wait forever — no SOURCE moved, so nothing would ever be detected.
    """
    chosen, _ = plan(_detected(unpublished=14), ALL_LAYERS)
    assert STAGE_CONTEXT in _stages(chosen)
    assert "not yet published" in _why(chosen, STAGE_CONTEXT)


# --------------------------------------------------------------------------- #
#  Scopes — a policy may forbid a layer, and must say so
# --------------------------------------------------------------------------- #

def test_a_layer_the_policy_forbids_is_skipped_by_name():
    """A product whose meaning is hand-curated wants its technical layer to
    follow its sources and its ontology left alone. That is a supported
    position, not a misconfiguration — but it must be visible."""
    chosen, skipped = plan(
        _detected(structural=1),
        {"technical": True, "meaning": False, "context": True},
    )
    assert STAGE_MEANING not in _stages(chosen)
    assert "does not refresh the meaning layer" in _why(skipped, STAGE_MEANING)
    assert STAGE_TECHNICAL_FULL in _stages(chosen), "the allowed layer still runs"


def test_a_policy_that_forbids_everything_is_distinguishable_from_a_quiet_estate():
    """THE REASON `skipped` EXISTS.

    Both runs do nothing. One is fine and one is a misconfiguration, and the
    only thing that tells them apart is what each says about why.
    """
    quiet, quiet_skipped = plan(_detected(), ALL_LAYERS)
    forbidden, forbidden_skipped = plan(
        _detected(structural=5, row_level=100, documents=2),
        {"technical": False, "meaning": False, "context": False},
    )

    assert quiet == [] and forbidden == []
    quiet_reasons = " ".join(s["why"] for s in quiet_skipped)
    forbidden_reasons = " ".join(s["why"] for s in forbidden_skipped)

    assert "no source change" in quiet_reasons
    assert "does not refresh" in forbidden_reasons
    assert quiet_reasons != forbidden_reasons, (
        "a quiet estate and a policy that forbids everything produced the same "
        "explanation, which is how a misconfiguration survives a month"
    )


def test_every_planned_stage_says_why_it_is_running():
    """A plan the reviewer cannot argue with is a plan they rubber-stamp."""
    chosen, skipped = plan(
        _detected(structural=1, row_level=10, documents=2, unpublished=3),
        ALL_LAYERS,
    )
    for step in chosen + skipped:
        assert step.get("why"), f"{step['stage']} carries no reason"
        assert step.get("layer"), f"{step['stage']} names no layer"


# --------------------------------------------------------------------------- #
#  A source bound but never compiled
# --------------------------------------------------------------------------- #

def test_a_newly_bound_source_is_a_structural_change():
    """Adding a source to a product is the largest structural change there is.

    It raised nothing. Change events only exist for a source something has
    already compiled — `discover` skips emitting where no sub-ontology reads it,
    correctly, since there is nothing downstream to re-derive. So a newly bound
    source sat in the product invisible to every refresh: connect a blob
    container, bind it, wait for the schedule, and nothing happens, forever.
    """
    detected = _detected()
    detected["new_sources"] = [
        {"connection": "HR Knowledge Blob", "connector_kind": "azure_blob",
         "connection_id": "c0ffee00-0000-4000-8000-000000000001"},
    ]
    detected["structural"] = [{"kind": "source_added",
                               "entity": "HR Knowledge Blob",
                               "connection": "HR Knowledge Blob"}]
    detected["counts"]["structural"] = 1
    detected["counts"]["new_sources"] = 1

    chosen, _skipped = plan(detected, ALL_LAYERS)
    assert STAGE_TECHNICAL_FULL in _stages(chosen)
    why = _why(chosen, STAGE_TECHNICAL_FULL)
    assert "never been compiled" in why, (
        "the plan blamed a generic structural change instead of naming the "
        "source that had never been read"
    )
    assert "HR Knowledge Blob" in why, "the reviewer is not told WHICH source"


def test_a_new_source_still_carries_meaning_and_context_with_it():
    """A whole source arriving is structure, so everything downstream follows."""
    detected = _detected()
    detected["new_sources"] = [{"connection": "HR Knowledge Blob",
                                "connector_kind": "azure_blob",
                                "connection_id": "x"}]
    detected["structural"] = [{"kind": "source_added", "entity": "HR Knowledge Blob"}]
    detected["counts"]["structural"] = 1
    detected["counts"]["new_sources"] = 1

    chosen, _ = plan(detected, ALL_LAYERS)
    stages = _stages(chosen)
    assert STAGE_MEANING in stages
    assert STAGE_CONTEXT in stages
    assert STAGE_PUBLISH in stages
