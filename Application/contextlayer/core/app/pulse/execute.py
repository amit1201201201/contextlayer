"""Running a derivation plan — the executor `helix_derivation_jobs` never had.

The table has existed with a full state machine (`queued | running | completed |
failed | gated`) and **nothing has ever moved a row out of `queued`**. Its only
writer had no callers. So Pulse could plan work and could not do any.

**What "running a derivation" means here, and what it deliberately does not.**
Both classes the gate lets through unattended are executed the same way today —
invalidate the affected concepts' embeddings and rebuild them:

* `safe_refresh` — the source's values changed. Concepts are unchanged, but
  anything derived FROM them is stale. Re-embedding is the complete answer, and
  nothing is proposed because nothing about the meaning changed.
* `proposal_only` — new material arrived, and re-embedding is **not** the
  complete answer: a new column may warrant a concept that does not exist yet,
  and no amount of re-embedding will discover one. Running the ontology engine
  here is possible and is deliberately NOT done — it is a model call inside a
  background sweep with no human watching, and the resulting proposals would
  accumulate in a queue nobody opened. So this class currently gets the refresh
  half only, and the proposing half still happens from a build.

  That is a real gap, stated rather than papered over: the class is correctly
  identified and its consequence is under-served. Closing it means a
  `synthesis` job kind the worker can claim, which is the same seam
  `run_build` already occupies.

`review_required` and `blocked` are never claimed here at all: they are `gated`,
and `ck_helix_derivation_jobs_meaning_waits_for_a_human` refuses to let one
reach `completed` without naming the decision that released it. The database
enforces the rule; this module never has to remember it.

**Selective, which is the entire point.** Re-embedding the whole lake on every
row change is a nightly rebuild wearing a different name. The job carries
`affected_concept_ids` — computed through the semantic-mapping index, narrowed
to the columns that actually moved — and only those are invalidated.
"""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING, Any

from sqlalchemy import text as sqltext

if TYPE_CHECKING:  # pragma: no cover
    from ..db.session import TenantSession

#: How many jobs one pass will run. A bound rather than "drain everything",
#: because a worker that never returns from a tick cannot heartbeat, and a
#: backlog of ten thousand jobs must not cost the lease.
MAX_JOBS_PER_PASS = 20
MAX_ATTEMPTS = 3


def run_queued(
    scoped: "TenantSession", *, lake_id: uuid.UUID | None = None,
    limit: int = MAX_JOBS_PER_PASS,
) -> dict[str, Any]:
    """Execute the derivation jobs the gate cleared. Returns what it did."""
    rows = scoped.session.execute(
        sqltext(
            """
            SELECT id, lake_id, product_id, affected_concept_ids,
                   trigger_event_ids, trigger_kind,
                   -- `connection_id` is what scopes the document re-read to the
                   -- source that actually changed. Selecting the whole lake's
                   -- documents would re-convert every file in it on any event.
                   connection_id, attempts,
                   queue_item_id
              FROM helix_derivation_jobs
             WHERE org_id = :org
               AND state = 'queued'
               AND (run_after IS NULL OR run_after <= now())
               AND (CAST(:lake AS uuid) IS NULL OR lake_id = CAST(:lake AS uuid))
             ORDER BY created_at
             -- SKIP LOCKED here too: two workers draining one tenant must not
             -- serialise behind each other, and a derivation that runs twice
             -- would re-embed the same concepts twice for no benefit.
             FOR UPDATE SKIP LOCKED
             LIMIT :lim
            """
        ),
        {"org": scoped.org_id, "lake": lake_id, "lim": limit},
    ).all()

    from . import reingest  # noqa: PLC0415

    out = {"jobs": 0, "concepts_invalidated": 0, "embedded": 0, "failed": 0,
           "retried": 0, "dead_lettered": 0,
           "synthesis_queued": 0,
           # What the source actually said this time, as opposed to what the
           # graph remembered it saying.
           "documents_reread": 0, "documents_added": 0,
           "passages_rewritten": 0,
           "documents_unreadable": 0}
    for row in rows:
        affected = [uuid.UUID(str(a)) for a in (row.affected_concept_ids or [])]
        scoped.session.execute(
            sqltext(
                "UPDATE helix_derivation_jobs "
                "   SET state = 'running', started_at = now(), "
                "       attempts = attempts + 1, updated_at = now() "
                " WHERE org_id = :o AND id = :j"
            ),
            {"o": scoped.org_id, "j": row.id},
        )

        try:
            # RE-READ THE SOURCE BEFORE REASONING ABOUT IT.
            #
            # This runs FIRST, and the order is the whole point. Invalidating,
            # re-embedding and re-proposing all read `helix_passages`, and until
            # now nothing on the Pulse path ever refreshed them — so an edited
            # policy produced a review item, an invalidation and a synthesis job
            # that all operated on the text of the OLD document. The chain
            # looked complete and ended in the wrong place.
            reread = reingest.refresh(
                scoped, lake_id=row.lake_id, connection_id=row.connection_id,
                event_ids=[uuid.UUID(str(value))
                           for value in (row.trigger_event_ids or [])],
            )
            out["documents_reread"] += reread["documents"]
            out["documents_added"] += reread.get("new_documents", 0)
            out["passages_rewritten"] += reread["passages"]
            out["documents_unreadable"] += reread["failed"]
            if reread["failed"]:
                raise RuntimeError(
                    f"{reread['failed']} document evidence application(s) "
                    "failed; the derivation remains retryable."
                )

            invalidated = _invalidate(scoped, concept_ids=affected)
            # One discovery event can feed a shared lake layer or several
            # product-specific source bindings. Embed every scope in which the
            # document ingester actually wrote, plus the derivation's own
            # scope. New documents have no vector to invalidate; embedding's
            # "missing vector" query picks them up naturally.
            touched_scopes: set[uuid.UUID | None] = {row.product_id}
            for value in reread.get("product_ids") or []:
                touched_scopes.add(uuid.UUID(value) if value else None)
            embedded = sum(
                _reembed(scoped, lake_id=row.lake_id, product_id=product_id)
                for product_id in touched_scopes
            )

            # `proposal_only` gets its other half: re-embedding cannot discover
            # a concept that does not exist, and a new column is exactly when
            # one might be warranted. Queued as a JOB rather than run here — the
            # engine makes model calls that take minutes, and holding the sweep
            # would put every other tenant's derivation behind one lake's
            # synthesis.
            #
            # `schema_drift` is the trigger the planner writes for meaning-level
            # buckets; a `change_event` bucket is values moving and needs no new
            # proposals.
            if row.trigger_kind == "schema_drift":
                from ..build.synthesis_job import enqueue_for  # noqa: PLC0415

                for product_id in touched_scopes:
                    queued = enqueue_for(
                        scoped, lake_id=row.lake_id, product_id=product_id,
                        reason=f"derivation {row.id}: the estate grew",
                    )
                    if queued is not None:
                        out["synthesis_queued"] += 1

            scoped.session.execute(
                sqltext(
                    "UPDATE helix_derivation_jobs "
                    "   SET state = 'completed', finished_at = now(), "
                    "       run_after = NULL, error = NULL, updated_at = now() "
                    " WHERE org_id = :o AND id = :j"
                ),
                {"o": scoped.org_id, "j": row.id},
            )
            out["jobs"] += 1
            out["concepts_invalidated"] += invalidated
            out["embedded"] += embedded
        except Exception as exc:  # noqa: BLE001
            # Transient source/model failures are retried with a short,
            # increasing backoff.  Previously the comment called the work
            # retryable while state='failed' made it permanently unclaimable.
            # After three attempts it remains as an explicit dead letter for an
            # operator; it never disappears and never claims success.
            attempts = int(row.attempts or 0) + 1
            retry = attempts < MAX_ATTEMPTS
            scoped.session.execute(
                sqltext(
                    "UPDATE helix_derivation_jobs "
                    "   SET state = :state, finished_at = CASE WHEN :retry "
                    "         THEN NULL ELSE now() END, "
                    "       started_at = CASE WHEN :retry THEN NULL ELSE started_at END, "
                    "       run_after = CASE WHEN :retry THEN now() + "
                    "         make_interval(secs => :delay) ELSE NULL END, "
                    "       dead_lettered_at = CASE WHEN :retry THEN NULL ELSE now() END, "
                    "       error = :e, updated_at = now() "
                    " WHERE org_id = :o AND id = :j"
                ),
                {"o": scoped.org_id, "j": row.id,
                 "state": "queued" if retry else "failed", "retry": retry,
                 "delay": 30 * attempts,
                 "e": f"{type(exc).__name__}: {exc}"[:400]},
            )
            out["failed"] += 1
            out["retried" if retry else "dead_lettered"] += 1

    return out


def decide_gated(
    scoped: "TenantSession", *, queue_item_id: uuid.UUID, approved: bool,
    reason: str,
) -> int:
    """Release or terminate every derivation waiting on one human decision.

    The review queue may deduplicate several events into one item.  Updating by
    ``queue_item_id`` therefore deliberately releases all jobs that were
    waiting on that exact question.  Approval queues work for the durable
    sweep; it never executes model or source work in the user's HTTP request.
    """
    result = scoped.session.execute(
        sqltext(
            "UPDATE helix_derivation_jobs "
            "   SET state = :state, run_after = NULL, "
            "       finished_at = CASE WHEN :approved THEN NULL ELSE now() END, "
            "       error = :error, updated_at = now() "
            " WHERE org_id = :org AND queue_item_id = :item AND state = 'gated'"
        ),
        {
            "org": scoped.org_id,
            "item": queue_item_id,
            "state": "queued" if approved else "failed",
            "approved": approved,
            "error": None if approved else f"Steward rejected refresh: {reason}"[:400],
        },
    )
    return result.rowcount or 0


def _invalidate(scoped: "TenantSession", *, concept_ids: list[uuid.UUID]) -> int:
    """Close the current embedding row for each affected concept.

    **Bitemporally closed, not deleted.** `recorded_to` is what the rest of this
    schema uses to retire a row, and an as-of query asking what the lake believed
    last Tuesday must still find the vector that answered then. Deleting would
    make the history unreconstructible to save a row.

    Retrieval reads `recorded_to IS NULL`, so a closed vector stops being served
    immediately — the concept is simply unindexed until `_reembed` runs, which
    is the honest state: its text changed and its vector has not caught up.
    """
    if not concept_ids:
        return 0
    return scoped.session.execute(
        sqltext(
            "UPDATE helix_concept_embeddings "
            "   SET recorded_to = now(), updated_at = now() "
            " WHERE org_id = :o AND concept_id = ANY(:ids) "
            "   AND recorded_to IS NULL"
        ),
        {"o": scoped.org_id, "ids": concept_ids},
    ).rowcount or 0


def _reembed(scoped: "TenantSession", *, lake_id, product_id) -> int:
    """Re-embed what now has no vector — which is exactly what was invalidated.

    `embedding_job.run` already embeds "everything in this scope with no vector
    yet", so invalidation and re-embedding compose without a second selective
    path to keep in step with the first. Reusing it also means the derivation
    and a build produce byte-identical vectors, because they call one function.
    """
    from ..graph import embedding_job  # noqa: PLC0415

    result = embedding_job.run(
        scoped, lake_id=lake_id, product_id=product_id, limit=2000
    )
    if getattr(result, "error", None):
        # A model that is unreachable is a REPORTED failure, never a silent
        # skip: the concepts are already unindexed at this point, and pretending
        # the pass succeeded would leave retrieval quietly worse with a
        # completed job saying otherwise.
        raise RuntimeError(f"re-embedding failed: {result.error}")
    return getattr(result, "embedded", 0) or 0
