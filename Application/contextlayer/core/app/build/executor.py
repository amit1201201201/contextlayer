"""Drives the stages. The only thing that knows they are a pipeline.

**The failure rule, in one sentence:** a stage failure fails the *job* if and
only if no later stage can be correct without it — PROFILE, PLAN and COMPILE —
and everything from SYNTHESIZE onward records its failure and continues, so
``state='failed'`` means, and only means, that this product's meaning is not on
record.

That rule is the correction to what the browser did. `GenerateDialog.finish()`
wrapped render, synthesize and index in `.catch(() => null)` and then set
`phase('done')` regardless, so a build whose last three steps all failed
reported success with an empty result. Here the same three are non-fatal — they
genuinely do not invalidate the compile — but each one that fails is narrated,
recorded in ``payload.build.degraded``, and carried on the completion event, so
the UI can say *"built, with holes"* instead of *"done"*.

**One transaction per stage**, because several stages commit internally
(`runner.execute` commits after each phase). Wrapping the pipeline in a single
unit of work would either deadlock or lose the narration of whatever came
after the first commit.
"""

from __future__ import annotations

import json
import uuid
from typing import Any

from sqlalchemy import text as sqltext

from . import narrate
from .stages import STAGES, job_row


def _record(scoped, job_id: uuid.UUID, key: str, value: Any) -> None:
    """Merge one stage's result under `payload.build`.

    Written as a MERGE rather than `jsonb_set(..., ARRAY['build', key], ...,
    true)`, because that form does not do what it reads like: `create_missing`
    creates only the FINAL element, so with no `build` object present it
    returns the target **unchanged and without error**. The first version of
    this was therefore a silent no-op that discarded every stage result and the
    entire degraded list — the exact class of quiet write-that-does-nothing
    this work has been removing elsewhere.
    """
    scoped.session.execute(
        sqltext(
            # CAST(:k AS text) is required, not decorative: `jsonb_build_object`
            # is variadic "any", so PostgreSQL cannot infer a bare parameter's
            # type and refuses the statement with IndeterminateDatatype.
            "UPDATE helix_jobs "
            "   SET payload = COALESCE(payload, '{}'::jsonb) "
            "              || jsonb_build_object('build', "
            "                   COALESCE(payload -> 'build', '{}'::jsonb) "
            "                   || jsonb_build_object(CAST(:k AS text), "
            "                                         CAST(:v AS jsonb))) "
            " WHERE id = :j"
        ),
        {"j": job_id, "k": key, "v": json.dumps(value, default=str)},
    )


def _error_code(exc: BaseException) -> str:
    """A classifiable code, not a stringified exception.

    `helix_jobs.error_class` has been declared since the table existed and
    written by nothing, so a failed job could not be triaged without reading
    prose. A typed Helix error contributes its own code; anything else
    contributes its class name.

    Narrowed to `HelixError` on purpose. Reading `.code` off anything that has
    one produced `plan.gkpj` for a database constraint violation — SQLAlchemy
    sets `.code` to the shortcode for its *online documentation*, so the field
    meant to make a failure triageable was recording a URL fragment.
    """
    from ..errors import HelixError  # noqa: PLC0415

    if isinstance(exc, HelixError) and getattr(exc, "code", None):
        return str(exc.code)
    return type(exc).__name__


def run_build(
    *,
    org_id: uuid.UUID,
    user_id: uuid.UUID | None,
    job_id: uuid.UUID,
    start_after: str | None = None,
) -> None:
    """Run every stage of one build to a terminal state.

    THE SEAM, AND IT HELD. The caller used to be FastAPI `BackgroundTasks`
    alone, which survives a browser refresh but not a process restart. A worker
    leasing through `helix_job_dispatch` now claims the same jobs, and **nothing
    in `stages.py` changed**: this signature was the whole contract, and
    `jobs/worker.py` calls it exactly as the API did.

    **`start_after` is what makes a paused build finishable.** A build that
    stops at MEDIATE is resumed through `/jobs/{id}:resume`, which re-enters the
    COMPILE runner — it settles the identity questions, finishes the spine and
    renders the artifact. It does not, and should not, know about the stages
    around it. So without this the build stopped there for good: SYNTHESIZE and
    INDEX never ran, the job sat in `running` forever, and the product came out
    with its concepts committed and no ontology, no glossary, no metrics, no
    rules and no embeddings — a half-built product that reported no error.

    Passing the phase that just completed resumes the SAME stage list from the
    next one, so the order lives in exactly one place. Re-running the whole list
    would redo PROFILE and PLAN over work already committed.
    """
    from ..db.session import Principal, unit_of_work  # noqa: PLC0415

    principal = Principal(user_id=user_id, org_id=org_id)
    degraded: list[dict[str, Any]] = []
    blocked = False

    stages = STAGES
    if start_after:
        names = [p for p, _, _ in STAGES]
        if start_after in names:
            stages = STAGES[names.index(start_after) + 1:]

    for phase, fn, fatal in stages:
        try:
            with unit_of_work(principal) as scoped:
                # A build that a human paused at MEDIATE must not be dragged
                # onward by the next stage. `blocked` is neither failure nor
                # success: it waits, and resume picks up from here.
                state = scoped.session.execute(
                    sqltext("SELECT state FROM helix_jobs WHERE id = :j"), {"j": job_id}
                ).scalar()
                if state == "blocked":
                    blocked = True
                    break
                if state in ("failed", "cancelled"):
                    # Somebody ended it while this pass was mid-flight. Carrying
                    # on would write stages onto a job that is already finished.
                    return

                narrate.emit(
                    scoped, job_id, phase=phase, kind="phase_start",
                    message=f"{phase.capitalize()} starting.",
                )
                scoped.session.execute(
                    sqltext(
                        "UPDATE helix_jobs SET state = 'running', phase = :p, "
                        "started_at = COALESCE(started_at, now()) WHERE id = :j"
                    ),
                    {"j": job_id, "p": phase},
                )
                result = fn(scoped, job_id)
                _record(scoped, job_id, phase.lower(), result)

        except Exception as exc:  # noqa: BLE001
            code = _error_code(exc)
            message = str(exc)[:400]

            if fatal:
                _fail(principal, job_id, phase=phase, code=code, message=message)
                return

            # Recorded and continued. The stage is genuinely not load-bearing
            # for what follows, but "it failed" must survive to the end.
            degraded.append({"stage": phase, "error_class": code, "message": message})
            try:
                with unit_of_work(principal) as scoped:
                    narrate.emit(
                        scoped, job_id, phase=phase, kind="failed",
                        message=f"{phase.capitalize()} failed: {message}",
                        payload={"error_class": code, "fatal": False},
                    )
                    _record(scoped, job_id, "degraded", degraded)
            except Exception:  # noqa: BLE001, S110
                pass

    if blocked:
        # Nothing more to say: the runner already narrated the pause and named
        # the checkpoint. Finishing the job here would erase the fact that a
        # human still owes it a decision.
        return

    with unit_of_work(principal) as scoped:
        scoped.session.execute(
            sqltext(
                "UPDATE helix_jobs SET state = 'completed', finished_at = now(), "
                "phase = 'BUILD' WHERE id = :j"
            ),
            {"j": job_id},
        )
        row = job_row(scoped, job_id)
        built = (row.payload or {}).get("build", {})
        narrate.emit_completed(
            scoped, job_id,
            message=(
                "Build complete. Everything landed uncertified — a steward "
                "decides what is true."
                if not degraded else
                f"Build complete, with {len(degraded)} stage(s) degraded. The "
                f"meaning is on record; the parts that failed are named below."
            ),
            payload={"degraded": degraded, "stages": built},
        )


def _fail(principal, job_id: uuid.UUID, *, phase: str, code: str, message: str) -> None:
    """Kill the job, on a fresh session, and keep WHICH stage failed.

    The original session is poisoned once a statement has errored, so this
    opens its own — the same move `compile_routes._run_detached` makes.

    `runner.emit_failure` stays the single writer of ``state='failed'``, but it
    passes ``phase='failed'`` and `_emit` unconditionally overwrites the job's
    phase with whatever it was handed. For a six-stage job that would discard
    the single most useful piece of diagnostic state, so the phase and the
    error class are restored immediately afterwards.
    """
    from ..autopilot import runner  # noqa: PLC0415
    from ..db.session import unit_of_work  # noqa: PLC0415

    try:
        with unit_of_work(principal) as scoped:
            runner.emit_failure(
                scoped, job_id=job_id,
                message=f"{phase.capitalize()} failed: {message}",
            )
            scoped.session.execute(
                sqltext(
                    "UPDATE helix_jobs SET phase = :p, error = :e, error_class = :c "
                    " WHERE id = :j"
                ),
                {"j": job_id, "p": phase, "e": message,
                 "c": f"{phase.lower()}.{code}"},
            )
        return
    except Exception:  # noqa: BLE001
        pass

    # A job that cannot narrate its own death must still be dead. Without this,
    # a failure to write the failure leaves the row on its last state for ever
    # and the screen shows a build that simply stopped.
    try:
        with unit_of_work(principal) as scoped:
            scoped.session.execute(
                sqltext(
                    "UPDATE helix_jobs SET state = 'failed', finished_at = now(), "
                    "error_class = 'build.unwritable' "
                    " WHERE id = :j AND state NOT IN ('failed', 'blocked')"
                ),
                {"j": job_id},
            )
    except Exception:  # noqa: BLE001, S110
        pass
