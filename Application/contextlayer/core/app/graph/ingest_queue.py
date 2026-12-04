"""Documents as durable work items, with retry that knows what is worth retrying.

Conversion was an inline loop. `keep_going` gave it isolation — one bad document
stopped costing the whole stage — but isolation is not durability and it is not
retry:

* a transient failure on document 400 of 1,000 lost that document for the entire
  build, indistinguishable afterwards from a genuinely corrupt file;
* nothing recorded which documents failed, how many times, or why;
* a crash mid-corpus left no per-file position, only the content-hash checkpoint,
  which says "this one finished" and nothing about the rest.

**The classification is the design.** `transient` and `permanent` are not
severity labels — they decide whether the platform spends money again. A
password-protected PDF, an unsupported format and a file over the conversion cap
are facts about the document: re-reading them has a known outcome and costs OCR
time to reach it. A timeout, a dropped connection or a share that was
briefly unavailable are facts about the moment.

Getting this backwards is expensive in both directions. Treating everything as
permanent loses documents to a blip; treating everything as transient burns three
OCR passes on a corrupt scan and then loses it anyway.

**Not a second `helix_jobs`.** A document is not independently schedulable — it
belongs to exactly one build and dies with it — so items carry state, attempts
and a lease without a dispatcher of their own. The build drains its own queue.
"""

from __future__ import annotations

import logging
import uuid
from typing import TYPE_CHECKING, Any

from sqlalchemy import text as sqltext

if TYPE_CHECKING:  # pragma: no cover
    from ..db.session import TenantSession

log = logging.getLogger("helix.graph.ingest_queue")

#: Attempts per document, including the first. Three because the failure this
#: exists for is a blip: a share that is unavailable for a third attempt is
#: unavailable, and a fourth try is the build punishing itself.
MAX_ATTEMPTS = 3

#: Outcomes of `documents.convert` that are facts about the DOCUMENT. Re-reading
#: any of them has a known result, so they are never retried.
#:
#: Matched against `Conversion.extraction`, which the converter sets on every
#: refusal — a stable vocabulary, unlike the failure prose.
PERMANENT_EXTRACTIONS = frozenset({
    "unsupported",   # not a format this build can read
    "too_large",     # over the conversion cap
    "missing",       # discovery listed it; it is gone
})

#: Exception types that mean "the moment", not "the file".
_TRANSIENT_EXCEPTIONS = (
    TimeoutError, ConnectionError, BrokenPipeError, InterruptedError,
)


def classify_failure(*, extraction: str = "", exc: BaseException | None = None) -> str:
    """`transient` or `permanent`. The decision that governs the retry.

    Defaults to `permanent` for an unrecognised converter outcome and to
    `transient` for an unrecognised EXCEPTION — deliberately opposite, because
    they fail in opposite directions. A converter that refused a file made a
    decision about that file; an exception nobody anticipated is more often
    infrastructure than content, and losing a readable document to one is worse
    than paying for one extra attempt.
    """
    if extraction and extraction in PERMANENT_EXTRACTIONS:
        return "permanent"
    if exc is not None:
        if isinstance(exc, _TRANSIENT_EXCEPTIONS):
            return "transient"
        if isinstance(exc, OSError):
            # A share that vanished, a handle that closed, a disk that was
            # briefly busy. `OSError` covers all of them and is the single most
            # common shape of a recoverable ingest failure.
            return "transient"
        return "transient"
    return "permanent"


def enqueue(
    scoped: "TenantSession",
    *,
    lake_id: uuid.UUID,
    product_id: uuid.UUID | None,
    job_id: uuid.UUID | None,
    connection_id: uuid.UUID,
    objects: list[dict[str, Any]],
) -> int:
    """Record one item per planned document. Idempotent on the run.

    Returns how many items are OUTSTANDING for this connection — not how many
    rows were inserted. A re-run of the same job re-enqueues nothing and the
    caller needs the work remaining, which is a different number.
    """
    if not objects:
        return 0

    for obj in objects:
        scoped.session.execute(
            sqltext(
                """
                INSERT INTO helix_document_ingest_items
                    (org_id, job_id, lake_id, product_id, connection_id,
                     object_id, object_name, schema_name, content_hash,
                     state, max_attempts)
                VALUES (helix_current_org(), :job, :lake, :prod, :conn,
                        :oid, :name, :schema, :hash, 'pending', :maxa)
                ON CONFLICT (org_id, job_id, connection_id, object_name)
                DO UPDATE SET
                    -- A CHANGED FILE BECOMES WORK AGAIN. Without this a
                    -- document that finished in an earlier run would stay
                    -- `done` after its bytes moved, and the build would report
                    -- a corpus it had not re-read.
                    state = CASE
                        WHEN helix_document_ingest_items.content_hash
                             IS DISTINCT FROM EXCLUDED.content_hash
                        THEN 'pending'
                        ELSE helix_document_ingest_items.state
                    END,
                    attempts = CASE
                        WHEN helix_document_ingest_items.content_hash
                             IS DISTINCT FROM EXCLUDED.content_hash
                        THEN 0 ELSE helix_document_ingest_items.attempts
                    END,
                    content_hash = EXCLUDED.content_hash,
                    object_id = EXCLUDED.object_id,
                    schema_name = EXCLUDED.schema_name,
                    updated_at = now()
                """
            ),
            {
                "job": job_id, "lake": lake_id, "prod": product_id,
                "conn": connection_id, "oid": obj.get("object_id"),
                "name": obj["object_name"], "schema": obj.get("schema_name"),
                "hash": obj.get("content_hash"), "maxa": MAX_ATTEMPTS,
            },
        )

    return outstanding(scoped, job_id=job_id, connection_id=connection_id)


def outstanding(
    scoped: "TenantSession",
    *,
    job_id: uuid.UUID | None,
    connection_id: uuid.UUID | None = None,
) -> int:
    """Items still to do — `pending`, or `running` from a run that died."""
    return int(scoped.session.execute(
        sqltext(
            "SELECT count(*) FROM helix_document_ingest_items "
            " WHERE org_id = helix_current_org() "
            "   AND job_id IS NOT DISTINCT FROM :job "
            "   AND (CAST(:conn AS uuid) IS NULL OR connection_id = CAST(:conn AS uuid)) "
            "   AND state IN ('pending', 'running')"
        ),
        {"job": job_id, "conn": connection_id},
    ).scalar() or 0)


def claim(
    scoped: "TenantSession",
    *,
    job_id: uuid.UUID | None,
    connection_id: uuid.UUID,
    worker: str,
    limit: int = 1,
) -> list[Any]:
    """Take the next item(s), marking them `running`.

    `FOR UPDATE SKIP LOCKED`, the same primitive `jobs.dispatch` uses. A build
    drains its own queue today, so contention is not the reason — the reason is
    that a second process ever added must not need this rewritten, and a claim
    that is correct only because nothing else claims is a claim that breaks
    silently the day something does.
    """
    return list(scoped.session.execute(
        sqltext(
            """
            WITH next AS (
                SELECT id FROM helix_document_ingest_items
                 WHERE org_id = helix_current_org()
                   AND job_id IS NOT DISTINCT FROM :job
                   AND connection_id = :conn
                   AND state = 'pending'
                 ORDER BY created_at, id
                 LIMIT :lim
                 FOR UPDATE SKIP LOCKED
            )
            UPDATE helix_document_ingest_items i
               SET state = 'running', attempts = i.attempts + 1,
                   leased_by = :worker, started_at = COALESCE(i.started_at, now()),
                   lease_expires_at = now() + interval '30 minutes',
                   updated_at = now()
              FROM next
             WHERE i.id = next.id
         RETURNING i.id, i.object_name, i.schema_name, i.object_id,
                   i.content_hash, i.attempts, i.max_attempts
            """
        ),
        {"job": job_id, "conn": connection_id, "worker": worker, "lim": limit},
    ).all())


def succeeded(
    scoped: "TenantSession", *, item_id: uuid.UUID,
    concept_id: uuid.UUID | None, passages: int = 0,
) -> None:
    scoped.session.execute(
        sqltext(
            "UPDATE helix_document_ingest_items "
            "   SET state = 'done', concept_id = :c, passages = :p, "
            "       failure_kind = NULL, last_error = NULL, "
            "       finished_at = now(), leased_by = NULL, "
            "       lease_expires_at = NULL, updated_at = now() "
            " WHERE org_id = helix_current_org() AND id = :i"
        ),
        {"i": item_id, "c": concept_id, "p": passages},
    )


def failed(
    scoped: "TenantSession",
    *,
    item_id: uuid.UUID,
    kind: str,
    error: str,
    attempts: int,
    max_attempts: int,
) -> str:
    """Record a failure and decide what happens next. Returns the new state.

    * `permanent` → `failed` immediately, whatever the attempt count. Three OCR
      passes over a corrupt scan cost real money to reach the same answer.
    * `transient` with attempts left → back to `pending`.
    * `transient` out of attempts → `dead`, which is a different word from
      `failed` on purpose: one means the document cannot be read, the other
      means the platform stopped trying. An operator replaying a batch wants
      exactly the second set.
    """
    if kind == "permanent":
        state = "failed"
    elif attempts >= max_attempts:
        state = "dead"
    else:
        state = "pending"

    scoped.session.execute(
        sqltext(
            "UPDATE helix_document_ingest_items "
            "   SET state = :s, failure_kind = :k, last_error = :e, "
            "       finished_at = CASE WHEN :s = 'pending' THEN NULL ELSE now() END, "
            "       leased_by = NULL, lease_expires_at = NULL, updated_at = now() "
            " WHERE org_id = helix_current_org() AND id = :i"
        ),
        {"i": item_id, "s": state, "k": kind, "e": (error or "")[:1000]},
    )
    return state


def reclaim_expired(
    scoped: "TenantSession", *, job_id: uuid.UUID | None, connection_id: uuid.UUID
) -> int:
    """Return items whose lease expired to `pending`.

    This is what makes the queue survive a crash. A process that died mid-file
    left the item `running` forever; without this the next run would skip it as
    in-progress and the document would be silently absent from a build that
    reported success.
    """
    return int(scoped.session.execute(
        sqltext(
            "UPDATE helix_document_ingest_items "
            "   SET state = 'pending', leased_by = NULL, "
            "       lease_expires_at = NULL, updated_at = now() "
            " WHERE org_id = helix_current_org() "
            "   AND job_id IS NOT DISTINCT FROM :job AND connection_id = :conn "
            "   AND state = 'running' AND lease_expires_at < now()"
        ),
        {"job": job_id, "conn": connection_id},
    ).rowcount or 0)


def report(scoped: "TenantSession", *, job_id: uuid.UUID | None) -> dict[str, Any]:
    """What happened to every document in this run.

    `dead` and `failed` are reported apart because they need different actions:
    one is a document to fix, the other is a batch to replay.
    """
    rows = scoped.session.execute(
        sqltext(
            "SELECT state, count(*) AS n FROM helix_document_ingest_items "
            " WHERE org_id = helix_current_org() "
            "   AND job_id IS NOT DISTINCT FROM :job GROUP BY state"
        ),
        {"job": job_id},
    ).all()
    by_state = {r.state: int(r.n) for r in rows}

    problems = scoped.session.execute(
        sqltext(
            "SELECT object_name, state, attempts, failure_kind, last_error "
            "  FROM helix_document_ingest_items "
            " WHERE org_id = helix_current_org() "
            "   AND job_id IS NOT DISTINCT FROM :job "
            "   AND state IN ('failed', 'dead') "
            " ORDER BY object_name LIMIT 20"
        ),
        {"job": job_id},
    ).all()

    return {
        "documents": sum(by_state.values()),
        "done": by_state.get("done", 0),
        "pending": by_state.get("pending", 0),
        "running": by_state.get("running", 0),
        # Unreadable — a document to fix.
        "failed": by_state.get("failed", 0),
        # Gave up after retrying — a batch to replay.
        "dead": by_state.get("dead", 0),
        "retried": int(scoped.session.execute(
            sqltext(
                "SELECT count(*) FROM helix_document_ingest_items "
                " WHERE org_id = helix_current_org() "
                "   AND job_id IS NOT DISTINCT FROM :job AND attempts > 1"
            ),
            {"job": job_id},
        ).scalar() or 0),
        "problems": [
            {"document": p.object_name, "state": p.state, "attempts": p.attempts,
             "kind": p.failure_kind, "why": (p.last_error or "")[:200]}
            for p in problems
        ],
    }
