"""The autonomous refresh — one run, three layers, one human decision.

`product.plan()` decides WHAT should run. This runs it, in the order the layers
depend on each other, and stops in front of the one decision a person has to
make.

**What the gate actually gates.** The served bundle is the highest
`helix_okf_bundles.generation`, and the build's COMPILE stage renders it, so by
the time a refresh has finished doing its work a new generation exists. The run
therefore records the generation it STARTED against, stops at
`awaiting_approval`, and shows the reviewer both numbers. Approving confirms the
swap. Rejecting deletes the generations this run produced, which restores the
previous bundle as the served one — the product answers exactly as it did before
the run, from the same bytes.

Rejecting does NOT un-write the concepts. It cannot: the model is bitemporal,
every write is a supersede-and-insert, and deleting revisions to simulate an
undo would destroy the audit trail that makes the model defensible in the first
place. So a rejected run leaves the refreshed model RECORDED and UNSERVED, which
is the honest outcome and is what the review screen says. The next run sees the
same changes again, because the watermark only advances on a run that reached a
terminal state it can stand behind.

**No version is cut.** `helix_product_versions` is a freeze — a promise a
consumer can pin to. A refresh is the same version with newer content
underneath, which is precisely why it is allowed to happen on a timer. Nothing
in this file writes that table.

**Failure is loud and the watermark does not move.** A stage that fails leaves
the run `failed` with the error on the row, and `watermark_for` ignores it, so
the changes it did not answer are still pending on the next pass. The
alternative — advancing the watermark on a partial run — loses changes
permanently and reports success while doing it.
"""
from __future__ import annotations

import logging
import uuid
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import text as sqltext

from . import product as pulse_product

log = logging.getLogger(__name__)

#: The states in which a run OCCUPIES ITS PRODUCT'S SLOT.
#:
#: This is not a preference, it is a mirror: the database enforces single flight
#: through the partial unique index `uq_helix_pulse_runs_single_flight`, whose
#: predicate is exactly this set. Anything that asks "is a refresh already in
#: flight?" must ask it the same way, or it will decide a product is free, try
#: to start one, and be refused by the index -- which is not a graceful no, it
#: is an aborted transaction.
#:
#: `blocked` BELONGS HERE, and its absence from a second hand-written copy of
#: this list is the bug this constant exists to prevent. A blocked run is
#: waiting on a person, deliberately holding its place so nothing laps it and
#: asks the same questions again; it is in flight in every sense that matters.
#:
#: Kept in step by `tests/pulse/test_single_flight_states_match_the_index.py`,
#: which compares this tuple against the live index predicate.
IN_FLIGHT_STATES: tuple[str, ...] = (
    "detecting", "planning", "running", "blocked", "awaiting_approval", "applying",
)


class StageTooEarly(RuntimeError):
    """The product has not reached the stage its policy refreshes from.

    A distinct type so the API can turn it into a typed 4xx with the two stages
    named, rather than a 500 that reads like a defect.
    """

#: Stages, in the order a refresh must execute them. Meaning reads the technical
#: layer and context binds to both, so any other order binds the new context to
#: the model it is about to replace.
_ORDER = (
    pulse_product.STAGE_TECHNICAL_FULL,
    pulse_product.STAGE_TECHNICAL_INDEX,
    pulse_product.STAGE_MEANING,
    pulse_product.STAGE_CONTEXT,
    pulse_product.STAGE_PUBLISH,
    # The graph vocabulary. One product plans from one of the two sets, never
    # from both, so these never interleave with the five above -- but they are
    # in the SAME tuple because `_ORDER.index()` is how a plan is sorted, and a
    # stage missing from it raises `ValueError` in the middle of a run.
    #
    # Schema before records, for the reason the whole file is ordered: the
    # records stage links each extracted record to its entity TYPE, so the type
    # must already be there. Prune last, so a re-projection cannot resurrect a
    # node the prune is about to remove.
    pulse_product.STAGE_GRAPH_SCHEMA,
    pulse_product.STAGE_GRAPH_RECORDS,
    pulse_product.STAGE_GRAPH_PRUNE,
)

#: Pulse's graph stage keys, mapped onto the delta's own three names. Two
#: vocabularies because they answer to different owners -- `graph_delta` is
#: callable without Pulse and must not carry Pulse's naming -- and one mapping
#: because a translation table is the thing that keeps them from drifting.
_GRAPH_STAGES = {
    pulse_product.STAGE_GRAPH_SCHEMA: "schema",
    pulse_product.STAGE_GRAPH_RECORDS: "records",
    pulse_product.STAGE_GRAPH_PRUNE: "prune",
}


# --------------------------------------------------------------------------- #
#  Run lifecycle
# --------------------------------------------------------------------------- #

def _ledger_actor(user_id: uuid.UUID | None):
    """Who the ledger records for this act.

    TWO ACTOR FORMS, and confusing them is a 500 three stages in. Columns like
    `decided_by` and `acting_user_id` take a bare UUID; anything that writes a
    concept, an edge or a ledger row takes a `ledger.Actor`, which carries the
    kind of actor as well as its id.

    A scheduled run has no user, and `Actor.process` is the honest answer —
    better than borrowing whoever last edited the policy, which would attribute
    an unattended act to a person who was asleep.
    """
    from .. import ledger  # noqa: PLC0415

    return ledger.Actor.user(user_id) if user_id else ledger.Actor.process("pulse")


class StageFailed(RuntimeError):
    """A stage this run drove did not finish, and said so on its job row."""


class StageBlocked(RuntimeError):
    """A stage is waiting on a person, and the run is fine.

    A rebuild that finds new cross-source overlap stops at MEDIATE to ask
    whether two columns name the same identity — whether `employees.employee_no`
    and `payslips.staff_ref` are one person. That is a judgement, it is the
    whole point of MEDIATE, and a schedule has nobody standing there to answer.

    Distinct from `StageFailed` because `failed` reads as a defect: it sends the
    reader to a log and offers nothing to do. This run is working correctly and
    is waiting on nine answers, and the difference is the difference between
    "something is broken" and "you are needed".
    """

    def __init__(self, message: str, *, checkpoint_id=None, unresolved: int = 0):
        super().__init__(message)
        self.checkpoint_id = checkpoint_id
        self.unresolved = unresolved


def _require_completed(principal, *, job_id: uuid.UUID, stage: str) -> None:
    """Read the child job's OUTCOME. Returning is not the same as succeeding.

    `run_build` and `run_synthesis` report failure by WRITING THE JOB ROW —
    `state = 'failed'`, with the error and a `blocked_reason` — and then
    returning normally. They are written that way because their real caller is a
    worker that already owns the row.

    Pulse drives them directly, so `except Exception` catches nothing and a
    build that died at PLAN is indistinguishable from one that rebuilt the
    estate. That is exactly what happened: a refresh over a genuine schema
    change narrated

        stage_start  technical:rebuild
        stage_done   technical:rebuild
        awaiting_approval

    while the job row said `failed — autopilot.plan.empty`, no concept was
    written, and the reviewer was asked to approve a rebuild that had not
    happened.

    `blocked` is a failure HERE even though it is not one for a human-driven
    build. A build pauses at MEDIATE to ask somebody an identity question, and a
    scheduled refresh has nobody to ask — so it must stop and say so rather than
    stand at a gate nobody is watching.
    """
    from ..db.session import unit_of_work  # noqa: PLC0415

    with unit_of_work(principal) as scoped:
        row = scoped.session.execute(
            sqltext(
                "SELECT state, phase, error, blocked_reason "
                "  FROM helix_jobs WHERE id = :j"
            ),
            {"j": job_id},
        ).mappings().first()

    if row is None:
        raise StageFailed(f"{stage}: its job row vanished")
    if row["state"] == "completed":
        return

    if row["state"] == "blocked":
        with unit_of_work(principal) as scoped:
            checkpoint = scoped.session.execute(
                sqltext(
                    "SELECT id, unresolved_count FROM helix_mediation_checkpoints "
                    " WHERE execution_job_id = :j AND state = 'open' "
                    " ORDER BY opened_at DESC LIMIT 1"
                ),
                {"j": job_id},
            ).mappings().first()
        raise StageBlocked(
            row["blocked_reason"] or f"{stage} is waiting at {row['phase']}",
            checkpoint_id=checkpoint["id"] if checkpoint else None,
            unresolved=int(checkpoint["unresolved_count"]) if checkpoint else 0,
        )

    detail = (row["error"] or row["blocked_reason"]
              or f"ended {row['state']} at {row['phase']}")
    raise StageFailed(f"{stage}: {detail}")


def start_run(scoped, *, lake_id: uuid.UUID, product_id: uuid.UUID,
              trigger: str, actor: uuid.UUID | None) -> uuid.UUID:
    """Create the run row and the job that will drive it.

    The row is created HERE, on the caller's thread, so the API can hand back an
    id that already exists. A row created on the worker is one the very next
    poll can fail to find, which a client experiences as the run vanishing.
    """
    from ..jobs import dispatch  # noqa: PLC0415

    # THE STAGE GATE, ENFORCED HERE AND NOT ONLY STORED.
    #
    # `min_stage` existed as a column, an API field and a default, and nothing
    # read it — so a policy that said "only once this is in UAT" refreshed a
    # draft on the first tick. A setting that is saved, displayed and ignored is
    # worse than one that does not exist: somebody relies on it.
    #
    # Refused by name rather than skipped quietly, because a refresh that
    # declines to run has to say why or it looks like one that found nothing.
    policy = pulse_product.policy_for(scoped, product_id=product_id)
    if policy:
        minimum = policy.get("min_stage") or "draft"
        current = pulse_product.stage_of(scoped, product_id=product_id)
        if not pulse_product.stage_permits(current=current, minimum=minimum):
            raise StageTooEarly(
                f"This product is at {current!r} and its Pulse policy only runs "
                f"from {minimum!r}."
            )

    generation = scoped.session.execute(
        sqltext(
            "SELECT coalesce(max(generation), 0) FROM helix_okf_bundles "
            " WHERE product_id = :p"
        ),
        {"p": product_id},
    ).scalar() or 0

    run_id = scoped.session.execute(
        sqltext(
            """
            INSERT INTO helix_pulse_runs
                (org_id, lake_id, product_id, state, trigger,
                 generation_before, requested_by)
            VALUES (helix_current_org(), :lake, :p, 'detecting', :t, :gen, :by)
            RETURNING id
            """
        ),
        {"lake": lake_id, "p": product_id, "t": trigger,
         "gen": generation, "by": actor},
    ).scalar()

    job_id = scoped.session.execute(
        sqltext(
            """
            INSERT INTO helix_jobs
                (org_id, kind, state, lake_id, product_id, phase,
                 last_event_seq, acting_user_id, payload, data_class)
            VALUES (helix_current_org(), 'pulse_refresh', 'queued', :lake, :p,
                    'DETECT', 0, :by, CAST(:payload AS jsonb),
                    'operational_metadata')
            RETURNING id
            """
        ),
        {"lake": lake_id, "p": product_id, "by": actor,
         "payload": pulse_product._json({"pulse_run_id": str(run_id)})},
    ).scalar()

    # Same transaction as the job row — a dispatch row for a job that rolled
    # back is a worker claiming work that does not exist.
    dispatch.enqueue(
        scoped.session, job_id=job_id, org_id=scoped.org_id,
        kind="pulse_refresh", priority=120,
    )
    _narrate(scoped, run_id, "queued", {"job_id": str(job_id), "trigger": trigger})
    log.info("pulse: run %s queued for product %s (%s)", run_id, product_id, trigger)
    return run_id


def _narrate(scoped, run_id: uuid.UUID, phase: str, payload: dict[str, Any]) -> None:
    """Append one line to the run's account of itself.

    Appended in SQL rather than read-modify-written in Python: the API can
    approve a run while the worker is still narrating it, and a read-modify-write
    would drop whichever line lost the race.
    """
    scoped.session.execute(
        sqltext(
            """
            UPDATE helix_pulse_runs
               SET narration = narration || CAST(:line AS jsonb),
                   updated_at = now()
             WHERE id = :r
            """
        ),
        {"r": run_id, "line": pulse_product._json([{
            "phase": phase,
            "at": datetime.now(timezone.utc).isoformat(),
            **payload,
        }])},
    )


def _recover_for_narration(scoped) -> None:
    """Make the session usable again so a failure can be WRITTEN DOWN.

    Every best-effort step below narrates its own failure. That narration is a
    SQL UPDATE, so when the step failed for a database reason the session is
    already aborted and the handler fails too -- the original exception is
    replaced by `InFailedSqlTransaction`, it escapes `apply_run`, and the run is
    left at `applying` for ever with an empty `error` and no narration saying
    why. Every diagnosis then starts from "it is stuck" instead of from the
    cause. Observed on `New HR bot`, run eb451112.

    Rollback clears the aborted state; `renew_context` puts the tenant GUC back,
    because it is transaction-local and the rollback just discarded it. Both are
    no-ops worth paying for on the paths where nothing was wrong.
    """
    try:
        scoped.session.rollback()
        scoped.renew_context()
    except Exception:  # noqa: BLE001, S110 - narration is best-effort by design
        pass


def _set_state(scoped, run_id: uuid.UUID, state: str, **fields: Any) -> None:
    sets = ["state = :s", "updated_at = now()"]
    params: dict[str, Any] = {"r": run_id, "s": state}
    for key, value in fields.items():
        if key in ("detected", "plan", "skipped", "job_ids"):
            sets.append(f"{key} = CAST(:{key} AS jsonb)")
            params[key] = pulse_product._json(value)
        else:
            sets.append(f"{key} = :{key}")
            params[key] = value
    if state in ("complete", "failed", "no_changes", "rejected", "cancelled"):
        sets.append("finished_at = now()")
    scoped.session.execute(
        sqltext(f"UPDATE helix_pulse_runs SET {', '.join(sets)} WHERE id = :r"),
        params,
    )


def run_row(scoped, run_id: uuid.UUID) -> dict[str, Any] | None:
    row = scoped.session.execute(
        sqltext("SELECT * FROM helix_pulse_runs WHERE id = :r"), {"r": run_id},
    ).mappings().first()
    return dict(row) if row else None


# --------------------------------------------------------------------------- #
#  The worker handler
# --------------------------------------------------------------------------- #

def run_pulse_refresh(*, org_id: uuid.UUID, user_id: uuid.UUID | None,
                      job_id: uuid.UUID) -> None:
    """Drive one refresh to a terminal state, or to the human gate.

    Same signature as `run_build` and `run_synthesis` — one shape for every job
    kind is what keeps the worker's handler table a table rather than a branch.
    """
    from ..db.session import Principal, unit_of_work  # noqa: PLC0415

    principal = Principal(user_id=user_id, org_id=org_id)

    with unit_of_work(principal) as scoped:
        job = scoped.session.execute(
            sqltext("SELECT lake_id, product_id, payload FROM helix_jobs WHERE id = :j"),
            {"j": job_id},
        ).mappings().first()
        if job is None:
            raise RuntimeError(f"pulse_refresh job {job_id} has no row")
        lake_id = job["lake_id"]
        product_id = job["product_id"]
        payload = job["payload"] or {}
        run_id = uuid.UUID(str(payload.get("pulse_run_id")))
        resuming = bool(payload.get("resume_blocked_build"))

        # A RETRY OF DEAD WORK STOPS HERE.
        #
        # The dispatcher retries a failed job up to `max_attempts`. If the run
        # it belongs to has already reached a terminal state — because a person
        # rejected it, or because a later run superseded it — then re-entering
        # is not a second chance, it is a second run: it re-detects, re-plans,
        # and collides with whatever is legitimately in flight on
        # `uq_helix_pulse_runs_single_flight`. Three retries produced three
        # UniqueViolations in the worker log over a product that was behaving
        # correctly.
        state_now = scoped.session.execute(
            sqltext("SELECT state FROM helix_pulse_runs WHERE id = :r"),
            {"r": run_id},
        ).scalar()
        if state_now in ("complete", "failed", "no_changes", "rejected",
                         "cancelled"):
            log.info("pulse: job for run %s is a retry of a %s run; stopping",
                     run_id, state_now)
            return

    # ---- carry the blocked build on, before anything else ------------------
    #
    # `autopilot.runner.resume` re-enters that job at MEDIATE: it re-checks the
    # proposals, resolves the checkpoint, and skips EXTRACT and RECONCILE, which
    # already ran and persisted. Starting a fresh build instead would re-extract,
    # raise the same questions against new concept ids, and block again.
    if resuming:
        with unit_of_work(principal) as scoped:
            blocked_build = scoped.session.execute(
                sqltext(
                    """
                    SELECT id FROM helix_jobs
                     WHERE kind = 'build' AND product_id = :p
                       AND state = 'blocked'
                     ORDER BY created_at DESC LIMIT 1
                    """
                ),
                {"p": product_id},
            ).scalar()
            if blocked_build is not None:
                from ..autopilot import runner  # noqa: PLC0415

                _narrate(scoped, run_id, "resuming_build",
                         {"job_id": str(blocked_build)})
                scoped.session.commit()
                scoped.renew_context()
                try:
                    runner.resume(scoped, job_id=blocked_build,
                                  actor=_ledger_actor(user_id))
                    scoped.session.commit()
                    scoped.renew_context()
                except Exception as exc:  # noqa: BLE001
                    _set_state(scoped, run_id, "failed",
                               error=f"resuming the build: {exc}"[:500])
                    _narrate(scoped, run_id, "failed", {"why": str(exc)[:300]})
                    scoped.session.commit()
                    scoped.renew_context()
                    raise
                _require_completed(principal, job_id=blocked_build,
                                   stage="technical:rebuild")
                with unit_of_work(principal) as done:
                    _narrate(done, run_id, "stage_done",
                             {"stage": pulse_product.STAGE_TECHNICAL_FULL})
                    done.session.commit()
                    done.renew_context()

    # ---- detect ------------------------------------------------------------
    with unit_of_work(principal) as scoped:
        from ..api.product_routes import scope_connection_ids  # noqa: PLC0415

        policy = pulse_product.policy_for(scoped, product_id=product_id) \
            or pulse_product.default_policy(lake_id, product_id)
        try:
            connection_ids = scope_connection_ids(
                scoped, lake_id=lake_id, product_id=product_id
            )
        except Exception as exc:  # noqa: BLE001
            # `scope_connection_ids` REFUSES rather than returning an empty
            # list, on purpose. A refresh over zero sources would succeed and
            # produce nothing, which looks exactly like a pass.
            _set_state(scoped, run_id, "failed", error=str(exc)[:500])
            _narrate(scoped, run_id, "failed", {"why": str(exc)[:300]})
            scoped.session.commit()
            scoped.renew_context()
            raise

        # LOOK AT THE SOURCES BEFORE ASKING WHAT CHANGED.
        #
        # `detect` reads `helix_change_events`, and that table is written by
        # capture — which runs on the tier's own cadence. A T4 source is polled
        # in minutes to hours, so without this a steward who adds a column and
        # presses Refresh now is told nothing changed, confidently, about a
        # source that plainly did.
        from . import sweep as pulse_sweep  # noqa: PLC0415

        captured = pulse_sweep.capture_sources(scoped, connection_ids=connection_ids)
        _narrate(scoped, run_id, "captured", {
            "sources_read": captured["checked"],
            "schema_events": captured["events"],
            "row_events": captured["row_events"],
            "unreadable": len(captured["failed"]),
        })

        since = pulse_product.watermark_for(scoped, product_id=product_id)
        detected = pulse_product.detect(
            scoped, lake_id=lake_id, product_id=product_id,
            connection_ids=connection_ids, since=since,
        )
        # THE METHOD DECIDES THE VOCABULARY. Read here rather than assumed,
        # because a graph product planned with OKF stages does not fail -- it
        # runs a bundle rebuild, reports success, and leaves the graph exactly
        # as stale as it found it, which is the worst available outcome.
        method = pulse_product.method_for(scoped, product_id=product_id)
        chosen, skipped = pulse_product.plan(
            detected, policy.get("scopes") or {}, method=method,
        )

        # UNREADABLE SOURCES TRAVEL WITH THE FINDINGS. A refresh that could not
        # reach one of three databases and reports "no changes" is telling the
        # reviewer the estate is quiet when a third of it is simply unheard.
        detected["unreadable_sources"] = captured["failed"]
        _set_state(
            scoped, run_id, "planning",
            detected=detected, plan=chosen, skipped=skipped,
            watermark=datetime.fromisoformat(detected["watermark"]),
        )
        _narrate(scoped, run_id, "detected", {
            "structural": detected["counts"]["structural"],
            "row_level": detected["counts"]["row_level"],
            "documents": detected["counts"]["documents"],
            "unpublished_context": detected["counts"].get("unpublished_context", 0),
            "sources": len(connection_ids),
        })
        _narrate(scoped, run_id, "planned", {
            "will_run": [s["stage"] for s in chosen],
            "skipped": [s["stage"] for s in skipped],
        })

        if not chosen:
            # THE COMMON CASE, AND IT MUST BE CHEAP. One detection query, no
            # model calls, no compile. The watermark advances because the run
            # legitimately answered everything it saw: nothing.
            if captured["failed"]:
                # NOT `no_changes`. That state advances the watermark, and
                # advancing it past a source nobody could read loses whatever
                # moved in it permanently — reported as success.
                _set_state(
                    scoped, run_id, "failed", watermark=None,
                    error=f"{len(captured['failed'])} source(s) could not be read",
                )
                _narrate(scoped, run_id, "failed", {
                    "why": "a source could not be read, so 'nothing changed' "
                           "is not something this run can claim",
                    "unreadable": [f["connection_id"] for f in captured["failed"]],
                })
                scoped.session.commit()
                scoped.renew_context()
                return

            _set_state(scoped, run_id, "no_changes")
            _narrate(scoped, run_id, "no_changes", {
                "why": "nothing has moved under this product since the last run",
            })
            _touch_policy(scoped, product_id=product_id, policy=policy)
            scoped.session.commit()
            scoped.renew_context()
            log.info("pulse: run %s found no changes", run_id)
            return

        _set_state(scoped, run_id, "running")
        scoped.session.commit()
        scoped.renew_context()

    # ---- execute -----------------------------------------------------------
    #
    # `connection_ids` was resolved in the detect block above and is needed
    # again here — the stages compile exactly the sources this product reads,
    # and a build handed none of them drafts a plan with no items.
    stages = [s for s in chosen if s["stage"] != pulse_product.STAGE_PUBLISH]
    if resuming:
        # The rebuild is the stage that blocked, and resuming it above is what
        # finished it. Running it again would be a second build over work
        # already committed — and the single-flight index would refuse it.
        stages = [s for s in stages
                  if s["stage"] != pulse_product.STAGE_TECHNICAL_FULL]
    ordered = sorted(stages, key=lambda s: _ORDER.index(s["stage"]))
    child_jobs: list[str] = []

    for step in ordered:
        stage = step["stage"]
        try:
            produced = _execute(
                principal, stage,
                org_id=org_id, user_id=user_id,
                lake_id=lake_id, product_id=product_id, run_id=run_id,
                connection_ids=connection_ids,
            )
            child_jobs.extend(produced)
        except StageBlocked as blocked:
            # NOT A FAILURE. The run is correct and is waiting on a person, so
            # it keeps its place: `blocked` is in the single-flight index, so
            # nothing laps it and asks the same questions again, and it is not
            # in `watermark_for`, so the changes it saw stay pending until they
            # are actually answered.
            with unit_of_work(principal) as scoped:
                _set_state(
                    scoped, run_id, "blocked", job_ids=child_jobs,
                    checkpoint_id=blocked.checkpoint_id,
                    blocked_on=blocked.unresolved,
                    error=str(blocked)[:500],
                )
                _narrate(scoped, run_id, "blocked", {
                    "stage": stage,
                    "unresolved": blocked.unresolved,
                    "why": str(blocked)[:300],
                    "next": "answer them in Atlas, then resume this refresh",
                })
                scoped.session.commit()
                scoped.renew_context()
            log.info("pulse: run %s blocked at %s on %s question(s)",
                     run_id, stage, blocked.unresolved)
            return

        except Exception as exc:  # noqa: BLE001
            # NAMED AND TERMINAL. The watermark stays where it was, so the
            # changes this run did not answer are still pending next time.
            with unit_of_work(principal) as scoped:
                _set_state(scoped, run_id, "failed",
                           error=f"{stage}: {exc}"[:500], job_ids=child_jobs)
                _narrate(scoped, run_id, "failed",
                         {"stage": stage, "why": str(exc)[:300]})
                scoped.session.commit()
                scoped.renew_context()
            log.exception("pulse: run %s failed at %s", run_id, stage)
            raise

    # ---- the gate ----------------------------------------------------------
    with unit_of_work(principal) as scoped:
        after = scoped.session.execute(
            sqltext("SELECT coalesce(max(generation), 0) FROM helix_okf_bundles "
                    " WHERE product_id = :p"),
            {"p": product_id},
        ).scalar() or 0
        policy = pulse_product.policy_for(scoped, product_id=product_id) \
            or pulse_product.default_policy(lake_id, product_id)

        # THE POLICY IS READ BEFORE THE STATE IS SET, NOT AFTER.
        #
        # This used to park EVERY run in `awaiting_approval`, raise an approval
        # request on somebody's desk, and only then ask whether approval was
        # required -- auto-applying a moment later when it was not. Two things
        # followed, and both were reported as bugs:
        #
        #   * the Pulse page polls, so a waived run visibly said "awaiting
        #     approval" and then completed on its own. A reader who looked at
        #     the wrong second was told a decision was theirs when it was not,
        #     and one who looked away and back saw it complete with no act in
        #     between.
        #   * `_raise_approval_request` put a row in My work for a decision
        #     nobody would ever make, which the auto-apply then left behind.
        #
        # A run that will not be gated must never enter the gated state. It
        # goes straight to applying, which is what it is actually doing.
        gated = bool(policy.get("require_approval", False))

        if gated:
            pending = _pending_approvals(scoped, product_id=product_id)
            _set_state(scoped, run_id, "awaiting_approval",
                       generation_after=after, job_ids=child_jobs)
            _narrate(scoped, run_id, "awaiting_approval", {
                "generation_after": after,
                "pending_artifacts": pending["artifacts"],
            })

        # RAISE IT ON SOMEBODY'S DESK, not only on the Pulse page.
        #
        # The run reached the gate and waited there. `record_decision` was
        # called only AFTER a person approved, so until they did there was no
        # row in `helix_approval_request` at all -- and My work reads that
        # table. The refresh sat in `awaiting_approval` indefinitely while the
        # person who could approve it was never told, unless they happened to
        # open the Pulse tab of that one product.
        #
        # Addressed exactly as a release is (`release_routes.submit`): the
        # approver for the scope, never the requester, and left unassigned when
        # a workspace has no admin -- the inbox shows unassigned rows to every
        # approver-tier caller rather than losing them.
            _raise_approval_request(scoped, run_id=run_id, product_id=product_id,
                                    principal=principal)
            scoped.session.commit()
            scoped.renew_context()

        # DEFAULT FALSE, matching `default_policy`. A row written before the
        # default changed, or one with the key absent, waives rather than
        # blocks -- the fallback used to be the opposite and would have kept
        # gating exactly the policies nobody had touched.
        if not gated:
            # UNATTENDED IS A CHOICE, and it is still recorded as a decision —
            # `decided_by` stays null and the trigger says who asked, so the
            # ledger can tell an approval apart from a policy that waives one.
            log.info("pulse: run %s auto-applying (approval waived)", run_id)
            apply_run(scoped, run_id=run_id, actor=None, note="approval waived by policy")
            scoped.session.commit()
            scoped.renew_context()
            return

    log.info("pulse: run %s awaiting approval", run_id)


def _execute(principal, stage: str, *, org_id: uuid.UUID, user_id: uuid.UUID | None,
             lake_id: uuid.UUID, product_id: uuid.UUID, run_id: uuid.UUID,
             connection_ids: list[uuid.UUID]) -> list[str]:
    """Run one planned stage to completion. Returns the child job ids it made.

    Each stage is driven through the SAME entry point the UI uses, not a copy of
    it. A second implementation of "build this product" is a second thing to
    keep correct, and the one that runs unattended is the one nobody watches.
    """
    from ..db.session import unit_of_work  # noqa: PLC0415

    if stage == pulse_product.STAGE_TECHNICAL_FULL:
        with unit_of_work(principal) as scoped:
            job_id = _child_job(scoped, kind="build", phase="PROFILE",
                                lake_id=lake_id, product_id=product_id,
                                actor=user_id, connection_ids=connection_ids)
            _narrate(scoped, run_id, "stage_start",
                     {"stage": stage, "job_id": str(job_id)})
            scoped.session.commit()
            scoped.renew_context()
        from ..build import run_build  # noqa: PLC0415

        run_build(org_id=org_id, user_id=user_id, job_id=job_id)
        # THE JOB ROW IS THE VERDICT, not the absence of an exception.
        _require_completed(principal, job_id=job_id, stage=stage)
        with unit_of_work(principal) as scoped:
            _narrate(scoped, run_id, "stage_done", {"stage": stage})
            scoped.session.commit()
            scoped.renew_context()
        return [str(job_id)]

    if stage == pulse_product.STAGE_TECHNICAL_INDEX:
        # THE CHEAP PATH, and the reason this module exists. Values moved, so
        # what was embedded from them is stale and nothing else is. `start_after`
        # re-enters the build's stage list at INDEX, so this is the same code
        # the full rebuild ends with and not a second embedder.
        with unit_of_work(principal) as scoped:
            job_id = _child_job(scoped, kind="build", phase="INDEX",
                                lake_id=lake_id, product_id=product_id,
                                actor=user_id, connection_ids=connection_ids)
            _narrate(scoped, run_id, "stage_start",
                     {"stage": stage, "job_id": str(job_id),
                      "note": "re-embedding only; no profile, plan or compile"})
            scoped.session.commit()
            scoped.renew_context()
        from ..build import run_build  # noqa: PLC0415

        run_build(org_id=org_id, user_id=user_id, job_id=job_id,
                  start_after="SYNTHESIZE")
        # THE JOB ROW IS THE VERDICT, not the absence of an exception.
        _require_completed(principal, job_id=job_id, stage=stage)
        with unit_of_work(principal) as scoped:
            _narrate(scoped, run_id, "stage_done", {"stage": stage})
            scoped.session.commit()
            scoped.renew_context()
        return [str(job_id)]

    if stage == pulse_product.STAGE_MEANING:
        with unit_of_work(principal) as scoped:
            job_id = _child_job(scoped, kind="synthesis", phase="SYNTHESIZE",
                                lake_id=lake_id, product_id=product_id,
                                actor=user_id, connection_ids=connection_ids)
            _narrate(scoped, run_id, "stage_start",
                     {"stage": stage, "job_id": str(job_id)})
            scoped.session.commit()
            scoped.renew_context()
        from ..build.synthesis_job import run_synthesis  # noqa: PLC0415

        run_synthesis(org_id=org_id, user_id=user_id, job_id=job_id)
        # THE JOB ROW IS THE VERDICT, not the absence of an exception.
        _require_completed(principal, job_id=job_id, stage=stage)

        # AND THEN ACCEPT WHAT IT PROPOSED, which nothing did.
        #
        # `run_synthesis` PROPOSES. It ends by writing a pack and saying so:
        #
        #     85 proposal(s) recorded as generation 3, waiting for review in Atlas.
        #     BUILD  85 proposal(s) recorded for review. Nothing was accepted.
        #
        # In the manual flow a person then presses "Accept as drafts", which
        # posts to `ontology:accept-synthesis` and writes the concepts. A Pulse
        # refresh had no such step, so a run that read a NEW DOCUMENT and
        # extracted 17 rules and 23 glossary terms from it left every one of
        # them in a pack nobody would ever open -- `context:resync` then
        # reported `concepts=0, edges=0`, the document arrived in the graph as
        # a node with no edges, and the Semantic Model page was unchanged.
        # Everything worked; nothing was kept.
        #
        # This deployment puts ONE approval in front of a person, at the
        # product, and that gate is the Pulse run itself -- which is still
        # ahead. Accepting here writes concepts as DRAFTS; it does not publish
        # them, because the served bundle is the highest generation and only
        # approval cuts a new one.
        accepted = _accept_synthesis_pack(
            principal, lake_id=lake_id, product_id=product_id,
            user_id=user_id, run_id=run_id,
        )
        with unit_of_work(principal) as scoped:
            _narrate(scoped, run_id, "stage_done", {"stage": stage, **accepted})
            scoped.session.commit()
            scoped.renew_context()
        return [str(job_id)]

    if stage == pulse_product.STAGE_CONTEXT:
        with unit_of_work(principal) as scoped:
            _narrate(scoped, run_id, "stage_start", {"stage": stage})
            from ..context import sync as context_sync  # noqa: PLC0415
            from ..graph.ontology_engine.passes import completer_for  # noqa: PLC0415

            try:
                complete = completer_for(scoped, lake_id=lake_id,
                                         product_id=product_id)
            except Exception:  # noqa: BLE001
                # The deterministic path. Sync writes concepts and edges from
                # the artifact table; the model only chooses wording and verbs,
                # so a model that is unreachable degrades the prose and must not
                # stop the publication.
                complete = None
            outcome = context_sync.run(
                scoped, complete, lake_id=lake_id, product_id=product_id,
                actor=_ledger_actor(user_id),
            )
            _narrate(scoped, run_id, "stage_done", {
                "stage": stage,
                "concepts": outcome.get("concepts"),
                "edges": outcome.get("edges"),
                "refused": len(outcome.get("refused") or []),
            })
            scoped.session.commit()
            scoped.renew_context()
        return []

    if stage in _GRAPH_STAGES:
        # IN PROCESS, and with no child job -- the same shape as `context:resync`
        # above. A graph delta is bounded by SCHEMA size rather than by document
        # volume (a billion-row table is one node), and the one stage that can
        # be slow, `graph:records`, is already narrowed to the documents that
        # actually moved. Nothing here needs a worker of its own, and a job row
        # nobody dispatches would be a second place for a stage to look
        # finished while having done nothing.
        with unit_of_work(principal) as scoped:
            _narrate(scoped, run_id, "stage_start", {"stage": stage})
            from ..graph import graph_delta  # noqa: PLC0415

            detected = (run_row(scoped, run_id) or {}).get("detected") or {}
            try:
                outcome = graph_delta.apply(
                    scoped, lake_id=lake_id, product_id=product_id,
                    detected=detected, stages={_GRAPH_STAGES[stage]},
                )
            except graph_delta.DeltaError as exc:
                # A refusal a BUILD would also have made -- no ontology, an
                # unfrozen one, an unreachable Neo4j. Reported as a failed stage
                # with its remediation rather than as an exception nobody can
                # read, exactly as the build stages do.
                raise StageFailed(f"{stage}: {exc}") from exc

            _narrate(scoped, run_id, "stage_done", {
                "stage": stage,
                "ran": outcome.get("stages") or [],
                "skipped": outcome.get("skipped") or [],
                "findings": outcome.get("findings") or [],
                "nodes": outcome.get("nodes_in_graph"),
                "relationships": outcome.get("relationships_in_graph"),
            })
            scoped.session.commit()
            scoped.renew_context()
        return []

    raise ValueError(f"pulse: no executor for stage {stage!r}")


def _thread_owner(scoped, *, product_id: uuid.UUID,
                  actor: uuid.UUID | None) -> uuid.UUID | None:
    """Who owns the Autopilot thread a rebuild opens.

    `stages.plan` refuses a build with no acting user, and says why: the thread
    it drafts into records who opened the conversation, and
    `helix_autopilot_threads.owner_user_id` is NOT NULL deliberately. Its own
    comment names this exact case —

        "This is the shape a Pulse-triggered rebuild will arrive in (P5), and
         it needs a real answer then"

    — and this is the answer. A scheduled refresh has no signed-in user, so it
    inherits, in order: whoever asked for this run, whoever configured the
    policy, then the product's steward or owner. All three are real people who
    took a real decision about this product, which is what the column is for.

    Attributing the thread to a machine id would be worse than any of them: the
    ledger would record a conversation nobody could be asked about.
    """
    if actor is not None:
        return actor
    return scoped.session.execute(
        sqltext(
            """
            SELECT COALESCE(
                     (SELECT created_by FROM helix_pulse_policies
                       WHERE product_id = :p),
                     cp.steward_user_id,
                     cp.owner_user_id)
              FROM helix_context_products cp
             WHERE cp.id = :p
            """
        ),
        {"p": product_id},
    ).scalar()


def _adopt_or_refuse(scoped, *, kind: str, product_id: uuid.UUID) -> None:
    """Refuse by name when a job of this kind is already in flight.

    `uq_helix_jobs_build_single_flight` is the real guard and it is right: two
    builds writing one product's layer is exactly what it exists to stop. But a
    UniqueViolation is a terrible way to learn that, and it is what a Pulse run
    got — a 500-shaped error in the narration, over a product whose previous
    rebuild was sitting politely at MEDIATE waiting for somebody.

    A BLOCKED job is reported as blocked, not failed, and carries its
    checkpoint. That is the difference between "this refresh crashed" and "the
    last one is still waiting on the nine answers you have not given yet" — and
    only one of those tells the reader what to do.
    """
    live = scoped.session.execute(
        sqltext(
            """
            SELECT id, state, phase, blocked_reason
              FROM helix_jobs
             WHERE kind = :k
               AND product_id = :p
               AND state IN ('queued', 'leased', 'running', 'blocked')
             ORDER BY created_at DESC
             LIMIT 1
            """
        ),
        {"k": kind, "p": product_id},
    ).mappings().first()
    if live is None:
        return

    if live["state"] == "blocked":
        checkpoint = scoped.session.execute(
            sqltext(
                "SELECT id, unresolved_count FROM helix_mediation_checkpoints "
                " WHERE execution_job_id = :j AND state = 'open' "
                " ORDER BY opened_at DESC LIMIT 1"
            ),
            {"j": live["id"]},
        ).mappings().first()
        raise StageBlocked(
            live["blocked_reason"]
            or f"an earlier {kind} is waiting at {live['phase']}",
            checkpoint_id=checkpoint["id"] if checkpoint else None,
            unresolved=int(checkpoint["unresolved_count"]) if checkpoint else 0,
        )

    raise StageFailed(
        f"a {kind} for this product is already {live['state']}"
        + (f" at {live['phase']}" if live["phase"] else "")
        + " — this refresh will not write the same layer twice"
    )


def _child_job(scoped, *, kind: str, phase: str, lake_id: uuid.UUID,
               product_id: uuid.UUID, actor: uuid.UUID | None,
               connection_ids: list[uuid.UUID] | None = None) -> uuid.UUID:
    """A job row for a stage this run drives itself.

    Created but NOT dispatched. The Pulse worker runs it inline so the stages
    stay ordered — enqueuing them would let the meaning pass start before the
    technical rebuild it reads had finished, and the ordering is the whole
    reason `_ORDER` exists.

    **The payload is part of the contract, not decoration.** `stages.plan` reads
    `connection_ids` out of it and drafts a composition plan from exactly those
    sources. A job created without them drafts from nothing, and the build dies
    at PLAN with `autopilot.plan.empty` — which is what happened on the first
    real refresh over a real schema change: the plan had no sources to look at,
    so it had no items, so there was nothing to compile.
    """
    _adopt_or_refuse(scoped, kind=kind, product_id=product_id)
    owner = _thread_owner(scoped, product_id=product_id, actor=actor)
    if owner is None:
        raise StageFailed(
            f"{kind}: this product has no steward or owner, and a rebuild opens "
            f"an Autopilot thread that must record who owns it. Set an owner on "
            f"the product, or run the refresh from a signed-in session."
        )
    return scoped.session.execute(
        sqltext(
            """
            INSERT INTO helix_jobs
                (org_id, kind, state, lake_id, product_id, phase,
                 last_event_seq, acting_user_id, payload, data_class)
            VALUES (helix_current_org(), :k, 'running', :lake, :p, :phase, 0,
                    :by, CAST(:payload AS jsonb), 'operational_metadata')
            RETURNING id
            """
        ),
        {"k": kind, "lake": lake_id, "p": product_id, "phase": phase,
         "by": owner,
         "payload": pulse_product._json({
             "driven_by": "pulse",
             "connection_ids": [str(c) for c in (connection_ids or [])],
         })},
    ).scalar()


def _accept_synthesis_pack(principal, *, lake_id, product_id, user_id, run_id) -> dict:
    """Write the newest proposed pack's concepts as drafts. Returns what landed.

    THE SAME CALL THE MANUAL ROUTE MAKES -- `ontology_engine.accept` -- reading
    the pack the synthesis job just wrote. Not a reimplementation: the route
    (`ontology:accept-synthesis`) and this share the writer, so a concept
    written by a refresh is indistinguishable from one written by a person
    pressing the button, which is the point.

    NON-FATAL. A refresh that extracted correctly and could not persist should
    say so and carry on to the gate, where a person sees the run and its
    numbers. Raising here would lose the technical rebuild that already
    succeeded, to fix nothing.
    """
    # BOTH IMPORTED HERE. `unit_of_work` is imported per-function throughout
    # this module, never at module level, so a helper that only uses it is a
    # NameError the first time it runs -- and nothing but running it would say
    # so.
    from ..db.session import unit_of_work  # noqa: PLC0415
    from ..graph import ontology_engine  # noqa: PLC0415

    with unit_of_work(principal) as scoped:
        # WHO IS ACCEPTING. `ck_helix_edges_inference_needs_named_human` says an
        # INFERRED edge marked accepted must name the person who accepted it:
        #
        #   CHECK (provenance NOT IN ('inferred','mined')
        #       OR proposal_state <> 'accepted'
        #       OR accepted_by IS NOT NULL)
        #
        # With nobody named, every concept still lands and every EDGE is
        # refused -- measured here as 86 concepts and 0 edges, which is a
        # product whose documents arrived as unconnected nodes. The constraint
        # is right; the caller has to supply a human.
        #
        # A manual refresh has one: `helix_pulse_runs.requested_by` is whoever
        # pressed Refresh. Falling back to it means an operator who triggers a
        # run owns what it accepts, which is already true of the approval gate
        # ahead of it.
        human = user_id or scoped.session.execute(
            sqltext("SELECT requested_by FROM helix_pulse_runs WHERE id = :r"),
            {"r": run_id},
        ).scalar()
        if human is None:
            # AN UNATTENDED RUN CANNOT ACCEPT INFERRED EDGES, and writing the
            # concepts without them is worse than writing nothing: the product
            # gains 86 disconnected nodes and looks like the extraction failed.
            # Said plainly instead, and the pack stays open for a person.
            return {
                "accepted": 0,
                "why": "no person to attribute the acceptance to; the pack is "
                       "kept for review",
            }

        row = scoped.session.execute(
            sqltext(
                """
                SELECT id, pack, engine_ok, degraded_batches
                  FROM helix_synthesis_packs
                 WHERE product_id = :p AND org_id = helix_current_org()
                   AND state = 'proposed'
                 ORDER BY generation DESC LIMIT 1
                """
            ),
            {"p": product_id},
        ).mappings().first()

        if row is None:
            return {"accepted": 0, "why": "no proposed pack"}

        pack = row["pack"] or {}
        # ONE PREDICATE, BOTH ACCEPT PATHS. `ontology_routes.accept_synthesis`
        # is the other one -- a steward pressing Accept in Atlas -- and a guard
        # that lives only here would let the same empty pack through the moment
        # somebody used the UI instead of a refresh.
        from ..build import pack as pack_store  # noqa: PLC0415

        refusal = pack_store.unusable_reason(
            engine_ok=row["engine_ok"],
            degraded_batches=row["degraded_batches"],
            total=pack_store.proposed_total(pack),
        )
        if refusal:
            return {"accepted": 0, "why": refusal}

        try:
            result = ontology_engine.accept(
                scoped,
                lake_id=lake_id,
                product_id=product_id,
                entities=pack.get("entities") or [],
                relationships=pack.get("relationships") or [],
                metrics=pack.get("metrics") or [],
                glossary=pack.get("glossary") or [],
                rules=pack.get("rules") or [],
                attributes=pack.get("attributes") or [],
                predicates=pack.get("predicates") or [],
                principal_user_id=human,
            )
        except Exception as exc:  # noqa: BLE001
            log.exception("pulse: could not accept synthesis pack for %s", product_id)
            scoped.session.rollback()
            return {"accepted": 0, "why": f"{type(exc).__name__}: {str(exc)[:160]}"}

        # SAY THE PACK IS REVIEWED, for the reason `ontology_routes` gives:
        # otherwise the Semantic Model tab offers the same proposals again and
        # the only way to tell they landed is to accept them twice.
        scoped.session.execute(
            sqltext(
                "UPDATE helix_synthesis_packs "
                "   SET state = 'accepted', reviewed_by = :by, reviewed_at = now() "
                " WHERE id = :id"
            ),
            {"id": row["id"], "by": human},
        )
        scoped.session.commit()
        scoped.renew_context()

    # `accept` returns `created` as a LIST of {kind, title, path} and `edges`
    # as an int. Summing every int in the dict -- which an earlier version did
    # -- would count `edges` and miss `created` entirely, and report the wrong
    # number in a place people read to decide whether a refresh worked.
    created = result.get("created") or []
    summary = {
        "concepts_written": len(created) if isinstance(created, list) else 0,
        "edges_written": int(result.get("edges") or 0),
    }
    skipped = result.get("skipped")
    if isinstance(skipped, (list, tuple)):
        summary["skipped"] = len(skipped)
    elif isinstance(skipped, int):
        summary["skipped"] = skipped

    log.info("pulse: accepted synthesis pack for %s — %s", product_id, summary)
    return summary


def _raise_approval_request(scoped, *, run_id, product_id, principal) -> None:
    """Put a refresh awaiting approval on an approver's desk.

    THE SAME SHAPE AS A RELEASE, deliberately -- see `release_routes.submit`.
    A Pulse refresh and a version promotion are the same act from a reviewer's
    point of view: something changed, and somebody with the authority has to say
    it may serve. Two different mechanisms for that would be two inboxes.

    Addressed to the approver for the product's scope and NEVER to the person
    who asked. `resolve_approver` returns None for a workspace with no admin,
    and the row is written anyway with `request_to` NULL: the inbox shows
    unassigned requests to every approver-tier caller, which is what makes the
    work visible exactly when nobody owns it.

    Idempotent. A run that reaches the gate twice -- a resume, a retry -- must
    not raise a second request for the same subject, or the approver sees one
    change twice and cannot tell which is live.
    """
    from ..api.approver import resolve_approver  # noqa: PLC0415

    existing = scoped.session.execute(
        sqltext(
            "SELECT 1 FROM helix_approval_request "
            " WHERE subject_type = 'pulse_run' AND subject_id = :r "
            "   AND decision = 'pending' LIMIT 1"
        ),
        {"r": run_id},
    ).first()
    if existing:
        return

    # THE PRODUCT'S WORKSPACE, joined the same way `release_routes._version_scope`
    # joins it. `helix_context_products` carries `workspace_id`, not a path --
    # the path lives on the org unit, and the approver is resolved from the path.
    scope_path = scoped.session.execute(
        sqltext(
            """
            SELECT u.scope_path::text
              FROM helix_context_products p
              JOIN platform_org_units u ON u.id = p.workspace_id
             WHERE p.id = :p
            """
        ),
        {"p": product_id},
    ).scalar()

    # FALL BACK TO THE REQUESTER'S OWN SCOPE when the product's workspace does
    # not resolve. `helix_context_products.workspace_id` can point at an org
    # unit that was never created -- it does on this estate -- and the join then
    # yields NULL. Without a path `resolve_approver` cannot address anybody, so
    # the request lands unassigned: visible, but owned by nobody.
    #
    # The requester's scope is the honest second choice: it is where they were
    # acting, so it is the tree the decision belongs in.
    if not scope_path:
        # `Principal.scope_paths` is a TUPLE of ltree prefixes, not one path.
        # The MOST SPECIFIC is the right choice: a caller who holds both
        # `org.pwc` and `org.pwc.people` was acting in the narrower of the two,
        # and addressing the request at the root would ask the wrong desk.
        held = tuple(getattr(principal, "scope_paths", ()) or ())
        scope_path = max(held, key=lambda x: str(x).count(".")) if held else None

    requester = getattr(principal, "user_id", None)
    approver = resolve_approver(
        getattr(principal, "org_id", None), scope_path,
        exclude_principal_id=requester,
    ) if scope_path else None

    scoped.session.execute(
        sqltext(
            """
            INSERT INTO helix_approval_request
                   (org_id, subject_type, subject_id, scope_path,
                    requested_by, request_to, decision, self_approved,
                    justification)
            VALUES (helix_current_org(), 'pulse_run', :r, :sp,
                    :by, :to, 'pending', false, :why)
            """
        ),
        {"r": run_id, "sp": scope_path, "by": requester, "to": approver,
         "why": "A Pulse refresh is ready to serve and needs approval."},
    )
    log.info("pulse: run %s raised for approval (to=%s, scope=%s)",
             run_id, approver, scope_path)


def _pending_approvals(scoped, *, product_id: uuid.UUID) -> dict[str, int]:
    """What the reviewer is being asked to approve, counted."""
    artifacts = scoped.session.execute(
        sqltext(
            "SELECT count(*) FROM helix_context_artifacts "
            " WHERE product_id = :p AND state = 'proposed' AND recorded_to IS NULL"
        ),
        {"p": product_id},
    ).scalar() or 0
    return {"artifacts": int(artifacts)}


def _touch_policy(scoped, *, product_id: uuid.UUID, policy: dict[str, Any]) -> None:
    """Move the policy's clock forward after a run reaches a terminal state."""
    now = datetime.now(timezone.utc)
    scoped.session.execute(
        sqltext(
            """
            UPDATE helix_pulse_policies
               SET last_run_at = :now, next_run_at = :next, updated_at = now()
             WHERE product_id = :p
            """
        ),
        {"p": product_id, "now": now,
         "next": pulse_product.next_run_from(policy, after=now)},
    )


# --------------------------------------------------------------------------- #
#  The one human decision
# --------------------------------------------------------------------------- #

def resume_run(scoped, *, run_id: uuid.UUID, actor: uuid.UUID | None) -> dict[str, Any]:
    """Carry a blocked refresh on, once its questions have been answered.

    Refuses while the checkpoint is still open rather than re-entering the build
    and blocking again — a resume that silently re-blocks looks like a button
    that does nothing.

    The run is re-queued rather than continued in place: the stages it has left
    are recomputed from the plan it already made, so a resume picks up where it
    stopped instead of re-profiling what it has already compiled.
    """
    from ..jobs import dispatch  # noqa: PLC0415

    run = run_row(scoped, run_id)
    if run is None:
        raise ValueError(f"pulse run {run_id} not found")
    if run["state"] != "blocked":
        raise ValueError(f"pulse run {run_id} is {run['state']}, not blocked")

    # THE PROPOSALS ARE THE TRUTH, not the checkpoint's cached count.
    #
    # `helix_mediation_checkpoints.unresolved_count` is written when the gate
    # OPENS and cleared when the build resumes past it — deciding the proposals
    # does not touch it. Reading it here refused a resume over nine questions
    # that had all just been answered, which is the same shape as reading
    # `observed_at` on a schema change: a cache asked in place of the fact.
    #
    # `autopilot.runner` counts exactly this way before it resolves the
    # checkpoint, so the two agree by construction.
    still_open = scoped.session.execute(
        sqltext(
            """
            SELECT count(*) FROM helix_graph_proposals
             WHERE lake_id = :l
               AND product_id IS NOT DISTINCT FROM :p
               AND state = 'proposed'
            """
        ),
        {"l": run["lake_id"], "p": run["product_id"]},
    ).scalar() or 0
    if still_open:
        raise ValueError(
            f"{still_open} identity question(s) are still open. Settle them under "
            f"Conflicts in the Atlas first — resuming now would stop at the same "
            f"gate."
        )

    # THE API ONLY QUEUES; the worker resumes the build and then carries on.
    #
    # Resuming inline here started the build inside the request and enqueued the
    # follow-on job beside it, so the worker picked the job up while UNIFY was
    # still running and refused itself:
    #
    #     a build for this product is already running at UNIFY
    #
    # Both halves have to happen in one place, in order, and the worker is that
    # place — it is the only one that can wait.
    job_id = scoped.session.execute(
        sqltext(
            """
            INSERT INTO helix_jobs
                (org_id, kind, state, lake_id, product_id, phase,
                 last_event_seq, acting_user_id, payload, data_class)
            VALUES (helix_current_org(), 'pulse_refresh', 'queued', :lake, :p,
                    'DETECT', 0, :by, CAST(:payload AS jsonb),
                    'operational_metadata')
            RETURNING id
            """
        ),
        {"lake": run["lake_id"], "p": run["product_id"], "by": actor,
         "payload": pulse_product._json({"pulse_run_id": str(run_id),
                                         "resume_blocked_build": True})},
    ).scalar()
    dispatch.enqueue(scoped.session, job_id=job_id, org_id=scoped.org_id,
                     kind="pulse_refresh", priority=120)

    _set_state(scoped, run_id, "detecting", error=None, blocked_on=None)
    _narrate(scoped, run_id, "resumed",
             {"job_id": str(job_id), "by": str(actor) if actor else None})
    log.info("pulse: run %s resumed", run_id)
    return {"run_id": str(run_id), "state": "detecting", "job_id": str(job_id)}


def apply_run(scoped, *, run_id: uuid.UUID, actor: uuid.UUID | None,
              note: str | None = None) -> dict[str, Any]:
    """Approve everything this run produced, and let the new bundle serve.

    **One decision, and it covers everything.** Every context artifact the run
    proposed is approved here, then published — so the reviewer is not sent to a
    second screen to finish what they just agreed to. That is the difference
    between an approval and a notification.

    The artifacts are approved and synced BEFORE the final recompile, in that
    order, because sync writes concepts and edges and the bundle is a projection
    of those. Recompiling first would publish a bundle missing exactly the
    policies the reviewer had just approved.
    """
    run = run_row(scoped, run_id)
    if run is None:
        raise ValueError(f"pulse run {run_id} not found")
    if run["state"] not in ("awaiting_approval", "running"):
        raise ValueError(
            f"pulse run {run_id} is {run['state']}, not awaiting approval"
        )

    product_id = run["product_id"]
    lake_id = run["lake_id"]
    _set_state(scoped, run_id, "applying")

    # ---- approve every artifact this refresh proposed ----------------------
    #
    # Through `registry.decide`, one at a time, NOT one bulk UPDATE. Approving
    # is not a state change: it refuses an artifact bound to nothing, because at
    # runtime that could never match and approving it records agreement to a
    # control that does not exist. A bulk UPDATE would approve exactly those.
    #
    # An artifact that cannot be approved is reported, never silently included
    # or silently dropped — the same shape the registry's own Approve All uses.
    from ..context import registry as context_registry  # noqa: PLC0415

    pending = scoped.session.execute(
        sqltext(
            "SELECT id, title FROM helix_context_artifacts "
            " WHERE product_id = :p AND state = 'proposed' AND recorded_to IS NULL"
        ),
        {"p": product_id},
    ).mappings().all()

    approved: list[uuid.UUID] = []
    refused: list[dict[str, str]] = []
    for row in pending:
        try:
            context_registry.decide(
                scoped, row["id"], state="approved", actor=actor,
                reason=note or "Approved with a Pulse refresh.",
            )
            approved.append(row["id"])
        except ValueError as exc:
            refused.append({"title": row["title"], "why": str(exc)[:200]})

    _narrate(scoped, run_id, "approved",
             {"artifacts": len(approved), "unapprovable": len(refused)})

    # ---- publish them, then recompile --------------------------------------
    from ..context import sync as context_sync  # noqa: PLC0415

    outcome: dict[str, Any] = {}
    if approved:
        outcome = context_sync.run(
            scoped, None, lake_id=lake_id, product_id=product_id,
            actor=_ledger_actor(actor),
        )
        _narrate(scoped, run_id, "published", {
            "concepts": outcome.get("concepts"),
            "edges": outcome.get("edges"),
        })

    # BRING THE SEMANTIC MODEL BACK INTO AGREEMENT FIRST.
    #
    # `resync` reconciles the rows this run CHANGED -- it reads no source and
    # re-runs no extraction, so it is cheap -- and until it runs, retrieval
    # keeps using the model as it was. Doing it by hand after every refresh was
    # a step nobody could see was outstanding, and a compile taken before it
    # packs a model that has not caught up.
    #
    # BEFORE the recompile, deliberately: resync settles what the concepts mean,
    # the compile then packs what is settled. The other order packs a stale
    # agreement and the pack looks current while its contents are not.
    try:
        from ..graph import resync as _resync  # noqa: PLC0415

        synced = _resync.resync(scoped, product_id, actor=_ledger_actor(actor))
        # RESYNC COMMITS, AND A COMMIT DROPS THE TENANT CONTEXT.
        #
        # `resync` ends with `session.commit()`, and `set_config(..., true)` is
        # transaction-local on purpose -- a pooled connection must not carry one
        # tenant's identity into another's request. So the next statement that
        # calls `helix_current_org()` raises "tenant context not set", which
        # aborts the transaction; `compile_dev_pack` opens with exactly such a
        # statement and every call after it failed with InFailedSqlTransaction.
        #
        # This only ever fired when resync HAD work to do. When it returns early
        # -- "Nothing has changed since the last build" -- it never reaches its
        # commit, the context survives, and the whole path looks correct. That
        # is why the first end-to-end run passed and a real refresh did not.
        scoped.renew_context()
        # A STAGE THAT COULD NOT DO ITS WORK MUST SAY SO HERE.
        #
        # This recorded `st["stage"]` and nothing else, so an embed stage that
        # embedded zero concepts was indistinguishable in the run history from
        # one that embedded them all. `resync` already reports `ok`, `failed`
        # and a remediation per stage -- the information existed and this threw
        # it away. Measured on `New HR bot`: the refresh reported "resynced"
        # while 85 of 89 concepts had no current vector, because the embedding
        # model's account was out of credit, and the Semantic Model tab was the
        # only surface telling the truth.
        _stages = (synced or {}).get("stages") or []
        _degraded = [st for st in _stages if st.get("ok") is False]
        _narrate(scoped, run_id, "resynced", {
            # `ran` is False for "nothing changed" and for "never built" -- both
            # are honest outcomes, not failures, and `why` says which.
            "ran": (synced or {}).get("ran"),
            "why": (synced or {}).get("why"),
            "stages": [st.get("stage") for st in _stages],
            **({"degraded": [
                {k: st.get(k) for k in ("stage", "failed", "detail", "remediation")
                 if st.get(k) is not None}
                for st in _degraded
            ]} if _degraded else {}),
        })
    except Exception as exc:  # noqa: BLE001
        log.warning("pulse: run %s applied but the semantic model could not be "
                    "resynced: %s", run_id, exc)
        _recover_for_narration(scoped)
        _narrate(scoped, run_id, "resync_failed", {
            "why": str(exc)[:300],
            "remediation": "Re-sync the Semantic Model by hand; retrieval is "
                           "still answering from the model as it was.",
        })

    # RECOMPILE THE DRAFT, SO A FREEZE CAN SEE WHAT THIS RUN LANDED.
    #
    # A version does not freeze the live concepts: `_capture_membership` copies
    # `helix_product_dev_packs.resolved_concept_ids` for the product's current
    # `dev_manifest_digest`. Nothing here rebuilt that pack, so the digest still
    # named the compile from BEFORE this run -- and every version cut afterwards
    # copied a list that predates the refresh.
    #
    # Measured on `new HR product`: a run added 41 concepts including a whole
    # document, and v2 and v3 -- frozen 33 and 59 minutes later -- both took the
    # same stale 63 ids. The document was live in the Atlas and invisible to
    # every release, and cutting further versions could not help, because each
    # one re-copied the same snapshot.
    #
    # HERE, NOT AT THE GATE. A rejected run deletes its generations, so a pack
    # built when the run merely reached approval would name concepts that no
    # longer exist. This is the accept path; the content is published above.
    #
    # Best-effort, like `_capture_membership` itself. A refresh whose content
    # landed is a successful refresh, and failing it because the draft could not
    # be recompiled would discard work already committed. The failure is
    # narrated rather than swallowed, and Recompile on the Release tab remains
    # the way back.
    try:
        from ..api.steward_routes import compile_dev_pack  # noqa: PLC0415

        pack = compile_dev_pack(product_id, scoped=scoped)
        _narrate(scoped, run_id, "recompiled", {
            "concepts": (pack or {}).get("concept_count"),
            "digest": (pack or {}).get("manifest_digest"),
        })
    except Exception as exc:  # noqa: BLE001
        log.warning("pulse: run %s applied but the draft could not be "
                    "recompiled: %s", run_id, exc)
        _recover_for_narration(scoped)
        _narrate(scoped, run_id, "recompile_failed", {
            "why": str(exc)[:300],
            "remediation": "Press Recompile on the Release tab before cutting a "
                           "version, or this run's changes will not be in it.",
        })

    # THE SERVING VERSION ABSORBS THE REFRESH. No version is cut.
    #
    # This is what Pulse has always claimed -- "the same version with newer
    # content underneath" -- and the read path did not implement it. A frozen
    # version resolves through `pinned_recorded_at` plus its membership rows,
    # both written once at freeze, so a refresh reached the Atlas and no
    # release: a document could be live and invisible to every consumer.
    #
    # ONLY THE VERSION SERVING UAT. `current_uat_version_id` names it; every
    # other version is unreachable from that pointer and is never touched, so
    # v1 keeps reading exactly the words it was cut with.
    #
    # A consumer pinned to the UAT version will see its answers change without
    # a new release. That is the point -- and it is confined to UAT, which is
    # where a tester wants the newest thing. Prod stays frozen.
    # UAT ONLY. PROD IS REACHED BY PROMOTION, NEVER BY A REFRESH.
    #
    # Publishing only ever lands in UAT, so the UAT version is the one a
    # refresh is allowed to move. Prod then receives that content the way it
    # receives everything -- somebody promotes the version -- and promotion
    # moves the stage on the SAME row, so the content it absorbed in UAT
    # travels with it. `_land_at_prod` also nulls `current_uat_version_id`, so
    # the moment it becomes Prod it stops being the version this advances:
    # a released production version is frozen again, which is the property
    # worth keeping.
    serving = scoped.session.execute(
        sqltext("SELECT current_uat_version_id "
                "  FROM helix_context_products WHERE id = :p"),
        {"p": product_id},
    ).first()
    advanced: list[str] = []
    for version_id in [v for v in (serving or (None,)) if v]:
        try:
            # `.first()` rather than this module's absent `_one` helper. The
            # row is passed straight to `_record_version_contents`, which reads
            # `.id` and `.dev_manifest_digest` off it.
            product_row = scoped.session.execute(
                sqltext("SELECT id, dev_manifest_digest "
                        "  FROM helix_context_products WHERE id = :p"),
                {"p": product_id},
            ).first()
            pinned_at = datetime.now(timezone.utc)
            # `manifest_digest` MOVES WITH THE CONTENTS.
            #
            # Freeze stamps the version with the dev digest it copied
            # (`release_routes` line 178), so the column answers "which compile
            # is in here". This path replaces the contents from a NEWER compile,
            # and leaving the stamp alone made the version state a digest it no
            # longer held -- v6 read 147c0fbb while carrying 21c29e37's 342
            # concepts. Nothing joins on it, so the only cost is that the one
            # column a person consults to explain a version's contents lies to
            # them, which is the whole reason it exists.
            scoped.session.execute(
                sqltext("UPDATE helix_product_versions "
                        "   SET pinned_recorded_at = :at, "
                        "       manifest_digest = :d, updated_at = now() "
                        " WHERE id = :v"),
                {"at": pinned_at, "d": product_row.dev_manifest_digest,
                 "v": version_id},
            )
            # Membership is REPLACED, not added to. A concept this refresh
            # retired must leave the version, and `_record_version_contents`
            # only inserts -- so without the delete a version would accumulate
            # every concept it had ever contained.
            scoped.session.execute(
                sqltext("DELETE FROM helix_product_version_concepts WHERE version_id = :v"),
                {"v": version_id},
            )
            scoped.session.execute(
                sqltext("DELETE FROM helix_product_version_edges WHERE version_id = :v"),
                {"v": version_id},
            )
            from ..api.release_routes import _record_version_contents  # noqa: PLC0415

            out = _record_version_contents(scoped, version_id, product_row, pinned_at)
            advanced.append(str(version_id))
            _narrate(scoped, run_id, "release_advanced", {
                "version_id": str(version_id),
                "concepts": out.get("concepts"),
                "edges": out.get("edges"),
            })
        except Exception as exc:  # noqa: BLE001
            log.warning("pulse: run %s could not advance version %s: %s",
                        run_id, version_id, exc)
            _recover_for_narration(scoped)
            _narrate(scoped, run_id, "release_advance_failed", {
                "version_id": str(version_id),
                "why": str(exc)[:300],
                "remediation": "That release still serves its previous contents; "
                               "cut a new version to ship this refresh.",
            })

    generation = scoped.session.execute(
        sqltext("SELECT coalesce(max(generation), 0) FROM helix_okf_bundles "
                " WHERE product_id = :p"),
        {"p": product_id},
    ).scalar() or 0

    policy = pulse_product.policy_for(scoped, product_id=product_id) \
        or pulse_product.default_policy(lake_id, product_id)
    _touch_policy(scoped, product_id=product_id, policy=policy)

    _set_state(scoped, run_id, "complete", generation_after=generation,
               decided_by=actor, decided_at=datetime.now(timezone.utc),
               decision_note=note)
    # Route the decision through the approval spine, like every other surface.
    # Only when a PERSON decided: the unattended path arrives here with
    # `actor=None`, and a waived approval is a policy fact on the run row, not
    # a decision to audit as one.
    if actor is not None:
        from ..api.approval_record import record_decision  # noqa: PLC0415

        record_decision(
            scoped,
            subject_type="pulse_run",
            subject_id=run_id,
            requested_by=run.get("requested_by"),
            reviewed_by=actor,
            self_approved=False,
            justification=note or "Pulse refresh approved.",
        )
    _narrate(scoped, run_id, "complete", {
        "generation_before": run["generation_before"],
        "generation_after": generation,
    })
    log.info("pulse: run %s applied — generation %s -> %s",
             run_id, run["generation_before"], generation)
    return {
        "run_id": str(run_id), "state": "complete",
        "artifacts_approved": len(approved),
        # NAMED, not a silent difference between the count offered and the count
        # approved. An unbound artifact stays `proposed` and the reviewer is
        # told which and why.
        "artifacts_unapprovable": refused,
        "generation_before": run["generation_before"],
        "generation_after": generation,
        "context": outcome,
    }


def reject_run(scoped, *, run_id: uuid.UUID, actor: uuid.UUID | None,
               note: str | None = None) -> dict[str, Any]:
    """Keep serving what was being served before this run.

    Deletes the bundle generations the run produced, so the highest generation
    is the one it started against and the product answers from the same bytes as
    before. Nothing else is undone, and the review screen says so: the refreshed
    model stays RECORDED and UNSERVED.

    That is not a shortcut. The model is bitemporal — every write supersedes
    rather than replaces — and deleting concept revisions to simulate an undo
    would destroy the history that makes the model defensible. The watermark
    does not advance either, so the next run sees the same changes and can
    propose the same refresh to somebody who might say yes.
    """
    run = run_row(scoped, run_id)
    if run is None:
        raise ValueError(f"pulse run {run_id} not found")
    if run["state"] != "awaiting_approval":
        raise ValueError(
            f"pulse run {run_id} is {run['state']}, not awaiting approval"
        )

    before = int(run["generation_before"] or 0)
    discarded = scoped.session.execute(
        sqltext(
            """
            DELETE FROM helix_okf_bundles
             WHERE product_id = :p AND generation > :g
            RETURNING generation
            """
        ),
        {"p": run["product_id"], "g": before},
    ).scalars().all()

    _set_state(scoped, run_id, "rejected",
               decided_by=actor, decided_at=datetime.now(timezone.utc),
               decision_note=note)
    if actor is not None:
        from ..api.approval_record import record_decision  # noqa: PLC0415

        record_decision(
            scoped,
            subject_type="pulse_run",
            subject_id=run_id,
            requested_by=run.get("requested_by"),
            reviewed_by=actor,
            self_approved=False,
            decision="rejected",
            justification=note or "Pulse refresh rejected.",
        )
    _narrate(scoped, run_id, "rejected", {
        "discarded_generations": sorted(int(g) for g in discarded),
        "serving": before,
        "note": "the refreshed model stays recorded and unserved",
    })
    log.info("pulse: run %s rejected — discarded %s generation(s)",
             run_id, len(discarded))
    return {
        "run_id": str(run_id), "state": "rejected",
        "discarded": len(discarded), "serving_generation": before,
    }


# --------------------------------------------------------------------------- #
#  The sweep's half
# --------------------------------------------------------------------------- #

def due_policies(scoped, *, limit: int = 20) -> list[dict[str, Any]]:
    """Enabled policies whose time has come and that have no run in flight.

    The in-flight check is here as well as in the unique index because the index
    turns a second run into an ERROR, and a sweep that errors every minute over
    a product waiting for approval is a log nobody reads.
    """
    rows = scoped.session.execute(
        sqltext(
            """
            SELECT p.id, p.lake_id, p.product_id, p.trigger_mode, p.next_run_at
              FROM helix_pulse_policies p
              JOIN helix_context_products cp ON cp.id = p.product_id
             WHERE p.enabled AND cp.deleted_at IS NULL
               AND p.next_run_at IS NOT NULL
               AND p.next_run_at <= now()
               AND p.trigger_mode IN ('interval', 'cron')
               -- The stage gate, in SQL, so a draft product with a `prod`
               -- policy is never picked up rather than picked up and refused
               -- once a minute forever.
               AND (
                     p.min_stage = 'draft'
                  OR (p.min_stage = 'dev'
                      AND (cp.dev_published_at IS NOT NULL
                           OR cp.current_prod_version_id IS NOT NULL
                           OR EXISTS (SELECT 1 FROM helix_product_versions v
                                       WHERE v.product_id = p.product_id
                                         AND v.stage = 'uat'
                                         AND v.approved_at IS NULL)))
                  OR (p.min_stage = 'uat'
                      AND (cp.current_prod_version_id IS NOT NULL
                           OR EXISTS (SELECT 1 FROM helix_product_versions v
                                       WHERE v.product_id = p.product_id
                                         AND v.stage = 'uat'
                                         AND v.approved_at IS NULL)))
                  OR (p.min_stage = 'prod'
                      AND cp.current_prod_version_id IS NOT NULL)
               )
               -- IN FLIGHT MEANS WHAT THE INDEX SAYS IT MEANS.
               -- `uq_helix_pulse_runs_single_flight` is the authority on which
               -- states occupy a product's slot, and this list used to be a
               -- SECOND, shorter copy of it -- missing `blocked`. So a product
               -- waiting on a person read as due, `start_run` inserted, and the
               -- index refused it:
               --
               --   duplicate key value violates unique constraint
               --   "uq_helix_pulse_runs_single_flight"
               --
               -- every sweep, for as long as the questions went unanswered.
               -- Built from `IN_FLIGHT_STATES` so the two cannot drift again.
               AND NOT EXISTS (
                     SELECT 1 FROM helix_pulse_runs r
                      WHERE r.product_id = p.product_id
                        AND r.state = ANY(:in_flight))
             ORDER BY p.next_run_at
             LIMIT :limit
            """
        ),
        {"limit": limit, "in_flight": list(IN_FLIGHT_STATES)},
    ).mappings().all()
    return [dict(r) for r in rows]


def sweep_due(scoped, *, limit: int = 20) -> dict[str, Any]:
    """Start a refresh for every policy that is due. Called on the worker timer."""
    started: list[str] = []
    for policy in due_policies(scoped, limit=limit):
        try:
            run_id = start_run(
                scoped, lake_id=policy["lake_id"], product_id=policy["product_id"],
                trigger=policy["trigger_mode"], actor=None,
            )
            # Moved forward IMMEDIATELY, not when the run finishes. A run that
            # takes longer than the interval would otherwise be due again the
            # moment it ends, and a two-day schedule would become a treadmill.
            full = pulse_product.policy_for(scoped, product_id=policy["product_id"])
            _touch_policy(scoped, product_id=policy["product_id"], policy=full or {})
            started.append(str(run_id))
        except Exception as exc:  # noqa: BLE001
            # ROLL BACK BEFORE CONTINUING. A failed statement leaves the
            # transaction aborted, and PostgreSQL then refuses every later
            # statement on it -- so one product's failure took the whole sweep
            # with it, reported as a cascade of
            # `InFailedSqlTransaction: current transaction is aborted` that
            # says nothing about which product actually broke.
            try:
                scoped.session.rollback()
            except Exception:  # noqa: BLE001 -- already failing; say so below
                pass
            log.warning("pulse: could not start refresh for product %s: %s",
                        policy["product_id"], exc)
    return {"started": started, "count": len(started)}
