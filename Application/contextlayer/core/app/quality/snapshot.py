"""Writing the trend that Atlas has always said it could not show.

`helix_quality_snapshots` was created with a unique key, a scope vocabulary and
a `denominator` column carrying the comment *"never a rate without its n"* — and
no writer. So the scorecard's response body said, honestly and for a long time,
that no trend was available because the deployment had no snapshot table. The
table was there. Nothing filled it.

**Snapshotted, never recomputed.** A trend derived from today's rows changes
retroactively every time somebody edits a concept: last month's coverage
improves because a definition was written yesterday. That is a chart of the
present drawn backwards, and it is worse than no chart, because it looks like
evidence of progress.

**One value per scope per metric per DAY.** The unique key ends in
`captured_at`, which is a `date` — so a re-run on the same day updates rather
than duplicating, and a week of retries does not become a week of noise.
"""

from __future__ import annotations

import uuid
from datetime import date
from typing import TYPE_CHECKING, Any

from sqlalchemy import text as sqltext

from .scorecard import scorecard_for

if TYPE_CHECKING:  # pragma: no cover
    from ..db.session import TenantSession


def capture(
    scoped: "TenantSession",
    *,
    lake_id: uuid.UUID,
    product_id: uuid.UUID | None = None,
    on: date | None = None,
) -> dict[str, Any]:
    """Snapshot one layer's scorecard. Returns what was written.

    Reads `scorecard_for` — the same function the screen calls — so a trend
    point and the number above it are the same computation by construction. Two
    implementations of "coverage" is exactly the divergence nobody re-derives to
    check, because a trend is trusted at a glance.
    """
    card = scorecard_for(scoped, lake_id=lake_id, product_id=product_id)
    metrics = card.get("metrics") or []
    total = card.get("total_concepts") or 0

    scope_kind = "product" if product_id else "lake"
    scope_id = str(product_id) if product_id else None
    day = on or date.today()

    written = 0
    for m in metrics:
        pct = m.get("pct")
        if pct is None:
            # An empty layer has no coverage — not 0% coverage. Writing a zero
            # would put a false floor in the chart on the day a product was
            # created, and every trend afterwards would be read as recovery
            # from a problem that never existed.
            continue

        scoped.session.execute(
            sqltext(
                """
                INSERT INTO helix_quality_snapshots
                    (org_id, lake_id, scope_kind, scope_id, metric, value,
                     denominator, captured_at, data_class)
                VALUES (:org, :lake, :sk, :sid, :metric, :value, :den, :day,
                        'operational_metadata')
                ON CONFLICT (org_id, lake_id, scope_kind, scope_id, metric, captured_at)
                DO UPDATE SET value = EXCLUDED.value,
                              denominator = EXCLUDED.denominator,
                              updated_at = now()
                """
            ),
            {
                "org": scoped.org_id, "lake": lake_id, "sk": scope_kind,
                "sid": scope_id, "metric": m["key"], "value": pct,
                # The n behind the rate. A percentage over four concepts and
                # one over four hundred are not the same claim, and a chart
                # without the denominator cannot tell them apart.
                "den": total, "day": day,
            },
        )
        written += 1

    return {
        "scope_kind": scope_kind, "scope_id": scope_id,
        "captured_at": day.isoformat(), "metrics": written,
        "denominator": total,
    }


def trend(
    scoped: "TenantSession",
    *,
    lake_id: uuid.UUID,
    product_id: uuid.UUID | None = None,
    metric: str | None = None,
    days: int = 90,
) -> list[dict[str, Any]]:
    """The recorded series. Empty until the job has run at least twice.

    Returned as points with their denominators attached, so a reader can see
    that a jump from 40% to 80% happened while the layer went from five
    concepts to six.
    """
    rows = scoped.session.execute(
        sqltext(
            """
            SELECT metric, value, denominator, captured_at
              FROM helix_quality_snapshots
             WHERE org_id = :org AND lake_id = :lake
               AND scope_kind = :sk
               AND scope_id IS NOT DISTINCT FROM :sid
               AND (CAST(:metric AS text) IS NULL OR metric = CAST(:metric AS text))
               AND captured_at >= CURRENT_DATE - CAST(:days AS integer)
             ORDER BY metric, captured_at
            """
        ),
        {
            "org": scoped.org_id, "lake": lake_id,
            "sk": "product" if product_id else "lake",
            "sid": str(product_id) if product_id else None,
            "metric": metric, "days": days,
        },
    ).all()

    return [
        {
            "metric": r.metric,
            "pct": float(r.value),
            "denominator": r.denominator,
            "on": r.captured_at.isoformat(),
        }
        for r in rows
    ]
