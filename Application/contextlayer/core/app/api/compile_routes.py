"""Staged compile and mediation — the execution half of the Autopilot.

EXTRACT → RECONCILE → **MEDIATE** → UNIFY, plus the two surfaces a human needs
while it runs: the persisted narration, and the checkpoint where the run stops
and waits for a decision.

Kept in its own module rather than appended to the build surface because these
routes have a different shape from the CRUD ones — they stream, they block, and
they are the only place in the product where an HTTP request deliberately
returns *"I stopped and I need you"* as a success.
"""
from __future__ import annotations

import uuid
from typing import Any

from fastapi import APIRouter, BackgroundTasks, Depends, Header, Request
from pydantic import BaseModel
from sqlalchemy import text as sqltext

from ..db.session import TenantSession
from ..errors import invalid_action, not_found
from .deps import get_scoped, requires

router = APIRouter(prefix="/helix/api/v1", tags=["autopilot"])


def _one(scoped: TenantSession, sql: str, **params: Any):
    return scoped.session.execute(sqltext(sql), params).first()


class CompileIn(BaseModel):
    plan_id: uuid.UUID
    thread_id: uuid.UUID | None = None
    connection_ids: list[uuid.UUID] | None = None
    #: Set to compile a product-owned meaning layer that overlays the shared
    #: one. Left unset, the run writes the lake's shared layer.
    product_id: uuid.UUID | None = None


def _method_for(scoped: TenantSession, product_id: uuid.UUID | None):
    """The representation this scope compiles into.

    **Without this the Methods picker is decoration.** The route ran the shared
    spine and stopped, so a product set to `okf_files` produced typed rows and
    no bundle -- the setting saved, the screen showed it, and nothing acted on
    it. That is the worst kind of gap: everything reads as configured.

    A lake compiles with the platform default. Only a product can choose,
    because only a product owns a meaning layer to choose for.
    """
    from ..compile import resolve_method  # noqa: PLC0415

    stored = None
    if product_id is not None:
        stored = scoped.session.execute(
            sqltext("SELECT compilation_method FROM helix_context_products WHERE id = :p"),
            {"p": product_id},
        ).scalar()
    return resolve_method(stored)


@router.post("/lakes/{lake_id}/compile", dependencies=[Depends(requires("compile.run"))])
def compile_lake(
    lake_id: uuid.UUID,
    body: CompileIn,
    background: BackgroundTasks,
    detach: bool = False,
    scoped: TenantSession = Depends(get_scoped),
) -> dict[str, Any]:
    """Execute an approved plan.

    **`detach=true` is what the UI uses, and it is not an optimisation.** A
    compile reads every bound source and writes a graph; against a remote
    database that is minutes of round trips, and a browser gives up long before
    it finishes. Running it inline meant the work completed server-side while
    the screen showed a transport timeout — the worst shape available, because
    the obvious next move is to retry a compile that already ran.

    Detached, this returns the job id as soon as the row is committed, and the
    caller narrates from `/jobs/{id}/stream`. The events are the same events:
    every one is persisted to `helix_job_events` before it is streamed, which
    is also what makes `Last-Event-ID` resume work rather than replaying from
    zero.

    Inline, it returns when the run finishes **or blocks at MEDIATE**.
    """
    from .. import ledger
    from ..autopilot import runner

    # Precedence: what the caller asked for, then what the PRODUCT has chosen,
    # then everything active.
    #
    # The middle rung is the one that was missing. A product-scoped compile fell
    # straight through to "every active connection in the organisation", so
    # choosing sources on a product changed nothing about what it read — and the
    # product overview listed those same unfiltered sources back, which made the
    # behaviour look intentional.
    from .product_routes import scope_connection_ids  # noqa: PLC0415

    connection_ids = body.connection_ids or scope_connection_ids(
        scoped, lake_id=lake_id, product_id=body.product_id
    )
    actor = ledger.Actor(actor_type="user", actor_id=str(scoped.principal.user_id))

    started = runner.start_run(
        scoped,
        lake_id=lake_id,
        plan_id=body.plan_id,
        thread_id=body.thread_id,
        connection_ids=connection_ids,
        product_id=body.product_id,
        actor=actor,
    )
    # The job row is committed before execution so a crash mid-compile leaves a
    # findable run rather than nothing at all. Committing ends the transaction,
    # which drops `app.org_id` — hence the renewal, without which the very next
    # statement fails with "tenant context not set".
    scoped.session.commit()
    scoped.renew_context()

    job_id = uuid.UUID(started["job_id"])

    if detach:
        # The session this request holds dies with the response, so the
        # background task opens its own — a detached run that borrowed a closed
        # connection would fail on its first statement, after telling the user
        # it had started.
        background.add_task(
            _run_detached,
            org_id=scoped.org_id,
            user_id=scoped.principal.user_id,
            job_id=job_id,
            lake_id=lake_id,
            product_id=body.product_id,
            connection_ids=connection_ids,
            method_key=_method_for(scoped, body.product_id).key,
        )
        return {
            **started,
            "state": "running",
            "detached": True,
            "stream": f"/helix/api/v1/jobs/{job_id}/stream",
        }

    method = _method_for(scoped, body.product_id)
    outcome = method.compile(
        scoped,
        lake_id=lake_id,
        product_id=body.product_id,
        connection_ids=connection_ids,
        actor=actor,
        job_id=job_id,
    )
    return {**started, **outcome.as_dict(), "state": outcome.detail.get("state", "done")}


def _run_detached(
    *,
    org_id: uuid.UUID,
    user_id: uuid.UUID | None,
    job_id: uuid.UUID,
    lake_id: uuid.UUID,
    product_id: uuid.UUID | None,
    connection_ids: list[uuid.UUID],
    method_key: str,
) -> None:
    """Run a compile outside the request that asked for it.

    Failures are written to the job's own event stream rather than raised into a
    background worker nobody is watching: a run that dies silently leaves the
    screen narrating a job that stopped, with no reason on it.
    """
    from .. import ledger  # noqa: PLC0415
    from ..autopilot import runner  # noqa: PLC0415
    from ..compile import get_method  # noqa: PLC0415
    from ..db.session import Principal, unit_of_work  # noqa: PLC0415

    # The JOB form of the session, not the request form. It re-establishes
    # tenant context per unit of work, which is exactly what a compile needs —
    # a pooled connection handed back between units carries none into the next.
    # `scope_paths` empty: a detached run inherits the job's own scope from the
    # job row it executes, and inventing a scope here would widen what the run
    # can see beyond what the person who started it could.
    principal = Principal(user_id=user_id, org_id=org_id)
    try:
        with unit_of_work(principal) as scoped:
            # Through the METHOD, so a detached run renders the representation
            # the product chose. Calling the runner directly here would make
            # `detach=true` silently mean `pg_edges` -- and detach is what the
            # UI uses, so every real compile would ignore the picker.
            get_method(method_key).compile(
                scoped,
                lake_id=lake_id,
                product_id=product_id,
                connection_ids=connection_ids,
                actor=ledger.Actor.user(user_id) if user_id else ledger.Actor.process("compile"),
                job_id=job_id,
            )
    except Exception as exc:  # noqa: BLE001
        try:
            with unit_of_work(principal) as scoped:
                runner.emit_failure(scoped, job_id=job_id, message=str(exc)[:400])
        except Exception:  # noqa: BLE001, S110
            # Nothing further can be done from here; the job row keeps its last
            # state and the stream ends, which the client renders as a stall.
            pass


@router.post("/jobs/{job_id}:resume", dependencies=[Depends(requires("compile.run"))])
def resume_compile(
    job_id: uuid.UUID,
    background: BackgroundTasks,
    scoped: TenantSession = Depends(get_scoped),
) -> dict[str, Any]:
    """Continue past a mediation checkpoint. **Refuses while anything is open.**

    For a BUILD job this also restarts the stages that come after the compile.
    Without that, a build paused at MEDIATE was never finishable: this route
    settles the questions, finishes the spine and renders the artifact, but
    SYNTHESIZE and INDEX belong to the build executor, so the job stayed in
    `running` forever and the product shipped with committed concepts and no
    ontology, glossary, metrics, rules or embeddings — and reported no error.
    """
    from .. import ledger
    from ..autopilot import runner

    result = runner.resume(
        scoped,
        job_id=job_id,
        actor=ledger.Actor(actor_type="user", actor_id=str(scoped.principal.user_id)),
    )

    # RENDER THE ARTIFACT. `runner.resume` re-enters the RUNNER, which finishes
    # the spine and commits concepts — it never re-enters the compilation
    # METHOD, so a method with its own store (a bundle, a named graph) was
    # skipped entirely. A compile that paused at MEDIATE therefore completed
    # with a full set of concepts in Postgres and NO projection, and the
    # product's Graph tab stayed empty forever with nothing pointing at why.
    #
    # Rendering here, after the run reports completed, is the seam: the
    # questions are settled by definition (resume refuses otherwise), so the
    # no-render-over-open-questions invariant still holds.
    if str(result.get("state")) in ("completed", "done"):
        job = _one(
            scoped,
            "SELECT lake_id, product_id FROM helix_jobs WHERE id = :j",
            j=job_id,
        )
        if job is not None:
            method = _method_for(scoped, job.product_id)
            # THE DOOR THE MEDIATE FIX OPENS, closed in the same change.
            #
            # `runner.resume` gates on the EXACT layer, which is right for a
            # write. But this render mints an artifact that INHERITS the shared
            # layer, so a Product B resume can now legitimately pass its own
            # gate while a lake-shared merge is still unsettled — and then ship
            # a bundle containing it. Before the gate was narrowed, resume's
            # lake-wide count covered this by accident.
            #
            # Skip rather than raise: the compile genuinely completed and the
            # concepts are committed. Failing the resume here would report a
            # successful run as failed.
            blocking = _open_questions(
                scoped, lake_id=job.lake_id, product_id=job.product_id
            )
            if blocking:
                result["rendered"] = None
                result["render_error"] = (
                    f"The concepts are committed, but no {method.label} artifact "
                    f"was written: {blocking} identity question(s) remain open on "
                    f"the shared lake layer this scope inherits. Settle them on "
                    f"Atlas → Conflicts, then render again."
                )
                return result
            try:
                outcome = method.render(
                    scoped, lake_id=job.lake_id, product_id=job.product_id,
                    job_id=job_id,
                )
                result["rendered"] = outcome.as_dict()
                _continue_build_after_compile(scoped, background, job_id)
            except Exception as exc:  # noqa: BLE001
                # Roll back FIRST. If the render died at the DB layer the
                # transaction is poisoned, and the commit this request makes on
                # the way out would raise PendingRollbackError — turning a
                # gracefully-reported render failure into a 500 on a resume
                # whose compile genuinely completed.
                scoped.session.rollback()
                # The meaning IS committed; only the projection failed. Say so
                # rather than reporting the resume itself as failed.
                result["rendered"] = None
                result["render_error"] = (
                    f"The concepts are committed, but the {method.label} "
                    f"projection could not be written: {type(exc).__name__}: "
                    f"{exc}"[:400]
                )
    return result


def _continue_build_after_compile(
    scoped: TenantSession, background: BackgroundTasks, job_id: uuid.UUID
) -> None:
    """Hand a resumed BUILD back to its executor, at the stage after COMPILE.

    Only for `kind = 'build'`: a bare compile job has no stages around it and
    re-entering the executor for one would run SYNTHESIZE against a scope that
    never asked for it.

    The job is put back to `running` here rather than inside the executor,
    because `resume` left it `completed` from the runner's point of view and the
    build is demonstrably not complete — a status that says done while two
    stages are outstanding is the thing this whole fix is about.
    """
    from ..build import run_build  # noqa: PLC0415

    row = _one(
        scoped,
        "SELECT kind, org_id, acting_user_id FROM helix_jobs WHERE id = :j",
        j=job_id,
    )
    if row is None or row.kind != "build":
        return

    scoped.session.execute(
        sqltext(
            "UPDATE helix_jobs SET state = 'running', phase = 'COMPILE' "
            " WHERE id = :j"
        ),
        {"j": job_id},
    )
    background.add_task(
        run_build,
        org_id=row.org_id,
        user_id=row.acting_user_id,
        job_id=job_id,
        start_after="COMPILE",
    )


def _open_questions(
    scoped: TenantSession,
    *,
    lake_id: uuid.UUID,
    product_id: uuid.UUID | None,
) -> int:
    """Identity questions that would poison an ARTIFACT built for this scope.

    **The OVERLAY predicate, and deliberately not the exact-layer one the
    MEDIATE gate uses.** The two look interchangeable and are not:

    * `runner._finish_after_mediate` guards a *write*, and must cover exactly
      the set UNIFY consumes — `product_id IS NOT DISTINCT FROM :p`.
    * This guards an *artifact*, and a product's bundle embeds BOTH layers
      (`method_okf._render` selects `c.product_id IS NULL OR c.product_id = :p`
      for concepts and the same for edges). So an unsettled merge on the shared
      layer is inherited into the product's bundle, and that bundle leaves the
      building.

    Substituting `IS NOT DISTINCT FROM` here would ship a bundle whose
    inherited shared concepts sit under a merge nobody approved — the precise
    leak this guard exists to prevent. With `product_id` None the
    `= :p` branch is UNKNOWN for every row and the predicate collapses to
    `product_id IS NULL`, which is the correct set for a lake bundle.
    """
    return scoped.session.execute(
        sqltext(
            "SELECT count(*) FROM helix_graph_proposals "
            "WHERE lake_id = :l "
            "  AND (product_id IS NULL OR product_id = :p) "
            "  AND state = 'proposed'"
        ),
        {"l": lake_id, "p": product_id},
    ).scalar_one()


@router.post("/lakes/{lake_id}/compile:render", dependencies=[Depends(requires("compile.run"))])
def render_projection(
    lake_id: uuid.UUID,
    product_id: uuid.UUID | None = None,
    scoped: TenantSession = Depends(get_scoped),
) -> dict[str, Any]:
    """Re-serialise this scope's projection from the concepts already stored.

    **Recovery without a re-compile.** Rendering reads committed concepts and
    writes the method's artifact — no source reads, no spine, no model calls.
    That matters because the alternative for a product whose projection is
    missing or stale was re-reading every source and re-converting every
    document, minutes of work to re-serialise data already sitting in Postgres.

    Refuses while identity questions are open, mirroring `compile` — a bundle
    or a named graph built over unsettled merges asserts things nobody
    approved, and unlike the in-database graph, those artifacts leave the
    building.
    """
    open_questions = _open_questions(scoped, lake_id=lake_id, product_id=product_id)
    if open_questions:
        from ..errors import invalid_action  # noqa: PLC0415

        # Names the layer. It used to say "open on this lake" unconditionally,
        # which sent a product operator to the lake queue to settle questions
        # that were not the ones blocking them.
        where = "this Context Product or the shared lake layer it inherits" \
            if product_id else "the shared lake layer"
        raise invalid_action(
            message=(
                f"{open_questions} identity question(s) are still open on "
                f"{where}, so nothing was rendered."
            ),
            remediation=(
                "Settle them on the Atlas → Conflicts face (or at the MEDIATE "
                "checkpoint), then render again."
            ),
        )

    method = _method_for(scoped, product_id)
    outcome = method.render(scoped, lake_id=lake_id, product_id=product_id)
    return {
        **outcome.as_dict(),
        "note": (
            f"Re-serialised from the concepts already committed — no sources "
            f"were read. The {method.label} projection is now current."
        ),
    }


@router.get("/lakes/{lake_id}/compile/latest")
def latest_compile(
    lake_id: uuid.UUID,
    product_id: uuid.UUID | None = None,
    include_finished: bool = False,
    scoped: TenantSession = Depends(get_scoped),
) -> dict[str, Any]:
    """The most recent compile for this scope, so a cold page load restores it.

    Without this, a run existed only in the browser session that started it:
    switch tabs and the banner, the narration and the decide cards vanished.

    `include_finished` exists because the live-only filter made the restore a
    no-op for exactly the case a user hits most — a compile that finished.
    They came back to the tab and were told nothing had been composed, over a
    completed run. There is no other route that can find the job once its id
    leaves React state, so this is the only way back to it.

    **`product_id` is now honoured.** It was accepted and silently discarded,
    which was harmless only while the state filter hid most rows: widening the
    filter without this would restore a LAKE-scoped compile into a product's
    Compose tab and narrate it as the product's own run.
    """
    states = (
        ""
        if include_finished
        else "AND state IN ('running', 'blocked', 'queued', 'leased')"
    )
    row = _one(
        scoped,
        f"""
        SELECT id, state, phase, checkpoint_id, blocked_reason, last_event_seq,
               started_at, finished_at, run_id
          FROM helix_jobs
         WHERE lake_id = :l AND kind = 'compile'
           AND product_id IS NOT DISTINCT FROM :p
           {states}
         ORDER BY created_at DESC
         LIMIT 1
        """,
        l=lake_id,
        p=product_id,
    )
    if row is None:
        return {"job": None}
    return {
        "job": {
            "id": str(row.id),
            "job_id": str(row.id),
            "run_id": str(row.run_id) if row.run_id else str(row.id),
            "state": row.state,
            "phase": row.phase,
            "checkpoint_id": str(row.checkpoint_id) if row.checkpoint_id else None,
            "blocked_reason": row.blocked_reason,
            "last_event_seq": row.last_event_seq,
            "finished_at": row.finished_at.isoformat() if row.finished_at else None,
            #: Whether an SSE subscription would ever emit. A terminal job must
            #: not be streamed — the client opens a connection that hangs.
            "live": row.state in ("running", "blocked", "queued", "leased"),
        }
    }


@router.get("/jobs/{job_id}/events")
def job_events(
    job_id: uuid.UUID, after_seq: int = 0, scoped: TenantSession = Depends(get_scoped)
) -> dict[str, Any]:
    """The persisted narration, replayable from any sequence number."""
    from ..autopilot import runner

    job = _one(
        scoped,
        "SELECT id, state, phase, checkpoint_id, blocked_reason, last_event_seq, "
        "started_at, finished_at FROM helix_jobs WHERE id = :j",
        j=job_id,
    )
    if job is None:
        raise not_found(message="No such run.")

    return {
        "job": {
            "id": str(job.id),
            "state": job.state,
            "phase": job.phase,
            "checkpoint_id": str(job.checkpoint_id) if job.checkpoint_id else None,
            "blocked_reason": job.blocked_reason,
            "last_event_seq": job.last_event_seq,
            "started_at": job.started_at.isoformat() if job.started_at else None,
            "finished_at": job.finished_at.isoformat() if job.finished_at else None,
        },
        "events": runner.events_since(scoped, job_id=job_id, after_seq=after_seq),
    }


@router.get("/jobs/{job_id}/stream")
def job_stream(
    job_id: uuid.UUID,
    request: Request,
    last_event_id: str | None = Header(default=None, alias="Last-Event-ID"),
    scoped: TenantSession = Depends(get_scoped),
):
    """SSE narration.

    `X-Accel-Buffering: no` is not optional: behind an nginx front door the
    default buffers the whole response, so the stream arrives at the end all at
    once — which reads to a user as a hung page rather than a running job.
    """
    from fastapi.responses import StreamingResponse

    from ..autopilot import runner

    after = 0
    raw = last_event_id or request.query_params.get("last_event_id")
    if raw and str(raw).isdigit():
        after = int(raw)

    return StreamingResponse(
        runner.sse_stream(scoped, job_id=job_id, after_seq=after),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
            "Connection": "keep-alive",
        },
    )


# --------------------------------------------------------------------------- #
#  Mediation lives in `reconcile_routes.py`
# --------------------------------------------------------------------------- #
#
# It used to live here as a second implementation, and the two drifted exactly
# the way two writers of one rule always do:
#
# * it accepted only `map | keep_distinct | park`, so four of the seven
#   decisions the database permits were unreachable from the API;
# * it wrote `state = 'accepted'`, which the CHECK constraint does not admit —
#   every `map` decision through this route would have failed on a constraint
#   violation;
# * it UPDATEd the proposal directly instead of calling `reconcile.decide()`,
#   so no `helix_reconciliation_decisions` row was written, no ledger entry was
#   made, and approving a system-of-record ruling registered no drift check.
#
# One decision path, in `app/graph/reconcile.py`, with one door in front of it.
