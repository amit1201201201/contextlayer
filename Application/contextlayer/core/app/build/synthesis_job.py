"""Re-proposing after a source grew — the `proposal_only` half that was missing.

Pulse classifies a new column or a new document as `proposal_only`: run, but
write **candidates**. The derivation executor delivered only half of that — it
re-embedded the affected concepts, which is the right answer for
`safe_refresh` and is not enough here. Re-embedding cannot discover a concept
that does not exist, and a new column is precisely the case where one might be
warranted.

**Why this is a job and not a call inside the sweep.** The sweep runs on a
timer inside the worker's loop; the ontology engine makes model calls that take
minutes. Running it inline would hold the sweep — and therefore every other
tenant's derivation — behind one lake's synthesis, and a lease that expires
mid-model-call hands the work to a second worker that starts the same model
calls again. As a job it is claimed, leased, heartbeated and retried like any
other, and a slow model costs one job rather than the whole background tier.

**Standing rule 2 holds by construction.** This writes a synthesis pack —
candidates in `helix_synthesis_packs`, exactly what a build writes — and never
touches `helix_concepts`. Acceptance stays where it has always been: a steward
in Atlas, on the Proposals face, deciding. The queue this fills is one somebody
already opens.
"""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import text as sqltext

from ..jobs import dispatch
from . import narrate
from .stages import job_row, synthesize


def run_synthesis(
    *,
    org_id: uuid.UUID,
    user_id: uuid.UUID | None,
    job_id: uuid.UUID,
) -> None:
    """Propose over the current estate, and persist the pack.

    Same signature as `run_build` on purpose: the worker's handler table maps a
    `kind` to a callable, and two entry points with one shape means the loop
    needs no special case and neither does anything that later replaces it.

    One stage rather than six. A source growing a column does not need its plan
    re-approved or its concepts re-extracted — it needs the engine to look again
    and say what it would propose now.
    """
    from ..db.session import Principal, unit_of_work  # noqa: PLC0415

    principal = Principal(user_id=user_id, org_id=org_id)

    try:
        with unit_of_work(principal) as scoped:
            row = job_row(scoped, job_id)
            scoped.session.execute(
                sqltext(
                    "UPDATE helix_jobs SET state = 'running', phase = 'SYNTHESIZE', "
                    "       started_at = COALESCE(started_at, now()) "
                    " WHERE id = :j"
                ),
                {"j": job_id},
            )
            narrate.emit(
                scoped, job_id, phase="SYNTHESIZE", kind="phase_start",
                message=(
                    "A source grew. Looking again at what the estate now "
                    "supports — nothing will be accepted without you."
                ),
            )
            result = synthesize(scoped, job_id)

        with unit_of_work(principal) as scoped:
            scoped.session.execute(
                sqltext(
                    "UPDATE helix_jobs SET state = 'completed', phase = 'SYNTHESIZE', "
                    "       finished_at = now() WHERE id = :j"
                ),
                {"j": job_id},
            )
            # THE DISPATCH ROW TOO, and this is not bookkeeping.
            #
            # `helix_jobs` and `helix_job_dispatch` are two tables and only the
            # first was being marked done. The dispatch row stayed `leased` with
            # a five-minute lease, the lease expired, a worker re-claimed it and
            # ran the ENTIRE synthesis a second time — new model calls, a new
            # pack, and the new pack superseding the first.
            #
            # That is not a duplicate row somebody can ignore. Model output
            # varies run to run, so the second pack is a DIFFERENT model: one
            # product went from 28 entities (18 of them read out of documents)
            # to 11, and another had both packs accepted and silently doubled
            # from 16 entities to 23. Neither user did anything wrong, and
            # nothing anywhere said a second run had happened.
            dispatch.complete(scoped.session, job_id=job_id)
            narrate.emit_completed(
                scoped, job_id=job_id,
                message=(
                    f"{result.get('total', 0)} proposal(s) recorded for review. "
                    "Nothing was accepted."
                ),
            )
    except Exception as exc:  # noqa: BLE001
        # Reported on the job row, because the worker's dispatch failure carries
        # only an error CLASS — the claim surface is readable without a tenant
        # session, so the message belongs here, behind RLS.
        with unit_of_work(principal) as scoped:
            scoped.session.execute(
                sqltext(
                    "UPDATE helix_jobs SET state = 'failed', finished_at = now(), "
                    "       error = :e, error_class = :c WHERE id = :j"
                ),
                {"j": job_id, "e": str(exc)[:400],
                 "c": f"synthesis.{type(exc).__name__}"},
            )
            # A FAILED RUN MUST RELEASE ITS CLAIM TOO, and through `fail` rather
            # than `complete`: `fail` decides retry-or-dead-letter from the
            # attempt count, which is the behaviour a transient failure needs
            # and a permanent one must not get for ever. Left leased, a failed
            # synthesis was re-run on lease expiry exactly like a successful
            # one — the same defect wearing a different hat.
            dispatch.fail(
                scoped.session, job_id=job_id,
                error_class=f"synthesis.{type(exc).__name__}",
            )
        raise


def enqueue_for(
    scoped,
    *,
    lake_id: uuid.UUID,
    product_id: uuid.UUID | None,
    reason: str,
    acting_user_id: uuid.UUID | None = None,
) -> uuid.UUID | None:
    """Queue a synthesis for this scope, unless one is already pending.

    **Deduped, and that is not an optimisation.** A schema change usually
    arrives as several events; without this, one afternoon of source edits
    queues a dozen syntheses that each spend minutes in a model and each
    supersede the previous pack. The check is `queued|leased|running`, so a
    synthesis already in flight absorbs the new reason rather than racing it.

    Returns the job id, or None when one was already pending.
    """
    import json  # noqa: PLC0415

    from ..jobs import dispatch  # noqa: PLC0415

    live = scoped.session.execute(
        sqltext(
            "SELECT id FROM helix_jobs "
            " WHERE kind = 'synthesis' AND lake_id = :l "
            "   AND product_id IS NOT DISTINCT FROM :p "
            "   AND state IN ('queued','leased','running','blocked') "
            " LIMIT 1"
        ),
        {"l": lake_id, "p": product_id},
    ).scalar()
    if live is not None:
        return None

    job_id = scoped.session.execute(
        sqltext(
            """
            INSERT INTO helix_jobs
                (org_id, kind, state, lake_id, product_id, phase, last_event_seq,
                 acting_user_id, payload, data_class)
            VALUES (:org, 'synthesis', 'queued', :l, :p, 'SYNTHESIZE', 0,
                    :u, CAST(:payload AS jsonb), 'operational_metadata')
            RETURNING id
            """
        ),
        {"org": scoped.org_id, "l": lake_id, "p": product_id,
         "u": acting_user_id, "payload": json.dumps({"reason": reason})},
    ).scalar()

    # Same transaction as the job row — a dispatch row for a job that rolled
    # back is a worker picking up work that does not exist.
    dispatch.enqueue(
        scoped.session, job_id=job_id, org_id=scoped.org_id, kind="synthesis",
        # Behind builds. A person waiting on a button they pressed outranks a
        # background re-proposal nobody asked for yet.
        priority=200,
    )
    return job_id
