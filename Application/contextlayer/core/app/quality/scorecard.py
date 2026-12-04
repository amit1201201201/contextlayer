"""The six governance metrics — computed once, read by the screen and the job.

The scorecard was computed inside its route, and the snapshot table
(`helix_quality_snapshots`) had no writer at all — so Atlas said, in its own
response body, that *"this deployment has no snapshot table"* while the table
sat there empty. Two things follow, and the second is the reason this module
exists rather than the job simply calling the route:

* **A trend needs history.** Recomputing it from today's rows draws a line that
  changes retroactively every time somebody edits a concept — a chart of the
  present, drawn backwards.
* **One computation, or the trend disagrees with the number above it.** A
  second implementation of "coverage" is exactly the kind of divergence nobody
  re-derives to check, because the whole point of a trend is that you trust it
  at a glance. This codebase has already shipped two OKF renderers that
  disagreed on every file; once is enough.

Scored against ONE layer (`product_id IS NOT DISTINCT FROM :pid`), so
*"coverage is 62%"* is a fact about the meaning this scope owns rather than a
blend of two.
"""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING, Any

from sqlalchemy import text as sqltext

if TYPE_CHECKING:  # pragma: no cover
    from ..db.session import TenantSession


def scorecard_for(
    scoped: "TenantSession", *, lake_id: uuid.UUID, product_id: uuid.UUID | None = None
) -> dict[str, Any]:
    """The six governance metrics for one layer, with their drill-throughs."""
    concepts = scoped.session.execute(
        sqltext(
            """
            SELECT c.id, c.path, c.title, c.description, c.body_md,
                   c.sensitivity, c.owner_user_id, c.steward_user_id, c.not_definitions,
                   c.frontmatter, nt.key AS node_type,
                   (SELECT count(*) FROM helix_edges e
                     WHERE (e.from_concept_id = c.id OR e.to_concept_id = c.id)
                       AND e.recorded_to IS NULL) AS degree,
                   (SELECT count(*) FROM helix_edges e
                     JOIN helix_edge_type_registry et ON et.id = e.edge_type_id
                     WHERE e.from_concept_id = c.id AND e.recorded_to IS NULL
                       AND et.family = 'grounding') AS grounding
            FROM helix_concepts c
            JOIN helix_node_type_registry nt ON nt.id = c.node_type_id
            WHERE c.lake_id = :l AND c.recorded_to IS NULL AND c.lifecycle <> 'retired'
              -- Scored against ONE layer, so "coverage is 62%" is a fact about
              -- the meaning this scope owns rather than a blend of two.
              AND c.product_id IS NOT DISTINCT FROM :pid
            """
        ),
        {"l": lake_id, "pid": product_id},
    ).all()

    total = len(concepts)

    def _metric(
        key: str, label: str, question: str, failing: list[Any], why: str, target: int
    ) -> dict[str, Any]:
        passing = total - len(failing)
        pct = round(100.0 * passing / total, 1) if total else None
        return {
            "key": key,
            "label": label,
            "question": question,
            "pct": pct,
            "passing": passing,
            "failing_count": len(failing),
            "total": total,
            "target": target,
            "state": (
                "unknown" if pct is None else "ok" if pct >= target else "watch" if pct >= target - 15 else "breach"
            ),
            "why": why,
            # THE point of this screen. Capped, and the cap is stated.
            "failing": [
                {"id": str(c.id), "path": c.path, "title": c.title, "node_type": c.node_type}
                for c in failing[:50]
            ],
            "failing_truncated": max(0, len(failing) - 50),
        }

    metrics = [
        _metric(
            "described", "Has a definition", "Can a person read what this means?",
            [c for c in concepts if not (c.description or "").strip()],
            "A concept with no definition is a name. It retrieves, it cites, and it explains nothing.",
            90,
        ),
        _metric(
            "owned", "Has an owner", "Who do I ask when this is wrong?",
            [c for c in concepts if not c.owner_user_id and not c.steward_user_id],
            "An ownerless concept is an accountability gap — nobody is answerable for what it says.",
            85,
        ),
        _metric(
            "grounded", "Grounded in a source", "Where does this come from?",
            [c for c in concepts if c.node_type in ("Entity", "Metric", "Source Table") and not c.grounding],
            "An Entity or Metric with no grounding edge cannot be traced to data, and cannot be computed.",
            80,
        ),
        _metric(
            "connected", "Connected to the graph", "Does the walk reach this?",
            [c for c in concepts if c.degree == 0],
            "An isolated concept is retrievable only by exact lexical match. The graph cannot carry it.",
            85,
        ),
        _metric(
            "anti_defined", "States what it is NOT", "Will a model confuse this with its neighbour?",
            [
                c for c in concepts
                if c.node_type in ("Glossary Term", "Metric", "Business Rule") and not c.not_definitions
            ],
            "The anti-definition is the correction a model most needs and the one similarity search reliably discards.",
            40,
        ),
        _metric(
            "classified", "Sensitivity assigned", "Is this safe to serve to everyone?",
            [c for c in concepts if not c.sensitivity or c.sensitivity == "internal"],
            "Defaulting to internal fails safe, but an unreviewed default is not a classification decision.",
            50,
        ),
    ]

    return {
        "metrics": metrics,
        "total_concepts": total,
        "computed": "live",
        # The RECORDED series, not a recomputation. Read here rather than in the
        # route so the numbers above and the line beside them come from one
        # place; the snapshot job writes it from this same function.
        "trend": _trend(
            scoped, lake_id=lake_id, product_id=product_id,
            # Only the metrics this card still computes are plotted. A key
            # this scorecard no longer defines keeps its recorded history in
            # the table and stops being drawn.
            keys={m["key"] for m in metrics},
        ),
        "trend_note": (
            "Each point is what this scorecard actually said on that day. "
            "History is never recomputed — a trend derived from today's rows "
            "would improve last month every time somebody writes a definition."
        ),
        "gate_note": (
            "These are the numbers the promotion gate reads. Atlas supplies them; the gate decides "
            "pass or fail — one owner for gate policy."
        ),
    }


def _trend(
    scoped: "TenantSession", *, lake_id: uuid.UUID, product_id: uuid.UUID | None,
    keys: set[str],
) -> list[dict[str, Any]]:
    """The recorded series, or an empty list before the job has ever run.

    Imported lazily so `snapshot` can import this module without a cycle — the
    job reads the scorecard, and the scorecard reads the job's output.

    **Only the metrics this card still computes are drawn.** History is never
    deleted, so points recorded under a metric that has since been retired
    stay in `helix_quality_snapshots` as the record of what was true on the
    day — but plotting one draws a line that can never move again, labelled
    with a key nothing else on the screen explains. The live metric set
    decides what is drawn; the table decides what is kept.
    """
    from .snapshot import trend  # noqa: PLC0415

    return [
        p for p in trend(scoped, lake_id=lake_id, product_id=product_id)
        if p["metric"] in keys
    ]
