"""The authoring run: documents in, proposed instructions out.

One pass over a set of uploaded documents:

    convert -> persist as citable passages -> nine agents read them
            -> bind mentions to concepts -> supersede what they replace
            -> propose, for a human to approve

WHY CONTEXT DOCUMENTS BECOME CONCEPTS TOO
-----------------------------------------
A policy PDF could have been kept in a side table and read only by the agents.
It is stored as a **Document concept with its passages** instead, in the
product's own layer, for three reasons that all bite later:

* **Citations must resolve.** A refusal that says "HR Policy.pdf, section 4.2"
  is defensible only if that passage can be opened. One passage store, one
  resolver, one answer.
* **It belongs in the graph.** The product's own complaint was that documents
  sat unlinked; adding a second document store that is also unlinked would
  repeat it one layer up.
* **Provenance stays in one system.** Two places that both know where a
  sentence came from will disagree, and the one nobody is looking at will be
  the one that is wrong.

`purpose: context` in the frontmatter is what keeps the two READINGS apart. The
semantic build models what the enterprise IS; these documents say how it must be
ACTED ON, and running the ontology engine over them would mint Business Rules
that duplicate the artifacts this run is about to propose.

NOTHING HERE ENFORCES ANYTHING
------------------------------
Every artifact lands `proposed`. An uploaded PDF becoming live access policy
without a person agreeing is how an extraction bug becomes a disclosure.
"""
from __future__ import annotations

import logging
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable

from sqlalchemy import text as sqltext

from . import orchestrator
from . import registry

log = logging.getLogger(__name__)


def _slug(name: str) -> str:
    import re
    return re.sub(r"[^a-z0-9]+", "_", str(name).lower()).strip("_") or "document"


def start_run(scoped, *, lake_id: uuid.UUID, product_id: uuid.UUID | None,
              documents: list[str], actor: uuid.UUID | None) -> uuid.UUID:
    row = scoped.session.execute(
        sqltext(
            """
            INSERT INTO helix_context_authoring_runs
                (org_id, lake_id, product_id, state, documents, started_by)
            VALUES (helix_current_org(), :l, :p, 'running',
                    CAST(:docs AS jsonb), :who)
            RETURNING id
            """
        ),
        {"l": lake_id, "p": product_id, "docs": _json(documents), "who": actor},
    ).first()
    return row.id


def _json(value: Any) -> str:
    import json
    return json.dumps(value)


def ingest(scoped, path: Path, *, lake_id: uuid.UUID,
           product_id: uuid.UUID | None, actor) -> dict[str, Any]:
    """One document: convert, store as a concept, keep its passages citable."""
    from ..connect import documents as doc_reader
    from ..graph import passage_store
    from ..graph.repository import ConceptWrite, write_concept

    conv = doc_reader.convert(path)
    if not conv.ok:
        return {"document": path.name, "passages": 0,
                "failed": conv.failure or "Nothing could be extracted."}

    spec = ConceptWrite(
        path=f"context/documents/{_slug(path.stem)}",
        node_type="Document",
        title=path.name,
        description=(conv.passages[0].text or "")[:400] if conv.passages else None,
        frontmatter={
            # THE MARKER THAT KEEPS THE TWO READINGS APART. The semantic build
            # skips these: a policy read twice becomes a Business Rule saying
            # what an artifact already says, and a steward then has to keep two
            # copies of one sentence in step.
            "purpose": "context",
            "extraction": conv.extraction,
            "physical_source": {"object": path.name},
        },
        lifecycle="draft",
    )
    concept_id = write_concept(
        scoped, lake_id=lake_id, spec=spec, actor=actor, product_id=product_id,
        record_ledger=True, reason="Uploaded for Context Authoring.",
    )
    written = passage_store.replace_passages(
        scoped, lake_id=lake_id, product_id=product_id,
        document_concept_id=concept_id, connection_id=None,
        passages=conv.passages,
    )
    return {
        "document": path.name,
        "concept_id": str(concept_id),
        "passages": getattr(written, "written", len(conv.passages)),
        "extraction": conv.extraction,
    }


def read_passages(scoped, *, concept_ids: Iterable[uuid.UUID],
                  document_names: dict[str, str]) -> list[dict[str, Any]]:
    ids = [str(c) for c in concept_ids]
    if not ids:
        return []
    rows = scoped.session.execute(
        sqltext(
            """
            SELECT id, document_concept_id, text, section, heading_path, ordinal
              FROM helix_passages
             WHERE document_concept_id = ANY(CAST(:ids AS uuid[]))
             ORDER BY document_concept_id, ordinal
            """
        ),
        {"ids": ids},
    ).mappings().all()
    return [
        {
            "id": r["id"],
            "text": r["text"],
            "section": r["section"],
            "document": document_names.get(str(r["document_concept_id"])),
        }
        for r in rows
    ]


def run(
    scoped,
    complete: Callable[[str], Any],
    *,
    lake_id: uuid.UUID,
    product_id: uuid.UUID | None,
    paths: list[Path],
    actor,
    actor_id: uuid.UUID | None = None,
    only: Iterable[str] | None = None,
    narrate: Callable[[str, dict[str, Any]], None] | None = None,
    #: An already-created run row to write into. The background path creates it
    #: on the request thread so the caller is handed an id that exists — a row
    #: created on the worker would be one the very next poll could fail to find,
    #: which a client experiences as "the run vanished".
    run_id: uuid.UUID | None = None,
) -> dict[str, Any]:
    """Drive one authoring pass end to end.

    `narrate` receives (phase, payload) so the UI can show the orchestration as
    it happens rather than a spinner. A run that takes ninety seconds and shows
    nothing is one people reload halfway through, and a reloaded run is one
    whose partial artifacts nobody knows about.
    """
    say = narrate or (lambda *_a, **_k: None)
    if run_id is None:
        run_id = start_run(
            scoped, lake_id=lake_id, product_id=product_id,
            documents=[p.name for p in paths], actor=actor_id,
        )
    say("started", {"run_id": str(run_id), "documents": [p.name for p in paths]})

    # ---- 1 · read the documents -------------------------------------------
    ingested: list[dict[str, Any]] = []
    for path in paths:
        result = ingest(scoped, path, lake_id=lake_id, product_id=product_id,
                        actor=actor)
        ingested.append(result)
        say("document", result)

    names = {r["concept_id"]: r["document"] for r in ingested if r.get("concept_id")}
    passages = read_passages(
        scoped,
        concept_ids=[uuid.UUID(c) for c in names],
        document_names=names,
    )
    say("read", {"documents": len(names), "passages": len(passages)})

    if not passages:
        _finish(scoped, run_id, state="failed", reports={}, proposed=0,
                skipped=[], degraded="No readable text in the uploaded documents.")
        return {"run_id": str(run_id), "artifacts": [], "reports": {},
                "degraded": "No readable text in the uploaded documents."}

    # ---- 2 · the orchestrated read ----------------------------------------
    #
    # Readers, lexical binding and the synthesis pass are one declared graph —
    # see `orchestrator`. The binding step is injected rather than imported
    # there, so the graph never touches the database and this function keeps
    # the transaction.
    vocabulary = [(c["title"], uuid.UUID(c["id"]))
                  for c in registry.bindable(scoped, lake_id=lake_id,
                                             product_id=product_id)]

    def _bind(found: list) -> None:
        registry.bind(scoped, found, lake_id=lake_id, product_id=product_id)

    found = orchestrator.run(
        complete, passages, bind=_bind, vocabulary=vocabulary,
        only=only, narrate=say,
    )
    artifacts = found["artifacts"]
    unbound = [
        {"title": a.title, "mentions": [b.mention for b in a.unbound]}
        for a in artifacts if a.unbound
    ]

    # ---- 4 · persist, then close what they replace -------------------------
    ids = registry.save(scoped, artifacts, lake_id=lake_id,
                        product_id=product_id, run_id=run_id)
    closed = registry.supersede(scoped, lake_id=lake_id, product_id=product_id,
                                new_ids=ids)
    if closed:
        say("superseded", {"count": len(closed), "items": closed})

    # ---- 5 · approve what was authored, then publish it --------------------
    #
    # NO REVIEW QUEUE. Artifacts land `proposed` and this approves them in the
    # same run, then syncs, so what the readers found appears in the Atlas —
    # repository and graph — without a person ticking ninety-five boxes first.
    #
    # ONE AT A TIME THROUGH `registry.decide`, NOT ONE BULK UPDATE. Approval is
    # not a state change: `decide` REFUSES an artifact whose mentions never
    # resolved, because at runtime it could never match and approving it records
    # agreement to a control that does not exist. A bulk `UPDATE ... SET state`
    # would approve exactly those, and they are the ones worth catching.
    #
    # A REFUSAL IS REPORTED, NEVER SWALLOWED. It stays `proposed` and is named
    # in the run's narration, so "95 authored, 54 enforceable" is legible rather
    # than looking like 41 items that silently vanished.
    approved: list[uuid.UUID] = []
    unapprovable: list[dict[str, str]] = []
    for art_id in ids:
        try:
            # `actor_id`, NOT `actor`. Two actor forms travel through this
            # module and they are not interchangeable: `decide` writes a bare
            # uuid into `decided_by`, while `sync.run` below takes a
            # `ledger.Actor` that carries the KIND of actor as well as the id.
            # Passing the wrong one is a 500 several artifacts in.
            registry.decide(scoped, art_id, state="approved", actor=actor_id,
                            reason="Approved automatically by the authoring run.")
            approved.append(art_id)
        except Exception as exc:  # noqa: BLE001
            unapprovable.append({"id": str(art_id), "why": str(exc)[:180]})

    say("approved", {"approved": len(approved),
                     "unapprovable": len(unapprovable)})

    published: dict[str, Any] = {}
    if approved:
        # Sync writes the concepts and edges the Atlas reads. Without it an
        # approved artifact is enforceable and still invisible on every screen.
        from . import sync as context_sync  # noqa: PLC0415
        from .. import ledger  # noqa: PLC0415

        try:
            published = context_sync.run(
                scoped, None, lake_id=lake_id, product_id=product_id,
                # `actor` is ALREADY a `ledger.Actor` — its callers build one
                # (`_actor(principal)` / `ledger.Actor.user(...)`). Wrapping it
                # again would nest an Actor inside an Actor.
                actor=actor or ledger.Actor.process("context"),
            ) or {}
            say("published", {"concepts": published.get("concepts"),
                              "edges": published.get("edges")})
        except Exception as exc:  # noqa: BLE001
            # The artifacts ARE approved; only the projection failed. Said out
            # loud rather than failing the run, because re-syncing is cheap and
            # re-authoring is not.
            log.exception("context: sync after authoring failed")
            say("publish_failed", {"why": str(exc)[:200]})

    _finish(scoped, run_id, state="complete", reports=found.get("reports") or {},
            proposed=len(ids), skipped=unbound, degraded=found.get("degraded"))
    say("complete", {"proposed": len(ids), "superseded": len(closed),
                     "unbound": len(unbound), "approved": len(approved),
                     "unapprovable": len(unapprovable)})

    return {
        "run_id": str(run_id),
        "artifact_ids": [str(i) for i in ids],
        "approved": [str(i) for i in approved],
        "unapprovable": unapprovable,
        "published": published,
        "reports": found.get("reports") or {},
        "linked": found.get("linked") or {},
        "superseded": closed,
        "unbound": unbound,
        "documents": ingested,
    }


def _finish(scoped, run_id: uuid.UUID, *, state: str, reports: dict[str, Any],
            proposed: int, skipped: list[dict[str, Any]],
            degraded: str | None) -> None:
    scoped.session.execute(
        sqltext(
            """
            UPDATE helix_context_authoring_runs
               SET state = :s, agent_reports = CAST(:r AS jsonb),
                   artifacts_proposed = :n, skipped = CAST(:sk AS jsonb),
                   degraded = :d, finished_at = now()
             WHERE id = :i
            """
        ),
        {"s": state, "r": _json(reports), "n": proposed, "sk": _json(skipped),
         "d": degraded, "i": run_id},
    )


def latest(scoped, *, lake_id: uuid.UUID,
           product_id: uuid.UUID | None) -> dict[str, Any] | None:
    row = scoped.session.execute(
        sqltext(
            """
            SELECT id, state, documents, agent_reports, artifacts_proposed,
                   skipped, degraded, started_at, finished_at
              FROM helix_context_authoring_runs
             WHERE lake_id = :l AND product_id IS NOT DISTINCT FROM :p
             ORDER BY started_at DESC LIMIT 1
            """
        ),
        {"l": lake_id, "p": product_id},
    ).mappings().first()
    return dict(row) if row else None
