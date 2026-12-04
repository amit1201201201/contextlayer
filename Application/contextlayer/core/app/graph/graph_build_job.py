"""Running a graph build as a durable job.

**Why this is a job kind and not a background task.** A build is minutes of
model calls, and `BackgroundTasks` ties that work to the lifetime of the process
that served the request. A deploy, a crash, or an `uvicorn --reload` triggered by
saving a file would abandon a run mid-enrichment, leaving `helix_jobs` reading
`running` forever with nothing able to reclaim it — and the operator watching a
progress bar that had stopped moving for a reason nobody could see.

As a job kind, the row and its `helix_job_dispatch` lease are the run. A worker
that dies leaves an expired lease, `reap_expired` notices without needing to
detect the crash, and the record of how far it got survives in the event log.

**Everything the run needs is read from the job row.** That is the actual
requirement a durable job imposes: a worker picking this up after a restart was
never in the request, has no closure, and no `ContextVar`. Anything held only in
memory — the chosen model especially — is silently lost, and a build that quietly
falls back to the org default is worse than one that fails, because the graph it
writes looks fine.

The handler signature is `(*, org_id, user_id, job_id)`, which is the one shape
`jobs.worker._handlers` requires of every kind.
"""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import text as sqltext


#: What share of a build each phase accounts for, in the order they run.
#:
#: Weights, not measurements. The two model stages dominate and neither knows
#: its own size until it starts, so a bar computed only from finished work would
#: sit at zero for minutes and then jump straight to done — which reads as a
#: hang followed by a lie. These keep it monotonic and roughly proportional, and
#: within a batched phase the fraction interpolates on `batch`/`of`, so a long
#: ENRICH visibly moves instead of looking stuck.
#:
#: `WRITE` appears once here but is emitted twice — once by the context stage
#: and once by the records stage — which is why the narrator keeps a high-water
#: mark rather than trusting this directly.
_PHASE_PLAN: tuple[tuple[str, float], ...] = (
    ("SURVEY", 0.02),
    ("REPLACE", 0.03),
    ("ENRICH", 0.40),
    ("RESOLVE", 0.05),
    ("WRITE", 0.05),
    ("CONTEXT_DONE", 0.02),
    ("RECORDS", 0.02),
    ("EXTRACT", 0.28),
    ("RECORDS_DONE", 0.03),
    ("PUBLISH", 0.08),
    ("DONE", 0.02),
)


def _progress(event: dict[str, Any]) -> float | None:
    """How far along, from the phase and its batch counter. None if unknown.

    **None rather than a guess.** An unrecognised phase means this table has
    fallen behind the pipeline, and a client that keeps its previous value is
    still right, where one handed `0.0` shows the build starting over.
    """
    phase = str(event.get("phase") or "").upper()
    done = 0.0
    for name, weight in _PHASE_PLAN:
        if name == phase:
            share = 1.0
            total = event.get("of")
            if total:
                try:
                    share = float(event.get("batch") or 0) / float(total)
                except (TypeError, ValueError, ZeroDivisionError):
                    share = 0.0
            return round(min(1.0, done + weight * min(1.0, max(0.0, share))), 4)
        done += weight
    return None


def _say(event: dict[str, Any]) -> str:
    """One human sentence for an event, because the stream is read by people.

    A phase name is a label from the pipeline's vocabulary, not an explanation:
    `RESOLVE` tells an operator nothing about whether to keep waiting.
    """
    phase = str(event.get("phase") or "").upper()
    total = event.get("of")
    where = f" ({event.get('batch')} of {total})" if total else ""
    if event.get("state") == "failed":
        return f"{phase.title()} failed{where}: {event.get('why') or 'see the log'}"
    if event.get("state") == "skipped":
        return f"{phase.title()} skipped: {event.get('why') or 'nothing to do'}"
    return {
        "SURVEY": "Reading what the chosen sources hold.",
        "REPLACE": "Clearing the previous graph.",
        "ENRICH": f"Describing tables{where}.",
        "RESOLVE": "Grounding entity types in their tables and columns.",
        "WRITE": "Writing to Neo4j.",
        "CONTEXT_DONE": "Context layer written.",
        "RECORDS": "Extracting records from the documents.",
        "EXTRACT": f"Reading passages{where}.",
        "RECORDS_DONE": "Records written.",
        "PUBLISH": "Publishing concepts so the product can be released.",
        "DONE": "Graph built.",
    }.get(phase, phase.title() or "Working.")


def run_graph_build(*, org_id: uuid.UUID, user_id: uuid.UUID, job_id: uuid.UUID) -> None:
    """Build the graph for `job_id`. The worker's entry point, and the API's.

    Reads its own parameters from the job row, so this is callable by a worker
    that knows nothing but the id — which is exactly what makes the run survive
    the process that requested it.
    """
    import logging

    from ..autopilot import runner
    from ..db.session import Principal as _Principal, unit_of_work
    from . import graph_context, graph_pipeline

    log = logging.getLogger("helix.graph_build")
    #: Highest fraction reported so far. See `narrate`.
    high_water = {"pct": 0.0}
    principal = _Principal(
        user_id=user_id, org_id=org_id, scope_paths=("org",), actor_kind="user"
    )

    # The row IS the request. A worker resuming after a restart has nothing else.
    with unit_of_work(principal) as scoped:
        row = scoped.session.execute(
            sqltext(
                "SELECT lake_id, product_id, payload FROM helix_jobs "
                " WHERE org_id = helix_current_org() AND id = :i"
            ),
            {"i": job_id},
        ).mappings().first()
    if row is None:
        msg = f"graph build job {job_id} no longer exists"
        raise LookupError(msg)

    lake_id = row["lake_id"]
    product_id = row["product_id"]
    payload: dict[str, Any] = row["payload"] or {}
    options: dict[str, Any] = payload.get("options") or {}

    # Persisted at enqueue time, because a ContextVar does not survive into a
    # background task and certainly not into another process. Without this the
    # picker is silently ignored and the build runs on the org default.
    preferred_model = payload.get("preferred_model")
    if preferred_model:
        from ..model.selection import preferred_model as _var

        _var.set(preferred_model)

    policy = graph_context.GroundingPolicy(
        enrich_semantics=bool(options.get("enrich_semantics", True)),
        include_samples=bool(options.get("include_samples", False)),
        include_reference_data=bool(options.get("include_reference_data", False)),
    )

    def narrate(event: dict) -> None:
        """Progress, persisted on its OWN connection, as it happens.

        **Its own connection is the whole point.** The build runs in one
        transaction, and `/jobs/{id}/stream` reads on a different one — so an
        event written on the build's session stays invisible until the run ends
        and commits the lot in a single burst. That is precisely the defect
        `autopilot.runner._emit` documents: twenty-eight events, one
        transaction, one timestamp, and a screen that showed nothing for an
        entire run while the work was going fine.

        It also means the log does not share the fate of the work it describes.
        If EXTRACT dies on batch 40, the 39 events before it are the diagnosis,
        and rolling them back with the write would destroy exactly the record
        somebody needs to understand the failure.

        Telemetry, never the work: every failure here is swallowed, because a
        build must not fail on account of nobody being able to watch it.
        """
        pct = _progress(event)
        if pct is not None:
            # Monotonic. `WRITE` is emitted by both stages, so the raw fraction
            # goes backwards after EXTRACT — and a bar that retreats reads as
            # the build restarting.
            pct = max(pct, high_water["pct"])
            high_water["pct"] = pct

        try:
            with unit_of_work(principal) as ev:
                runner._emit(
                    ev,
                    job_id,
                    phase=str(event.get("phase") or "")[:40],
                    kind="error" if event.get("state") == "failed" else "progress",
                    message=_say(event),
                    payload={**event, "progress": pct},
                )
        except Exception:  # noqa: BLE001 - see the docstring
            pass

    # `helix_jobs` is touched in its own transaction and then left alone.
    #
    # The build used to hold this row's lock for its entire run, which made the
    # narrator above impossible: an UPDATE from another connection would have
    # blocked on the lock until the build finished, so the "live" progress log
    # would have arrived in one burst at the end, or deadlocked the build.
    try:
        with unit_of_work(principal) as scoped:
            scoped.session.execute(
                sqltext(
                    "UPDATE helix_jobs SET state = 'running', started_at = now() "
                    " WHERE org_id = helix_current_org() AND id = :i"
                ),
                {"i": job_id},
            )
    except Exception:  # noqa: BLE001 - the build is what matters
        log.exception("could not mark graph build %s running", job_id)

    try:
        with unit_of_work(principal) as scoped:
            result = graph_pipeline.build(
                scoped,
                lake_id=lake_id,
                product_id=product_id,
                policy=policy,
                extract_records=bool(options.get("extract_records", True)),
                emit=narrate,
                job_id=job_id,
            )

        # `completed`, not `succeeded`: the CHECK admits
        # queued|leased|running|blocked|completed|failed|dead, and there is no
        # `result` column — an outcome belongs in the event log, where the rest
        # of the narration already is. Writing both wrong meant a build that
        # finished correctly raised on its last statement and was recorded as a
        # FAILURE, with the graph sitting in Neo4j perfectly intact.
        with unit_of_work(principal) as scoped:
            scoped.session.execute(
                sqltext(
                    "UPDATE helix_jobs SET state = 'completed', phase = 'DONE', "
                    "       finished_at = now(), error = NULL "
                    " WHERE org_id = helix_current_org() AND id = :i"
                ),
                {"i": job_id},
            )
            runner._emit(
                scoped, job_id, phase="DONE", kind="completed",
                message=_say({"phase": "DONE"}),
                payload={**result, "progress": 1.0},
            )
    except Exception as exc:  # noqa: BLE001
        log.exception("graph build %s failed", job_id)
        try:
            with unit_of_work(principal) as scoped:
                scoped.session.execute(
                    sqltext(
                        "UPDATE helix_jobs SET state = 'failed', finished_at = now(), "
                        "       error = :e WHERE org_id = helix_current_org() AND id = :i"
                    ),
                    {"i": job_id, "e": str(exc)[:2000]},
                )
                # The stream must carry the ending too. A watcher that saw
                # progress stop with no final event cannot tell a failure from
                # a dropped connection.
                runner._emit(
                    scoped, job_id, phase="DONE", kind="error",
                    message=f"Build failed: {str(exc)[:300]}",
                    payload={"error": str(exc)[:2000]},
                )
        except Exception:  # noqa: BLE001 - the log already carries it
            pass
