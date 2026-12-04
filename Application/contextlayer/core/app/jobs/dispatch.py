"""Claiming work across tenants, without a tenant session and without BYPASSRLS.

Every function here touches `helix_job_dispatch` and nothing else. That is the
whole discipline: the claim learns a job id and an owner, and every subsequent
read happens inside `Principal(org_id=…)`. One cross-tenant operation, and its
result is a primary key.

**`SKIP LOCKED` is what makes two workers safe.** Without it, worker B blocks on
the row worker A is claiming and the pool serialises to one. With it, B skips
that row and takes the next — so throughput scales with workers instead of
queueing behind the slowest claim.

**The lease, not the state, is what recovers a dead worker.** A worker that
crashes leaves `state='leased'` with an expiry in the past. Nothing needs to
detect the crash: `reap_expired` simply notices the lease ran out. That is why
the lease has a duration rather than the worker having a heartbeat timeout —
the row is self-describing, and a reaper that has to reason about liveness is a
reaper that gets it wrong during a GC pause.
"""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import text as sqltext

#: How long a claim is good for. Long enough that a slow stage does not lose its
#: own job, short enough that a crash is picked up while somebody still cares.
#: The worker heartbeats to extend, so this is the *silence* budget, not a
#: deadline on the work.
LEASE_SECONDS = 300

#: Back-off between attempts. Multiplied by attempt count, so a persistently
#: failing job stops competing with healthy work instead of hot-looping.
RETRY_BACKOFF_SECONDS = 60


def enqueue(
    session,
    *,
    job_id: uuid.UUID,
    org_id: uuid.UUID,
    kind: str,
    priority: int = 100,
    max_attempts: int = 3,
    run_after=None,
) -> None:
    """Make a job claimable. Call in the SAME transaction that creates it.

    Same transaction, not a follow-up: a dispatch row for a job that rolled back
    is a worker picking up work that does not exist, and a job with no dispatch
    row is work nothing will ever run. Both are silent. Writing them together
    makes both impossible.

    `ON CONFLICT DO NOTHING` because re-enqueueing an already-claimable job must
    not reset its attempt count — that is how a poisoned job escapes its own
    dead-letter.
    """
    session.execute(
        sqltext(
            """
            INSERT INTO helix_job_dispatch
                (job_id, org_id, kind, priority, max_attempts, run_after, state)
            VALUES (:j, :o, :k, :p, :ma, COALESCE(:ra, now()), 'queued')
            ON CONFLICT (job_id) DO NOTHING
            """
        ),
        {"j": job_id, "o": org_id, "k": kind, "p": priority,
         "ma": max_attempts, "ra": run_after},
    )


def claim(session, *, worker_id: str, kinds: list[str] | None = None) -> dict[str, Any] | None:
    """Take the next runnable job. Returns `{job_id, org_id, kind, attempts}`.

    The one query in this codebase that reads across tenants. It selects a
    primary key and an owner — deliberately not `payload`, not `lake_id`, not
    anything a tenant would call theirs.

    `FOR UPDATE SKIP LOCKED` inside a subquery rather than on the UPDATE
    directly, because PostgreSQL applies `SKIP LOCKED` to the row-locking step
    and the subquery is where the ordering is decided.
    """
    row = session.execute(
        sqltext(
            """
            UPDATE helix_job_dispatch d
               SET state = 'leased',
                   leased_by = :w,
                   lease_expires_at = now() + (:lease || ' seconds')::interval,
                   heartbeat_at = now(),
                   attempts = d.attempts + 1,
                   updated_at = now()
             WHERE d.job_id = (
                   SELECT job_id FROM helix_job_dispatch
                    WHERE state = 'queued'
                      AND run_after <= now()
                      -- a deleted organisation's work waits, queued, until it is restored (plan U3)
                      AND NOT EXISTS (SELECT 1 FROM platform_organizations o
                                       WHERE o.id = helix_job_dispatch.org_id
                                         AND o.status NOT IN ('active', 'provisioning'))
                      AND (CAST(:kinds AS text[]) IS NULL
                           OR kind = ANY(CAST(:kinds AS text[])))
                    ORDER BY priority, run_after, job_id
                    FOR UPDATE SKIP LOCKED
                    LIMIT 1
             )
            RETURNING d.job_id, d.org_id, d.kind, d.attempts, d.max_attempts
            """
        ),
        {"w": worker_id, "lease": str(LEASE_SECONDS), "kinds": kinds or None},
    ).first()
    if row is None:
        return None
    return {
        "job_id": row.job_id, "org_id": row.org_id, "kind": row.kind,
        "attempts": row.attempts, "max_attempts": row.max_attempts,
    }


def claim_specific(session, *, job_id: uuid.UUID, worker_id: str) -> bool:
    """Claim ONE named job. False means somebody else already has it.

    This is what keeps the in-process fast path and the worker pool from both
    running the same build. The API starts a job immediately so its stream feels
    live, and a worker may claim the same row a moment later — the single-flight
    unique index does NOT prevent that, because it prevents two *jobs*, not two
    *runs of one job*. Two runs would execute every stage twice against one job
    row: duplicate concepts, duplicate proposals, one stream interleaving two
    narrations.

    So the claim is the guard, and it is the same UPDATE the pool uses. Whoever
    gets the row runs it; the other returns quietly.
    """
    return session.execute(
        sqltext(
            "UPDATE helix_job_dispatch "
            "   SET state = 'leased', leased_by = :w, "
            "       lease_expires_at = now() + (:lease || ' seconds')::interval, "
            "       heartbeat_at = now(), attempts = attempts + 1, "
            "       updated_at = now() "
            " WHERE job_id = :j AND state = 'queued' AND run_after <= now() "
            "RETURNING job_id"
        ),
        {"j": job_id, "w": worker_id, "lease": str(LEASE_SECONDS)},
    ).first() is not None


def heartbeat(session, *, job_id: uuid.UUID, worker_id: str) -> bool:
    """Extend the lease. False means it was lost — stop working.

    Returning a boolean rather than raising, because losing a lease is a normal
    outcome of a slow stage plus a reaper, not an exception. A worker that finds
    its lease gone must abandon quietly: another worker already has the job, and
    two workers writing one job's concepts is worse than one job being late.
    """
    return session.execute(
        sqltext(
            "UPDATE helix_job_dispatch "
            "   SET lease_expires_at = now() + (:lease || ' seconds')::interval, "
            "       heartbeat_at = now(), updated_at = now() "
            " WHERE job_id = :j AND leased_by = :w AND state = 'leased' "
            "RETURNING job_id"
        ),
        {"j": job_id, "w": worker_id, "lease": str(LEASE_SECONDS)},
    ).first() is not None


def complete(session, *, job_id: uuid.UUID) -> None:
    """Terminal success. The row stays as the scheduling record."""
    session.execute(
        sqltext(
            "UPDATE helix_job_dispatch "
            "   SET state = 'done', leased_by = NULL, lease_expires_at = NULL, "
            "       updated_at = now() "
            " WHERE job_id = :j"
        ),
        {"j": job_id},
    )


def fail(session, *, job_id: uuid.UUID, error_class: str | None = None) -> str:
    """Record a failure and decide: retry with back-off, or dead-letter.

    Returns the state it moved to, so the caller can say which happened rather
    than inferring it.

    The decision is `attempts >= max_attempts`, evaluated against the row rather
    than a counter the worker carries — a worker that crashed after incrementing
    but before finishing must not get a free extra attempt.

    **`error_class`, never the message.** This table is readable with no tenant
    session; an exception string can quote a tenant's data, and the allowlist
    that permits this table to exist forbids content on it. The message lives on
    `helix_jobs.error`, behind RLS, where it belongs.
    """
    row = session.execute(
        sqltext(
            """
            UPDATE helix_job_dispatch
               SET state = CASE WHEN attempts >= max_attempts
                                THEN 'dead' ELSE 'queued' END,
                   dead_lettered_at = CASE WHEN attempts >= max_attempts
                                          THEN now() ELSE NULL END,
                   -- Back off proportionally to how many times this has failed.
                   run_after = now() + (attempts * :backoff || ' seconds')::interval,
                   leased_by = NULL,
                   lease_expires_at = NULL,
                   last_error_class = :ec,
                   updated_at = now()
             WHERE job_id = :j
            RETURNING state
            """
        ),
        {"j": job_id, "ec": (error_class or "unknown")[:80],
         "backoff": str(RETRY_BACKOFF_SECONDS)},
    ).first()
    return row.state if row else "unknown"


def dead_letter(session, *, job_id: uuid.UUID, error_class: str) -> None:
    """Terminal failure NOW, skipping the retries.

    Separate from `fail` because some failures are not transient and retrying
    them is dishonest: a job whose `kind` has no handler will not grow one
    between attempts, and burning three claims to discover that delays every
    healthy job behind it while telling an operator nothing new.
    """
    session.execute(
        sqltext(
            "UPDATE helix_job_dispatch "
            "   SET state = 'dead', dead_lettered_at = now(), "
            "       leased_by = NULL, lease_expires_at = NULL, "
            "       last_error_class = :ec, updated_at = now() "
            " WHERE job_id = :j"
        ),
        {"j": job_id, "ec": error_class[:80]},
    )


def reap_expired(session, *, limit: int = 100) -> list[Any]:
    """Return expired leases to the queue. The whole crash-recovery story.

    A worker that dies holding a lease needs no detection and no supervisor: the
    lease simply runs out. This is also the ONLY path that can rescue the jobs
    stranded before this existed — a job left `running` by a restarted API
    process has no dispatch row at all, which is why `backfill_orphans` exists
    separately rather than being folded in here.

    Attempts are NOT incremented on reap: the attempt was already counted at
    claim time, and counting it twice would dead-letter a job after one crash
    and one genuine failure rather than after `max_attempts` of either.

    Returns one row per reaped job — `job_id`, `org_id`, and the `state` it
    landed in (`queued` for a retry, `dead` when the attempts were already
    spent). The caller needs the dead ones and their owner because a job whose
    handler never ran left `helix_jobs.state` at `running`, and this module by
    discipline does not touch that table.
    """
    rows = session.execute(
        sqltext(
            """
            UPDATE helix_job_dispatch
               SET state = CASE WHEN attempts >= max_attempts
                                THEN 'dead' ELSE 'queued' END,
                   dead_lettered_at = CASE WHEN attempts >= max_attempts
                                          THEN now() ELSE NULL END,
                   leased_by = NULL, lease_expires_at = NULL,
                   last_error_class = COALESCE(last_error_class, 'lease_expired'),
                   updated_at = now()
             WHERE job_id IN (
                   SELECT job_id FROM helix_job_dispatch
                    WHERE state = 'leased' AND lease_expires_at < now()
                    ORDER BY lease_expires_at
                    FOR UPDATE SKIP LOCKED
                    LIMIT :lim
             )
            RETURNING job_id, org_id, state
            """
        ),
        {"lim": limit},
    ).all()
    return list(rows)


def replay(session, *, job_id: uuid.UUID) -> bool:
    """Put a dead-lettered job back in the queue. The operator's escape hatch.

    Resets `attempts` to zero, because a replay is a deliberate human decision
    that the cause has been addressed — carrying the old count forward would
    dead-letter it again on the first hiccup and make the button useless.
    """
    return session.execute(
        sqltext(
            "UPDATE helix_job_dispatch "
            "   SET state = 'queued', attempts = 0, dead_lettered_at = NULL, "
            "       run_after = now(), leased_by = NULL, lease_expires_at = NULL, "
            "       updated_at = now() "
            " WHERE job_id = :j AND state = 'dead' "
            "RETURNING job_id"
        ),
        {"j": job_id},
    ).first() is not None


def depth(session) -> dict[str, Any]:
    """Queue depth and the oldest expired lease. Needs no tenant context.

    Lease age is the number that matters: a rising oldest-lease means a worker
    died holding work, and a depth graph alone cannot show that — depth looks
    healthy while one job is re-leased forever.
    """
    by_state = {
        r.state: r.n for r in session.execute(
            sqltext("SELECT state, count(*) AS n FROM helix_job_dispatch GROUP BY state")
        ).all()
    }
    oldest = session.execute(
        sqltext(
            "SELECT EXTRACT(EPOCH FROM (now() - MIN(lease_expires_at))) "
            "  FROM helix_job_dispatch WHERE state = 'leased'"
        )
    ).scalar()
    return {
        "by_state": by_state,
        "queued": by_state.get("queued", 0),
        "dead_lettered": by_state.get("dead", 0),
        "oldest_expired_lease_seconds": int(oldest) if oldest and oldest > 0 else 0,
    }
