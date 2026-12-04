"""The periodic pass — the caller three finished modules never had.

`plan_derivation`, the derivation executor and `measure_freshness` are all
complete, correct and were reachable from nothing. That is the shape of the
whole Pulse finding: not missing logic, missing a *runtime*. This module is the
runtime, and it is deliberately small — one function per thing, called on a
timer by the worker.

**Why a timer and not a trigger.** A database trigger firing derivation would
run it inside the transaction that captured the event, which couples a source
sync to a model call and makes a slow embedding roll back a discovery. Events
land durably; the sweep drains them. That separation is why a restart loses
nothing.

**Every step is per-tenant, and the tenant comes from the row.** The sweep runs
inside `Principal(org_id=…)` like any request. The cross-tenant question —
*which orgs have work?* — is answered by the claim surface, never by reading a
tenant table without a session.
"""

from __future__ import annotations

import logging
import uuid
from typing import TYPE_CHECKING, Any

from sqlalchemy import text as sqltext

from ..db.session import keep_going

if TYPE_CHECKING:  # pragma: no cover
    from ..db.session import TenantSession

log = logging.getLogger("helix.pulse.sweep")


def sweep_lake(
    scoped: "TenantSession", *, lake_id: uuid.UUID, product_id: uuid.UUID | None = None
) -> dict[str, Any]:
    """Plan, execute and measure — one lake, one pass.

    Ordered deliberately: planning first so this pass executes what it just
    planned rather than leaving it a tick behind, and freshness last so it
    measures a settled state rather than one mid-drain.
    """
    from . import events, execute  # noqa: PLC0415

    from ..quality import snapshot as quality  # noqa: PLC0415

    planned = events.plan_derivation(scoped, lake_id=lake_id, product_id=product_id)
    ran = execute.run_queued(scoped, lake_id=lake_id)
    fresh = _measure_all(scoped, lake_id=lake_id)

    # The governance trend, recorded AFTER the derivation ran — so a day's point
    # reflects the state the derivation left, not the one it was about to
    # change. One row per metric per day; a re-run updates rather than
    # duplicating.
    # A failed snapshot must not fail the sweep — losing one day of a trend is a
    # gap in a chart; losing the derivation is stale meaning being served. Under
    # a SAVEPOINT, because a plain catch would abort the transaction and take
    # the freshness writes above down with it.
    snap = {"metrics": 0}
    with keep_going(scoped, what=f"quality snapshot for lake {lake_id}"):
        snap = quality.capture(scoped, lake_id=lake_id, product_id=product_id)

    return {
        "lake_id": str(lake_id),
        "planned": len(planned),
        **ran,
        **fresh,
        "quality_metrics_snapshotted": snap.get("metrics", 0),
    }


def _measure_all(scoped: "TenantSession", *, lake_id: uuid.UUID) -> dict[str, int]:
    """Call `measure_freshness` for every connection that has captured anything.

    It computes declared-tier-versus-achieved p50/p95 into `helix_freshness_slos`
    and has never been called, so the table has always been empty and
    `breaching` has never been set. A declared tier alone is a promise; this is
    whether it was kept — and a connection claiming `live` while delivering
    hourly should say so on its own page rather than be discovered.

    Only connections with events: measuring a source that has never reported
    would write a row asserting a lag nobody observed.

    **`measured` counts what was actually written, not what was attempted.**
    `measure_freshness` returns `{"measured": False}` when a connection's events
    carry no `observed_at` — lag is `captured_at - observed_at`, so without the
    first there is nothing to measure, and snapshot-diff drift events genuinely
    have none. Counting attempts would report a freshness figure for a
    connection whose SLO row was never written, which is the exact shape of
    every other defect this work has been pulling out.
    """
    from . import events  # noqa: PLC0415

    conns = scoped.session.execute(
        sqltext(
            "SELECT DISTINCT connection_id FROM helix_change_events "
            " WHERE org_id = :o AND lake_id = :l AND connection_id IS NOT NULL"
        ),
        {"o": scoped.org_id, "l": lake_id},
    ).scalars().all()

    measured = unmeasurable = 0
    for cid in conns:
        # One unmeasurable connection must not stop the others being measured —
        # an SLO table missing every row because of one bad connection is worse
        # than one missing row. The savepoint is what makes that true: without
        # it the first failure aborts the transaction and the remaining
        # connections report failures they never actually had.
        outcome = {"measured": False}
        with keep_going(scoped, what=f"freshness for connection {cid}"):
            outcome = events.measure_freshness(
                scoped, connection_id=cid, lake_id=lake_id
            )
        if outcome.get("measured"):
            measured += 1
        else:
            unmeasurable += 1
    return {"freshness_measured": measured, "freshness_unmeasurable": unmeasurable}


def capture_due(scoped: "TenantSession", *, limit: int = 10) -> dict[str, Any]:
    """Re-read the SHAPE of every source whose tier says it is due.

    This is the runtime capture never had. Schema drift was already captured —
    re-discovery compares what it finds against what it stored and emits a
    `schema_change` per difference — but nothing decided when to look, so the
    freshness of a source's shape was the freshness of somebody's attention.

    **Failures are per connection.** A source that is unreachable is a fact
    about that source, and letting it abort the pass would let one dead
    credential freeze capture for every other source in the tenant.

    Row-level polling is deliberately not driven from here; see
    `schedule.py` for why a cursor column may not be guessed.
    """
    from . import schedule  # noqa: PLC0415

    out = {"checked": 0, "events": 0, "failed": 0,
           # Row capture is reported separately from structural re-reads. They
           # answer different questions and conflating the counts would hide a
           # source whose SHAPE is current while its ROWS are not.
           "row_entities": 0, "row_events": 0, "row_failed": 0}
    for conn in schedule.due(scoped, limit=limit):
        cid = conn["connection_id"]
        try:
            # The shared discovery route commits its catalogue snapshot and
            # emitted events. It therefore cannot run inside keep_going's
            # nested transaction: committing inside a SAVEPOINT closes the
            # context and made every scheduled rediscovery fail on exit. The
            # watermark is written only after that committed call succeeds.
            #
            # That commit also drops `app.org_id` — `set_config(..., true)` is
            # transaction-local by design (see `TenantSession.renew_context`).
            # Without renewing here, every statement after the FIRST
            # connection's rediscover raises `tenant context not set`: the
            # watermark write two lines down, this connection's own row
            # capture, and every connection after it in this org's pass,
            # since the session carries no context into the next transaction.
            # This was unreachable until today — `capture_due` had never
            # actually run against real data, since `sweep_all_tenants` never
            # swept an org with no `helix_job_dispatch` history to begin with.
            out["events"] += _rediscover(scoped, connection_id=cid)
            scoped.renew_context()
            schedule.mark_read(scoped, connection_id=cid)
            out["checked"] += 1

            # A source that was failing and just came back is worth a row on
            # its own timeline — see `_record_scheduled_probe` for why this
            # writes nothing when the last known state already agrees.
            _record_scheduled_probe(scoped, connection_id=cid, ok=True)

            # ROW CAPTURE, for entities a steward has actually declared.
            #
            # `poll_watermark` and `snapshot_diff` have been complete since
            # Pulse was written and had no caller, because nothing modelled a
            # cursor. Migration 0035 models one; this is the call that was
            # missing. Entities with `capture_mode = 'none'` — the default —
            # cost one indexed lookup and nothing else.
            from . import rowcapture  # noqa: PLC0415

            rows = rowcapture.poll(scoped, connection_id=cid)
            out["row_entities"] += rows["entities"]
            out["row_events"] += rows["events"]
            out["row_failed"] += rows["failed"]
        except Exception as exc:  # noqa: BLE001
            scoped.session.rollback()
            # A rollback drops context exactly like a commit does — the same
            # reason `keep_going` renews on both branches. Skipping this is
            # how one connection's failure becomes every later connection's
            # failure in this pass, with a misleading "tenant context not
            # set" instead of the real error.
            scoped.renew_context()
            log.warning("capture for connection %s failed", cid, exc_info=True)
            out["failed"] += 1
            _record_scheduled_probe(scoped, connection_id=cid, ok=False, detail=str(exc))

    # RETENTION, once per pass rather than once per connection. The shadow copy
    # under a delta holds real source values, and a copy with no expiry is a
    # second database nobody agreed to run. Each connection sets its own window;
    # this only enforces what was already agreed.
    try:
        from . import deltas as row_deltas  # noqa: PLC0415

        out["deltas_pruned"] = row_deltas.prune(scoped)
    except Exception:  # noqa: BLE001
        # Retention failing must not fail the capture that already succeeded.
        scoped.session.rollback()
        scoped.renew_context()
        log.warning("delta retention pass failed", exc_info=True)
        out["deltas_pruned"] = 0
    return out


def capture_sources(scoped: "TenantSession", *,
                    connection_ids: list[uuid.UUID]) -> dict[str, Any]:
    """Look at these sources NOW, whatever their tier says.

    `capture_due` asks the schedule which sources are ready to be looked at, and
    that is right for a timer. It is wrong for somebody pressing **Refresh
    now**: a T4 source is polled in minutes-to-hours, so a steward who adds a
    column and immediately asks for a refresh would be told nothing changed —
    over a source that plainly did.

    That is the worst available answer, because it is a confident one. So a
    product refresh reads its OWN sources first and then asks what changed.

    **A source that cannot be read is named, not counted as clean.** `failed`
    carries the connection and the error, and the caller puts it where a
    reviewer sees it. Silently returning zero events for an unreachable database
    is how a product goes stale while its Pulse tab reports a quiet estate.
    """
    from . import rowcapture  # noqa: PLC0415

    out: dict[str, Any] = {"checked": 0, "events": 0, "row_events": 0,
                           "failed": []}
    for cid in connection_ids:
        try:
            # Commits internally, which drops `app.org_id` — the GUC is
            # transaction-local by design. Renewed on BOTH branches for the
            # same reason a rollback needs it.
            out["events"] += _rediscover(scoped, connection_id=cid)
            scoped.renew_context()
            rows = rowcapture.poll(scoped, connection_id=cid)
            out["row_events"] += rows["events"]
            out["checked"] += 1
        except Exception as exc:  # noqa: BLE001
            scoped.session.rollback()
            scoped.renew_context()
            log.warning("pulse: capture for connection %s failed", cid,
                        exc_info=True)
            out["failed"].append({"connection_id": str(cid),
                                  "why": str(exc)[:200]})
    return out


def _rediscover(scoped: "TenantSession", *, connection_id: uuid.UUID) -> int:
    """Re-read one source's catalogue and emit what changed.

    Delegates to the same discovery the manual button calls, so a scheduled
    look and a human's look produce identical events — two implementations of
    "what changed" is how a scheduled sweep and a manual refresh come to
    disagree about the same source.
    """
    from ..api.build_routes import discover_connection  # noqa: PLC0415

    # The route function itself, not a copy of its body. It is an ordinary
    # function whose `scoped` is a FastAPI dependency default, so calling it
    # with an explicit session is exactly what the HTTP path does — and any
    # future change to what discovery emits reaches both callers at once.
    result = discover_connection(connection_id, scoped=scoped)
    return int((result or {}).get("drift_events_raised") or 0)


def _last_probe_ok(scoped: "TenantSession", *, connection_id: uuid.UUID) -> bool | None:
    """The most recent test result on record for this connection, either
    trigger — `None` if it has never been probed at all."""
    return scoped.session.execute(
        sqltext(
            """
            SELECT ok FROM helix_connection_tests
             WHERE connection_id = :c
             ORDER BY created_at DESC
             LIMIT 1
            """
        ),
        {"c": connection_id},
    ).scalar()


def _record_scheduled_probe(
    scoped: "TenantSession", *, connection_id: uuid.UUID, ok: bool, detail: str = "",
) -> None:
    """Write a `trigger='scheduled'` row to `helix_connection_tests` — but
    only when `ok` disagrees with the last recorded result, manual or
    scheduled. A source failing every 15 minutes for a week would otherwise
    leave hundreds of identical "still broken" rows and evict the manual test
    history the 20-row cap on the connection detail page actually shows.
    Transition-only logging gives exactly "broke at 3:14pm Tuesday" /
    "recovered at 9:02am Wednesday" instead of one row per tick.

    Best-effort: this is an audit trail, not the capture itself, so a failure
    here must never be why a scheduled sweep looks broken to the caller. It
    rolls back and renews context on its own error rather than raising into
    `capture_due`'s loop, which has already decided the real outcome for this
    connection by the time this runs.

    `read_only_verified` is left NULL, never False — discovery never attempts
    a write, so nothing here measured it either way (see that column's own
    docstring on `ConnectionTest`).
    """
    from ..api.build_routes import _failure_class, _remediation_for  # noqa: PLC0415

    try:
        if _last_probe_ok(scoped, connection_id=connection_id) == ok:
            return

        failure_class = None if ok else _failure_class(detail)
        scoped.session.execute(
            sqltext(
                """
                INSERT INTO helix_connection_tests
                    (org_id, connection_id, ok, read_only_verified, failure_class,
                     failure_detail, reason_code, remediation, trigger,
                     started_at, finished_at)
                VALUES (helix_current_org(), :c, :ok, NULL, :fc,
                        :detail, :rc, :rem, 'scheduled',
                        now(), now())
                """
            ),
            {
                "c": connection_id,
                "ok": ok,
                "fc": failure_class,
                "detail": None if ok else (detail or None),
                "rc": failure_class.upper() if failure_class else None,
                "rem": _remediation_for(failure_class, detail) if failure_class else None,
            },
        )
    except Exception:  # noqa: BLE001
        scoped.session.rollback()
        scoped.renew_context()
        log.warning("could not record scheduled probe for connection %s", connection_id, exc_info=True)


def lakes_with_pending_work(scoped: "TenantSession") -> list[tuple[uuid.UUID, uuid.UUID | None]]:
    """`(lake_id, product_id)` pairs with something to do, in THIS tenant.

    A sweep that walked every lake on every tick would do most of its work
    finding nothing. Unprocessed events and queued derivations are the two
    signals, unioned, so a lake with either is visited and a quiet lake costs
    one indexed query.

    Product scope comes from the derivation jobs rather than being enumerated,
    because a change event is deliberately product-blind — one physical fact
    about a source, not three copies of it.
    """
    return [
        (r.lake_id, r.product_id)
        for r in scoped.session.execute(
            sqltext(
                """
                SELECT DISTINCT lake_id, CAST(NULL AS uuid) AS product_id
                  FROM helix_change_events
                 WHERE org_id = :o AND processed_at IS NULL
                   AND dead_lettered_at IS NULL AND lake_id IS NOT NULL
                UNION
                SELECT DISTINCT lake_id, product_id
                  FROM helix_derivation_jobs
                 WHERE org_id = :o AND state = 'queued'
                   AND (run_after IS NULL OR run_after <= now())
                """
            ),
            {"o": scoped.org_id},
        ).all()
    ]
