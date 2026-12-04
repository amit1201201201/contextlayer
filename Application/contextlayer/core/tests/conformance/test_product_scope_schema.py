"""Product scope, asserted on the schema rather than trusted to review.

Wave 1 of the scoping correction is pure schema: four tables gain `product_id`
and five indexes learn about it. Every one of these assertions guards a specific
way the change can be silently undone by a later edit.

The two that matter most, because both fail *quietly*:

**NULLS NOT DISTINCT.** PostgreSQL treats NULLs as distinct in a unique index by
default. Adding `product_id` to a unique key without it does not merely fail to
help — it *removes* deduplication from the lake-shared layer, because two rows
with `product_id IS NULL` stop colliding. The index still exists, still says
UNIQUE, and no longer does the job. Requires PostgreSQL 15+.

**The tables that must NOT gain it.** `helix_change_events` is deliberately
product-blind: a change event is one physical fact about a source, and three
products reading that source do not each get a copy. `helix_reconciliation_
decisions` and `helix_certifications` derive their layer from a product-scoped
parent. A later sweep that "finishes the job" by adding `product_id` to those
would fragment a shared observation and duplicate a fact that already has one
home — so the absence is asserted, not just documented.

Schema-only: reads model metadata, no database required.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

CORE = Path(__file__).resolve().parents[2]
if str(CORE) not in sys.path:
    sys.path.insert(0, str(CORE))

from app import models  # noqa: E402,F401  (registers every table on the metadata)
from app.db.base import HelixBase  # noqa: E402

pytestmark = pytest.mark.conformance

MD = HelixBase.metadata


def _index(table: str, name: str):
    for i in MD.tables[table].indexes:
        if i.name == name:
            return i
    raise AssertionError(
        f"{name} is missing from {table}. Indexes present: "
        f"{sorted(x.name for x in MD.tables[table].indexes)}"
    )


def _cols(table: str, name: str) -> list[str]:
    return [c.name for c in _index(table, name).columns]


# --------------------------------------------------------------------------- #
#  The columns
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    "table",
    [
        "helix_autopilot_threads",
        "helix_mediation_checkpoints",
        "helix_derivation_jobs",
        "helix_review_queue_items",
    ],
)
def test_scoped_tables_carry_product_id(table: str):
    assert "product_id" in MD.tables[table].columns, (
        f"{table} lost product_id. Routes above it are product-scoped; without "
        f"the column the scope has nowhere to land."
    )


@pytest.mark.parametrize(
    "table,why",
    [
        (
            "helix_change_events",
            "one physical fact about a source. Three products reading that "
            "source do not each get a copy; scope belongs on the derivation "
            "job and the review item, not on the observation.",
        ),
        (
            "helix_reconciliation_decisions",
            "its layer is fully determined by a product-scoped parent through "
            "the composite FK to helix_graph_proposals.",
        ),
        (
            "helix_certifications",
            "a certificate names ONE concept, and concepts are product-scoped, "
            "so the layer is already unambiguous.",
        ),
    ],
)
def test_deliberately_product_blind_tables_stay_that_way(table: str, why: str):
    """These are decisions, not omissions.

    Asserted so a later sweep cannot "finish the job" and make things worse.
    """
    assert "product_id" not in MD.tables[table].columns, (
        f"{table} gained product_id, but it must not have one: {why}"
    )


# --------------------------------------------------------------------------- #
#  The indexes
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    "table,index",
    [
        ("helix_autopilot_threads", "helix_autopilot_threads_live_uk"),
        ("helix_review_queue_items", "helix_review_queue_items_dedupe"),
        ("helix_graph_proposals", "helix_graph_proposals_dedupe"),
        ("helix_graph_proposals", "ix_helix_graph_proposals_open"),
        ("helix_derivation_jobs", "ix_helix_derivation_jobs_state"),
        ("helix_mediation_checkpoints", "ix_helix_mediation_open"),
    ],
)
def test_scoped_indexes_key_on_product(table: str, index: str):
    assert "product_id" in _cols(table, index), (
        f"{index} does not include product_id, so the predicate it backs "
        f"scans wider than the query it serves."
    )


@pytest.mark.parametrize(
    "table,index",
    [
        ("helix_autopilot_threads", "helix_autopilot_threads_live_uk"),
        ("helix_review_queue_items", "helix_review_queue_items_dedupe"),
        ("helix_graph_proposals", "helix_graph_proposals_dedupe"),
    ],
)
def test_unique_scoped_indexes_treat_nulls_as_equal(table: str, index: str):
    """The subtle half, and the one that fails silently.

    Without NULLS NOT DISTINCT, adding product_id to a unique key REMOVES
    deduplication from the lake-shared layer instead of extending it: two rows
    with product_id NULL stop colliding. The index still reports UNIQUE.
    """
    ix = _index(table, index)
    assert ix.unique, f"{index} must be unique"
    assert ix.dialect_kwargs.get("postgresql_nulls_not_distinct") is True, (
        f"{index} includes product_id but not NULLS NOT DISTINCT, which "
        f"silently removes dedupe from the lake-shared layer."
    )


def test_the_live_thread_key_is_per_layer_not_per_lake():
    """The defect this wave exists to fix, stated as the invariant.

    One thread per LAKE meant two Context Products built from one lake shared a
    conversation, a brief history and a plan sequence.
    """
    cols = _cols("helix_autopilot_threads", "helix_autopilot_threads_live_uk")
    assert cols == ["org_id", "lake_id", "product_id"], cols
