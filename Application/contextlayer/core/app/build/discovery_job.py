"""Find cross-source join keys by reading the data, as a job that streams.

**Why this is a job and not a stage.** The sweep first lived inside
`cheap_pass`, whose own docstring says it must be cheap enough to run while
somebody waits. It is not: reading a column is a network round trip, and on a
fifteen-table cloud estate the sweep took 518 seconds behind a progress bar
that said "Extracting structure and reconciling identity" and nothing else. A
steward reasonably concluded the compile had hung. Bounding it to 107 seconds
did not fix that and made it worse in a second way -- the budget truncated the
estate and silently dropped the strongest pair in it.

So the work moved rather than shrank. Given its own job it can read every
key-shaped column, narrate each table as it goes, and take a minute without
anything looking broken -- because the screen is saying what it is doing.

**It finds what names cannot.** `cheap_pass` gates candidates on name and
shape similarity, so `employees` and `payslips` -- which share
`staff_ref = employee_no` across two databases at 94% -- were never once
compared. That is the case this exists for, and the reason a fresh lake used
to raise exactly one identity question, about a document whose filename
resembled a table.

Nothing here decides anything. It writes proposals carrying the measurement
that produced them, and a person answers.
"""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import text as sqltext

from . import narrate

PHASE = "DISCOVER"


def run_discovery(
    *,
    org_id: uuid.UUID,
    user_id: uuid.UUID | None,
    job_id: uuid.UUID,
) -> None:
    """Sweep the estate for value-overlapping columns and propose what it finds.

    Same shape as `run_synthesis` and `run_build`: the worker's handler table
    maps a `kind` to a callable, so a third entry point needs no special case.
    """
    from ..db.session import Principal, unit_of_work  # noqa: PLC0415
    from ..graph import reconcile  # noqa: PLC0415
    from ..graph.column_match import propose_by_value  # noqa: PLC0415
    from ..graph.compile_stages import CompileScope  # noqa: PLC0415
    from .stages import job_row  # noqa: PLC0415

    principal = Principal(user_id=user_id, org_id=org_id)

    try:
        with unit_of_work(principal) as scoped:
            row = job_row(scoped, job_id)
            scoped.session.execute(
                sqltext(
                    "UPDATE helix_jobs SET state = 'running', phase = :ph, "
                    "       started_at = COALESCE(started_at, now()) "
                    " WHERE id = :j"
                ),
                {"j": job_id, "ph": PHASE},
            )
            narrate.emit(
                scoped, job_id, phase=PHASE, kind="phase_start",
                message=(
                    "Reading the values in each source to find columns that "
                    "identify the same thing. Names are not consulted."
                ),
            )
            scope = CompileScope(lake_id=row.lake_id, product_id=row.product_id)
            concepts = reconcile._namespaced_concepts(scoped, scope)

            if len(concepts) < 2:
                narrate.emit_completed(
                    scoped, job_id=job_id,
                    message=(
                        "Fewer than two catalogued sources — nothing to compare."
                    ),
                )
                scoped.session.execute(
                    sqltext("UPDATE helix_jobs SET state = 'completed', "
                            "finished_at = now() WHERE id = :j"),
                    {"j": job_id},
                )
                return

            # EMITTED FROM THIS THREAD ONLY. `narrate.emit` writes through the
            # session, so the sweep is deliberately sequential rather than
            # parallel-per-table: a faster sweep whose narration corrupts the
            # session is not faster.
            def say(message: str, **payload: Any) -> None:
                narrate.emit(
                    scoped, job_id, phase=PHASE, kind="progress",
                    message=message, payload=payload or None,
                )

            hits = propose_by_value(
                scoped, concepts, emit=say,
                # Its own job, so the budget is the estate rather than a
                # stage's patience. Still bounded -- an unbounded read against
                # a customer's production source is not a diagnostic, it is an
                # incident.
                budget=400, columns_per_table=6,
            )

            if not hits:
                narrate.emit_completed(
                    scoped, job_id=job_id,
                    message=(
                        "No column pair cleared the floor. That is a finding, "
                        "not a failure: these sources may genuinely share no "
                        "identifier."
                    ),
                )
                scoped.session.execute(
                    sqltext("UPDATE helix_jobs SET state = 'completed', "
                            "finished_at = now() WHERE id = :j"),
                    {"j": job_id},
                )
                return

            # ---- write them through the SAME path the compile uses ---------
            #
            # `deep_pass` owns proposal writing -- dedupe keys, run rows,
            # confidence, the settled check. A second writer here would be a
            # second set of those rules, and they would disagree within a
            # release or two.
            candidates = [
                reconcile.Candidate(
                    left_id=h["left"].id,
                    right_id=h["right"].id,
                    left_ref=f"{h['left'].namespace}.{h['left'].title}",
                    right_ref=f"{h['right'].namespace}.{h['right'].title}",
                    conflict_type="identity",
                    signals={k: v for k, v in h.items()
                             if k not in ("left", "right")},
                    hypothesis=(
                        f"{h['left'].title}.{h['left_column']} and "
                        f"{h['right'].title}.{h['right_column']} share "
                        f"{h['shared_distinct']} value(s): "
                        f"{round(h['left_in_right'] * 100)}% of the first "
                        f"appears in the second, "
                        f"{round(h['right_in_left'] * 100)}% the other way."
                    ),
                )
                for h in hits
            ]

            # The sweep already measured. This hands `deep_pass` what it found
            # rather than reading every column a second time.
            def measured(cand: Any) -> dict[str, Any]:
                s = cand.signals or {}
                return {
                    "pct": s.get("pct"),
                    "sql": s.get("sql"),
                    "exceptions": [],
                }

            narrate.emit(
                scoped, job_id, phase=PHASE, kind="progress",
                message=f"Recording {len(candidates)} question(s) for review.",
                payload={"stage": "writing", "count": len(candidates)},
            )
            written = reconcile.deep_pass(
                scoped, scope, candidates,
                actor=_actor(user_id), measure=measured,
            )

        with unit_of_work(principal) as scoped:
            scoped.session.execute(
                sqltext(
                    "UPDATE helix_jobs SET state = 'completed', phase = :ph, "
                    "       finished_at = now() WHERE id = :j"
                ),
                {"j": job_id, "ph": PHASE},
            )
            narrate.emit_completed(
                scoped, job_id=job_id,
                message=(
                    f"{len(written)} cross-source question(s) recorded, each "
                    "carrying the count that raised it. Nothing was accepted."
                ),
            )
    except Exception as exc:  # noqa: BLE001
        # On the job row, behind RLS: the dispatch surface carries only an
        # error CLASS, and "which source refused" is exactly what an operator
        # needs and must not be readable without a tenant session.
        with unit_of_work(principal) as scoped:
            scoped.session.execute(
                sqltext(
                    "UPDATE helix_jobs SET state = 'failed', finished_at = now(), "
                    "       error = :e, error_class = :c WHERE id = :j"
                ),
                {"j": job_id, "e": str(exc)[:400],
                 "c": f"discovery.{type(exc).__name__}"},
            )
        raise


def _actor(user_id: uuid.UUID | None):
    from .. import ledger  # noqa: PLC0415

    return (
        ledger.Actor.user(user_id) if user_id
        else ledger.Actor.process("discovery")
    )
