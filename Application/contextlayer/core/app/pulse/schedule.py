"""When a source is next looked at — the runtime capture never had.

Schema drift IS captured: re-discovery compares the shape it finds against the
shape it stored and emits a `schema_change` event per difference. Everything
downstream of that now runs. What was missing is anything deciding **when** to
look, so the freshness of a source's shape was the freshness of somebody's
attention.

**The tier is a promise about latency, and it is what sets the interval.**
`helix_connections.capture_tier` already records T1–T6 and the freshness SLO
already measures achieved p95 against the tier's target. This closes that loop:
the tier decides how often, the SLO says whether it was kept, and the two can
disagree visibly instead of the tier being an unbacked claim.

**Structural re-discovery only.** This schedules a look at a source's SHAPE —
its objects and columns — which is cheap, read-only, and needs no cursor.
Row-level polling (T4 `poll_watermark`) is deliberately NOT scheduled here: it
needs a declared cursor column per entity, nothing models one, and inferring it
from a temporal column is a guess whose failure mode is silence. Polling the
wrong column misses every change forever while looking exactly like a source
that never changes.
"""

from __future__ import annotations

import uuid
from datetime import timedelta
from typing import TYPE_CHECKING, Any

from sqlalchemy import text as sqltext

if TYPE_CHECKING:  # pragma: no cover
    from ..db.session import TenantSession

#: How often a tier's shape is re-read, in seconds.
#:
#: Deliberately slower than the tier's own freshness target: the target is about
#: ROWS arriving, and a schema changes when somebody deploys, not continuously.
#: Re-reading a catalogue every minute would spend a source's connection budget
#: discovering nothing.
TIER_INTERVAL_SECONDS: dict[str, int] = {
    "T1": 900,      # change feed — the shape can move whenever a deploy does
    "T2": 900,
    "T3": 1800,
    "T4": 3600,
    "T5": 21600,    # snapshot comparison — expensive, and the slowest promise
    "T6": 3600,
}
DEFAULT_INTERVAL_SECONDS = 21600
DEFAULT_FILE_INTERVAL_SECONDS = 300

#: A source that has never been read is due immediately. Stated rather than
#: defaulted to "now minus the interval", because a connection activated
#: seconds ago should be looked at once before it waits six hours.
NEVER = None


def interval_for(tier: str | None) -> int:
    return TIER_INTERVAL_SECONDS.get(str(tier or ""), DEFAULT_INTERVAL_SECONDS)


def effective_interval_seconds(
    *, connector_kind: str | None, capture_tier: str | None, config: dict | None
) -> int:
    """The interval that will actually govern this connection's next check.

    Shared by `due()` (which needs it to decide who is overdue) and the
    connection-detail API (which needs the same number to tell a user when
    their chosen frequency will next fire) — computed once so the two can
    never quote different answers for the same connection.
    """
    configured = (config or {}).get("pulse_interval_seconds")
    if configured is not None:
        try:
            return max(60, min(int(configured), 2_592_000))
        except (TypeError, ValueError):
            pass
    if connector_kind == "files":
        return DEFAULT_FILE_INTERVAL_SECONDS
    return interval_for(capture_tier)


def due(
    scoped: "TenantSession", *, lake_id: uuid.UUID | None = None, limit: int = 25
) -> list[dict[str, Any]]:
    """Connections whose shape is due another look, most overdue first.

    Only `active` connections. A paused one is paused deliberately, and a
    scheduler that kept reading it would make the pause button a suggestion.

    Overdue-first rather than round-robin: if the worker cannot keep up, the
    source that has waited longest is the one whose drift has had the most time
    to matter.
    """
    rows = scoped.session.execute(
        sqltext(
            """
            SELECT c.id, c.name, c.connector_kind, c.config,
                   c.capture_tier, c.status,
                   w.last_captured_at,
                   EXTRACT(EPOCH FROM (now() - w.last_captured_at)) AS age_seconds
              FROM helix_connections c
              LEFT JOIN LATERAL (
                    SELECT max(last_captured_at) AS last_captured_at
                      FROM helix_capture_watermarks x
                     WHERE x.org_id = c.org_id AND x.connection_id = c.id
                       AND x.entity = '__schema__'
              ) w ON TRUE
             WHERE c.org_id = :org
               AND c.status = 'active'
             ORDER BY w.last_captured_at NULLS FIRST
             LIMIT :lim
            """
        ),
        {"org": scoped.org_id, "lim": limit},
    ).all()

    out: list[dict[str, Any]] = []
    for r in rows:
        # A customer may choose a faster/slower directory scan, but a
        # sub-minute recursive walk is an accidental denial of service -- and
        # a month between structural checks is the outer edge of useful: long
        # enough for a source that barely changes, short enough that a real
        # schema change is still caught within one billing cycle rather than
        # discovered by a downstream failure. Clamp lives in
        # `effective_interval_seconds`, shared with the detail API.
        every = effective_interval_seconds(
            connector_kind=r.connector_kind, capture_tier=r.capture_tier, config=r.config
        )
        age = float(r.age_seconds) if r.age_seconds is not None else None
        if age is not None and age < every:
            continue
        out.append({
            "connection_id": r.id,
            "name": r.name,
            "tier": r.capture_tier,
            "interval_seconds": every,
            "age_seconds": int(age) if age is not None else None,
            # The honest reason, so an operator reading the queue knows whether
            # a source is overdue or merely new.
            "why": (
                "never read" if age is None
                else f"last read {int(age)}s ago, tier allows {every}s"
            ),
        })
    return out


def mark_read(
    scoped: "TenantSession", *, connection_id: uuid.UUID, entity: str = "__schema__"
) -> None:
    """Record that a source's shape was just looked at.

    Written to `helix_capture_watermarks` under a reserved entity name rather
    than a new table: a watermark is exactly what this is — the point in time a
    source was last read — and the existing row already carries the cursor and
    the content hash a row-level tier would use.

    `__schema__` is reserved because a real entity is a table name, and a table
    called `__schema__` would be a source deliberately colliding with a
    reserved word.
    """
    scoped.session.execute(
        sqltext(
            """
            INSERT INTO helix_capture_watermarks
                (org_id, connection_id, entity, last_captured_at, data_class)
            VALUES (:org, :conn, :entity, now(), 'operational_metadata')
            ON CONFLICT (org_id, connection_id, entity)
            DO UPDATE SET last_captured_at = now(), updated_at = now()
            """
        ),
        {"org": scoped.org_id, "conn": connection_id, "entity": entity},
    )


def observed_tier(age_seconds: float | None, declared: str | None) -> str:
    """What tier this source's ACTUAL cadence would justify.

    Reported beside the declared one so a connection claiming `T1` and read
    every six hours says so on its own page rather than being discovered. A
    declared tier is a promise; this is the evidence.
    """
    if age_seconds is None:
        return "unread"
    for tier, every in sorted(TIER_INTERVAL_SECONDS.items(), key=lambda kv: kv[1]):
        if age_seconds <= every:
            return tier
    return "slower than T5"
