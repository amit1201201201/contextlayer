"""Staged compile: EXTRACT → RECONCILE → MEDIATE → UNIFY.

**A lake built from N sources is never merged in one blind pass.**

```
1 · EXTRACT     each source -> its own namespaced sub-ontology
                 grounding objects, entities, source-local joins
                 NO CROSS-SOURCE GUESSING AT ALL
2 · RECONCILE   matched across sub-ontologies with measured evidence
                 -> typed proposals. NEVER auto-merges
3 · MEDIATE     proposals land as decisions a human maps, defines, or parks
4 · UNIFY       approved decisions become canonical entities + bridges;
                 namespaces RETAINED underneath as grounding
```

The invariant stage 1 exists to hold: **at the end of extraction,
sub-ontologies are strangers.** No ``same_as``, no canonical entity, no
cross-source edge. A wrong guess there is invisible and permanent — nobody
reviews a merge that was never proposed.

Runs at **either scope**. A lake-scoped compile writes the shared layer
(``product_id IS NULL``); a product-scoped one writes that product's layer and
reconciles against its own plus the shared layer, never another product's.
"""
from __future__ import annotations

import re
import uuid
from urllib.parse import quote
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable, Iterable

from sqlalchemy import text as sqltext

from .naming import concept_slug

from .. import ledger
from ..db.session import TenantSession, keep_going
from ..autopilot.compose import qualified_name
from .repository import ConceptWrite, write_concept, write_edge

#: Emitted as the compile runs so the Autopilot can narrate against the plan:
#: "Plan item 4: authoring attrition metric (excluding interns) ✓".
StreamFn = Callable[[dict[str, Any]], None]


@dataclass
class CompileScope:
    """Which sources are in this run, and which layer it writes."""

    lake_id: uuid.UUID
    #: None = lake-scoped, writing the shared layer.
    product_id: uuid.UUID | None = None
    connection_ids: list[uuid.UUID] = field(default_factory=list)
    plan_id: uuid.UUID | None = None
    thread_id: uuid.UUID | None = None
    #: The compile run this scope belongs to, when there is one.
    #:
    #: Carried for the DOCUMENT INGEST QUEUE: items are keyed per run so a
    #: build reports what ITS documents did, rather than every document the
    #: connection has ever contributed. `None` is legal and means the
    #: manual path, where the queue degenerates to one durable row per
    #: document — which is still resumable, just not per-run reportable.
    job_id: uuid.UUID | None = None

    @property
    def kind(self) -> str:
        return "product" if self.product_id else "lake"


def _namespace_for(connection_name: str) -> str:
    """A namespace derived from the source, never from a hardcoded list.

    The POC keyed namespaces off a fixed tuple of prefixes and mapped them to
    literal domain names. That is exactly the static behaviour this replaces:
    the namespace comes from what was actually connected.
    """
    slug = re.sub(r"[^a-z0-9]+", "_", connection_name.lower()).strip("_")
    return slug or "source"


def _connection_resource(
    connection_id: uuid.UUID, schema_name: str | None, object_name: str
) -> str:
    """A schema-preserving provenance URI.

    Legacy bundles used ``connection://<id>/<table>`` and therefore could not
    distinguish two schemas containing the same table name.  The new form is
    ``connection://<id>/<schema>/<table>``; each path component is escaped so
    file folders and legal punctuation do not change the URI's structure.
    """
    schema = quote(str(schema_name or ""), safe="")
    obj = quote(str(object_name), safe="")
    return f"connection://{connection_id}/{schema}/{obj}"


def _table_path(namespace: str, schema_name: str | None, object_name: str) -> str:
    """A concept path that retains PostgreSQL's full object identity."""
    leaf = _slug(object_name)
    if schema_name:
        leaf = f"{_slug(schema_name)}--{leaf}"
    return f"{namespace}/tables/{leaf}"


def _document_path(namespace: str, schema_name: str | None, object_name: str) -> str:
    """A document path that does not merge equal basenames in two folders."""
    leaf = _slug(object_name)
    if schema_name:
        leaf = f"{_slug(schema_name)}--{leaf}"
    return f"{namespace}/documents/{leaf}"


#: Text beyond this lands in the concept body but is marked truncated. A concept
#: body is retrieved into a context window, and a 900-page PDF pasted whole is
#: not a concept — it is a denial of service against every answer that cites it.
#: The full text stays reachable through the source; what is stored here is the
#: citable extract.
DOC_BODY_CHARS = 60_000

#: How many leading characters the auto-summary is drawn from. Deliberately the
#: OPENING of the document rather than a model call: policy documents put their
#: scope in the first paragraph, and a deterministic extract that is sometimes
#: thin beats a generated one that is confidently wrong and cannot be re-derived.
DOC_SUMMARY_CHARS = 900


def _table_file_name(obj: Any, table: str) -> str | None:
    """The bundle filename a foreign key's target table lands in, or None.

    Concept paths are `{namespace}/tables/{schema}--{table}`, and the exporter
    appends `.md`, so a link between two tables of ONE source is just the
    sibling's filename.

    None when the target names a schema this object does not share — a
    cross-schema key is legitimate and the file may not be in this directory, so
    the relationship still renders, just without a link. A link that 404s inside
    a bundle somebody unzipped is worse than prose.
    """
    name = (table or "").strip()
    if not name:
        return None
    if "." in name:                       # already qualified: schema.table
        schema, _, bare = name.partition(".")
    else:
        schema, bare = (getattr(obj, "schema_name", None) or ""), name
    if not bare:
        return None

    # The SAME leaf `_table_path` builds, so the link and the file it points at
    # cannot drift. Deriving it a second way by hand is how a bundle comes to
    # contain links that resolve nowhere.
    leaf = _slug(bare)
    if schema:
        leaf = f"{_slug(schema)}--{leaf}"
    return f"{leaf}.md"


def _drain_documents(
    scoped: TenantSession,
    scope: "CompileScope",
    *,
    conn: Any,
    namespace: str,
    docs: list[Any],
    actor: ledger.Actor,
    emit: Callable[[dict[str, Any]], None],
) -> list[uuid.UUID]:
    """Convert every queued document, retrying what is worth retrying.

    The loop this replaces had isolation and nothing else. Here each document is
    a durable row: it survives a crash, it carries an attempt counter, and a
    failure is classified before anything decides to spend money again.

    **Why the drain is in-build rather than a separate consumer.** A document is
    not independently schedulable — it belongs to one build and dies with it —
    so a second worker process would add a topology without adding a guarantee.
    The claim uses `FOR UPDATE SKIP LOCKED` anyway, so the day one is added this
    does not need rewriting.
    """
    from . import ingest_queue  # noqa: PLC0415

    if not docs:
        return []

    job_id = getattr(scope, "job_id", None)

    ingest_queue.enqueue(
        scoped,
        lake_id=scope.lake_id, product_id=scope.product_id, job_id=job_id,
        connection_id=conn.id,
        objects=[
            {"object_id": getattr(d, "id", None), "object_name": d.object_name,
             "schema_name": getattr(d, "schema_name", None),
             "content_hash": getattr(d, "content_hash", None)}
            for d in docs
        ],
    )
    # An item left `running` by a process that died would otherwise be skipped
    # forever as in-progress, and the document would be silently absent from a
    # build that reported success.
    reclaimed = ingest_queue.reclaim_expired(
        scoped, job_id=job_id, connection_id=conn.id)
    if reclaimed:
        emit({"phase": "EXTRACT", "namespace": namespace,
              "state": "documents_reclaimed", "count": reclaimed,
              "why": "left running by a previous attempt that did not finish"})

    by_name = {d.object_name: d for d in docs}
    worker = f"extract/{scope.lake_id}"
    created: list[uuid.UUID] = []

    # Bounded by the queue itself: every pass either completes an item or
    # decrements its remaining attempts, so this cannot spin.
    while True:
        claimed = ingest_queue.claim(
            scoped, job_id=job_id, connection_id=conn.id, worker=worker, limit=1)
        if not claimed:
            break
        item = claimed[0]
        obj = by_name.get(item.object_name)
        if obj is None:
            ingest_queue.failed(
                scoped, item_id=item.id, kind="permanent",
                error="No longer in this build's plan.",
                attempts=item.attempts, max_attempts=item.max_attempts)
            continue

        # The CHECKPOINT still applies, and is checked here rather than at
        # enqueue: an unchanged document costs one indexed lookup instead of an
        # OCR pass, which is the whole point of it.
        done = _already_ingested(
            scoped, scope, namespace=namespace, obj=obj,
            content_hash=getattr(obj, "content_hash", None),
        )
        if done is not None:
            ingest_queue.succeeded(scoped, item_id=item.id, concept_id=done)
            emit({"phase": "EXTRACT", "namespace": namespace,
                  "state": "document_unchanged", "object": obj.object_name})
            created.append(done)
            continue

        doc_id, failure = None, None
        # The savepoint stays: on PostgreSQL a raised statement aborts the whole
        # transaction, so without it a failure while STORING document 780 would
        # discard the 779 that had succeeded — and would also take the queue's
        # own bookkeeping down with it.
        with keep_going(scoped, what=f"document {obj.object_name}"):
            doc_id = _ingest_document(
                scoped, scope, conn=conn, obj=obj, namespace=namespace,
                actor=actor, emit=emit,
            )

        if doc_id is not None:
            ingest_queue.succeeded(scoped, item_id=item.id, concept_id=doc_id)
            created.append(doc_id)
            continue

        # `_ingest_document` swallows a read failure into a `draft` concept and
        # returns its id, so reaching here means the WRITE failed — which is
        # infrastructure, not content, and therefore transient.
        failure = failure or "The document could not be stored."
        state = ingest_queue.failed(
            scoped, item_id=item.id,
            kind=ingest_queue.classify_failure(exc=OSError(failure)),
            error=failure, attempts=item.attempts, max_attempts=item.max_attempts,
        )
        emit({
            "phase": "EXTRACT", "namespace": namespace,
            "state": "document_retrying" if state == "pending" else "document_failed",
            "object": obj.object_name, "attempt": item.attempts,
            "of": item.max_attempts, "why": failure,
        })

    report = ingest_queue.report(scoped, job_id=job_id)
    emit({"phase": "EXTRACT", "namespace": namespace, "state": "documents_done",
          **{k: v for k, v in report.items() if k != "problems"}})
    if report["problems"]:
        emit({"phase": "EXTRACT", "namespace": namespace,
              "state": "documents_unreadable", "documents": report["problems"]})
    return created


def _already_ingested(
    scoped: TenantSession,
    scope: "CompileScope",
    *,
    namespace: str,
    obj: Any,
    content_hash: str | None,
) -> uuid.UUID | None:
    """The id of this document's concept if it is already ingested AT THIS HASH.

    The resume key for a long document build. Three conditions, all required,
    and each of them is a way the naive version would have been wrong:

    * **A hash must exist.** Without one there is no evidence the stored version
      matches the source, and skipping would silently freeze a stale document
      into every future build.
    * **The stored hash must match.** Existence alone is not enough — a
      rewritten file has the same path and different bytes, which is exactly the
      case that must NOT be skipped.
    * **Passages must exist.** A concept written by the unreadable-document path
      has no passages, and treating it as done would make a transient failure
      permanent: every later build would skip the document that failed once.

    Returns None whenever anything is uncertain, so the expensive path is the
    default and the skip is the exception.
    """
    if not content_hash:
        return None

    path = _document_path(namespace, obj.schema_name, obj.object_name)
    row = scoped.session.execute(
        sqltext(
            """
            SELECT c.id
              FROM helix_concepts c
             WHERE c.org_id = :org
               AND c.lake_id = :lake
               AND c.product_id IS NOT DISTINCT FROM :prod
               AND c.path = :path
               AND c.recorded_to IS NULL
               AND c.lifecycle <> 'draft'
               AND c.frontmatter ->> 'content_hash' = :hash
               AND EXISTS (
                     SELECT 1 FROM helix_passages p
                      WHERE p.org_id = c.org_id
                        AND p.document_concept_id = c.id
                   )
            """
        ),
        {"org": scoped.org_id, "lake": scope.lake_id, "prod": scope.product_id,
         "path": path, "hash": content_hash},
    ).first()
    return row.id if row else None


def _ingest_document(
    scoped: TenantSession,
    scope: "CompileScope",
    *,
    conn: Any,
    obj: Any,
    namespace: str,
    actor: ledger.Actor,
    emit: StreamFn,
    lifecycle: str = "active",
    concept_path: str | None = None,
) -> uuid.UUID | None:
    """Read one file's text and write it as a **Document** concept.

    Three honesty properties, each of which the earlier table-shaped path lost:

    * **An extraction failure becomes a concept that says so**, not a missing
      one. A scanned PDF with no text layer is a real thing a steward must know
      about; silently dropping it is how a lake ends up missing the document
      somebody asked about. The concept is written `draft` and carries the
      connector's own reason.
    * **The text is bounded and the truncation is stated.** No silent partial.
    * **`generated.by` names the extractor and the connector version**, so a
      library upgrade that changes extraction raises a review over the affected
      documents rather than producing hundreds of unexplained diffs.
    """
    from ..connect import get_connector, vault

    resource = f"{conn.name}:{obj.schema_name or '.'}/{obj.object_name}"
    path = concept_path or _document_path(namespace, obj.schema_name, obj.object_name)
    physical_source = {
        "connection_id": str(conn.id),
        "schema": obj.schema_name,
        "object": obj.object_name,
    }

    text = ""
    note = ""
    failure = ""
    source_path = ""
    passages: list = []
    page_count = 0
    try:
        connector = get_connector(conn.connector_kind)
        cfg = scoped.session.execute(
            sqltext("SELECT config, credential_ref FROM helix_connections WHERE id = :id"),
            {"id": conn.id},
        ).first()
        config = dict((cfg.config if cfg else None) or {})
        if cfg is not None and cfg.credential_ref:
            config |= vault.get(scoped, cfg.credential_ref)

        # `schema_name` is the FOLDER, and it has to travel with the name.
        # Without it the files connector matched on basename alone and took
        # whichever file the walk reached first, so two `policy.pdf` in
        # different folders converted the same document twice — under two
        # different concepts, each citing text the other one owned.
        for row in connector.read(
            config,
            {"object_name": obj.object_name, "schema_name": obj.schema_name},
        ):
            source_path = str(row.get("path") or "")
            text = str(row.get("text") or "")
            note = str(row.get("extraction") or "")
            if row.get("error"):
                failure = str(row["error"])
            break

        # ---- The structured converter, where a path is available ----------
        #
        # This is what turns a document into CITABLE evidence rather than one
        # opaque blob. It supersedes the connector's own text for three reasons,
        # each measured against a real customer corpus:
        #
        #   · it OCRs a scan the connector could not read at all — 0 characters
        #     from `pypdf`, 1046 from here, including the MRN;
        #   · it keeps a table bound to its headers, instead of a column-major
        #     token run in which no value can be attributed to a row;
        #   · it attaches the heading to every passage, so a clause under
        #     "4.2 Exclusions" cannot be retrieved as though it were coverage.
        #
        # The connector's text remains the fallback: a deployment without the
        # converter installed still ingests documents, and says so.
        if source_path:
            from ..connect import documents as _documents

            conversion = _documents.convert(source_path, document_title=obj.object_name)
            if conversion.ok:
                passages = conversion.passages
                page_count = conversion.page_count
                note = conversion.extraction
                text = "\n\n".join(p.text for p in passages)
                failure = ""
                emit({
                    "phase": "EXTRACT", "namespace": namespace, "state": "document_converted",
                    "object": obj.object_name, "passages": len(passages),
                    "pages": page_count, "extraction": note,
                    "ocr": conversion.used_ocr,
                })
            elif conversion.failure and not text.strip():
                # Only overwrite the failure when we have nothing else. If the
                # connector DID get text, a converter failure is a degradation,
                # not a total loss, and the text is still worth keeping.
                failure = conversion.failure
                note = conversion.extraction
    except Exception as exc:  # noqa: BLE001
        # Named, never swallowed. A compile that quietly skips a document the
        # plan promised reads as success.
        failure = f"{type(exc).__name__} while reading: {exc}"

    if not text.strip():
        emit({
            "phase": "EXTRACT", "namespace": namespace, "state": "document_unreadable",
            "object": obj.object_name,
            "why": failure or note or "No extractable text.",
        })
        body = (
            f"> **This document could not be read.**\n>\n> {failure or note or 'No extractable text.'}\n\n"
            "It is recorded here rather than omitted, so the gap is visible. "
            "Nothing was decoded with a lossy fallback — text that looks like prose "
            "and is not is worse than no text."
        )
        return write_concept(
            scoped, lake_id=scope.lake_id, product_id=scope.product_id,
            spec=ConceptWrite(
                path=path, node_type="Document", namespace=namespace,
                title=obj.object_name,
                description=f"Unreadable {obj.object_kind} in {conn.name}.",
                body_md=body,
                sensitivity=obj.suggested_sensitivity or "internal",
                # NOT active. An unreadable document must not be retrieved as
                # if it carried the policy it is named after.
                lifecycle="draft",
                connector_version=conn.connector_version,
                frontmatter={
                    "resource": resource,
                    "physical_source": physical_source,
                    "content_hash": getattr(obj, "content_hash", None),
                    "sources": [{
                        "id": f"{namespace}-{_slug(obj.object_name)}",
                        "resource": _connection_resource(
                            conn.id, obj.schema_name, obj.object_name
                        ),
                        "title": f"{conn.name} · {obj.object_name}",
                    }],
                    "extraction_failed": failure or note or "No extractable text.",
                    "generated": {
                        "by": f"process:extract/{conn.connector_kind}",
                        "at": datetime.now(timezone.utc).isoformat(),
                    },
                },
            ),
            actor=actor,
        )

    truncated = len(text) > DOC_BODY_CHARS
    body_text = text[:DOC_BODY_CHARS]

    # ---- THE DESCRIPTION, AND THE OUTLINE THE RANKER READS ---------------- #
    #
    # `text[:900]` was the description. For a policy PDF that is the cover page:
    # `HR_Policy_Handbook_2026.pdf — "PwC UK Human Resources Document reference
    # HR-2026-014 Version 3.1 Approved by…"`. It is what Atlas shows under the
    # title and what a citation preview renders, so the catalogue described
    # every document by its letterhead.
    #
    # It was also all `docs/router.py` had to rank: the PageIndex descent picks
    # sections by reading an outline, and the outline was bare heading strings.
    # For a handbook headed `4.1`, `4.2`, `4.3` the ranker chose between three
    # numbers — and answered, because models always answer. A summary per
    # section is what makes that choice mean anything; see `docs/summarize.py`.
    #
    # NON-FATAL BY CONSTRUCTION. No model bound, a refusal, unparseable output —
    # each falls back to the head-of-text description that shipped before, and
    # the document is still ingested, chunked and citable. Retrieval gets worse
    # without it; ingestion never fails because of it.
    summary = " ".join(text[:DOC_SUMMARY_CHARS].split())
    if len(text) > DOC_SUMMARY_CHARS:
        summary = summary.rsplit(" ", 1)[0] + "…"

    outline_frontmatter: dict[str, Any] | None = None
    if passages:
        from ..docs import summarize as _summarize  # noqa: PLC0415
        from .induct import completer  # noqa: PLC0415

        # Through the slot like every other model call. `None` when nothing is
        # bound, and `summarise` then returns None rather than reaching for a
        # provider nobody approved.
        describe = completer(
            scoped, "graph.induct", fallback="{}", max_tokens=2000,
            lake_id=scope.lake_id, product_id=scope.product_id,
            job_id=getattr(scope, "job_id", None),
        )
        described = _summarize.summarise(
            describe, title=obj.object_name, passages=[
                {"heading_path": p.heading_path, "section": getattr(p, "section", ""),
                 "text": p.text, "page_from": p.page_from, "page_to": p.page_to}
                for p in passages
            ],
        )
        if described is not None:
            outline_frontmatter = described.as_frontmatter()
            if described.description:
                summary = described.description
            emit({
                "phase": "EXTRACT", "namespace": namespace,
                "state": "document_summarised", "object": obj.object_name,
                "sections": len(described.sections),
                "summarised": sum(1 for s in described.sections if s.summary),
                "unsummarised": described.sections_unsummarised,
                "degraded": described.degraded or None,
            })

    body = body_text
    if truncated:
        body += (
            f"\n\n---\n\n_Truncated at {DOC_BODY_CHARS:,} of {len(text):,} characters._ "
            "The remainder is reachable through the source; this is the citable extract, "
            "and the cut is stated rather than silent."
        )

    emit({
        "phase": "EXTRACT", "namespace": namespace, "state": "document_ingested",
        "object": obj.object_name, "chars": len(text), "truncated": truncated,
        "extraction": note,
    })

    concept_id = write_concept(
        scoped, lake_id=scope.lake_id, product_id=scope.product_id,
        spec=ConceptWrite(
            path=path, node_type="Document", namespace=namespace,
            title=obj.object_name,
            description=summary,
            body_md=body,
            sensitivity=obj.suggested_sensitivity or "internal",
            # Pulse creates newly-arrived evidence as a DRAFT. It is stored,
            # searchable in Atlas and available to synthesis proposals, but a
            # released consumer cannot read it until a steward accepts it.
            lifecycle=lifecycle,
            connector_version=conn.connector_version,
            frontmatter={
                "resource": resource,
                "physical_source": physical_source,
                # A first-class citable field, rendered atop the reading view and
                # inside citation previews.
                "summary": summary,
                # THE RESUME KEY. `_already_ingested` reads this to decide
                # whether a re-run must convert this document again. Stored on
                # the concept rather than inferred, so the question "is the
                # stored version still the source's version?" is answered by a
                # recorded fact rather than by a timestamp comparison.
                "content_hash": getattr(obj, "content_hash", None),
                "extraction": {
                    "method": note or "direct read",
                    "chars": len(text),
                    "truncated": truncated,
                    "lines": len(text.splitlines()),
                },
                # WHAT KIND OF FILE THIS WAS, recorded rather than inferred from
                # the extension later. A `.xlsx` and a `.pdf` both arrive here as
                # Documents and both become citable passages, but they are not
                # the same thing and a steward looking at the catalogue is
                # entitled to see which decision was taken.
                "document_kind": (getattr(obj, "object_kind", "") or "").lower(),
                # THE OUTLINE — sections, page spans and what each one says.
                #
                # Read by `docs/router.py` at rank time (build AND ask), and by
                # the reading view. Stored on the concept rather than recomputed,
                # so the ranker and the reader are looking at one artefact rather
                # than two that can disagree. Absent when no model was bound,
                # which the router handles by ranking headings alone.
                **({"outline": outline_frontmatter} if outline_frontmatter else {}),
                "sources": [
                    {
                        "id": f"{namespace}-{_slug(obj.object_name)}",
                        "resource": _connection_resource(
                            conn.id, obj.schema_name, obj.object_name
                        ),
                        "title": f"{conn.name} · {obj.object_name}",
                    }
                ],
                "generated": {
                    "by": f"process:extract/{conn.connector_kind}",
                    "at": datetime.now(timezone.utc).isoformat(),
                },
            },
        ),
        actor=actor,
    )

    # ---- The evidence layer, written under the concept --------------------
    #
    # After the concept, never before: the passages carry a composite foreign
    # key to it, so writing them first would fail. Deliberately NOT inside a
    # nested transaction OF ITS OWN — a document whose concept lands and whose
    # passages do not is silently uncitable, and it must not look like success.
    #
    # The caller wraps this whole function in one savepoint, so that invariant
    # still holds: a passage failure rolls back this document's concept too. It
    # now costs ONE document rather than the entire stage, which is the point —
    # a build over 800 documents used to discard 779 successes because the
    # 780th could not be stored.
    if concept_id and passages:
        from . import passage_store

        result = passage_store.replace_passages(
            scoped,
            lake_id=scope.lake_id,
            product_id=scope.product_id,
            document_concept_id=concept_id,
            connection_id=conn.id,
            passages=passages,
        )
        emit({
            "phase": "EXTRACT", "namespace": namespace, "state": "passages_written",
            "object": obj.object_name, "passages": result.written,
            "replaced": result.deleted, "unchanged": result.unchanged,
        })

    return concept_id


def _plan_specs(scoped: TenantSession, plan_id: uuid.UUID, kind: str) -> list[dict[str, Any]]:
    rows = scoped.session.execute(
        sqltext("SELECT spec FROM helix_plan_items WHERE plan_id = :p AND kind = :k"),
        {"p": plan_id, "k": kind},
    ).all()
    return [r.spec or {} for r in rows]


def _planned_documents(
    scoped: TenantSession, plan_id: uuid.UUID | None
) -> set[tuple[str, str]] | None:
    """The `(source, schema.object)` pairs planned as **Documents**.

    Separate from the table allow-set because the two produce different node
    types. A file planned here is ingested for its *text*; a table planned there
    is modelled for its *shape*. One set with a flag would make it possible to
    ingest a table's rows as prose, which is not a mistake worth leaving open.
    """
    if plan_id is None:
        return None
    out: set[tuple[str, str]] = set()
    for spec in _plan_specs(scoped, plan_id, "document_taxonomy"):
        source, obj = spec.get("source"), spec.get("object")
        if source and obj:
            out.add((source, obj))
    return out


def _planned_objects(
    scoped: TenantSession, plan_id: uuid.UUID | None
) -> set[tuple[str, str]] | None:
    """The `(source, schema.object)` pairs the approved plan actually maps.

    Returns ``None`` when the run carries no plan — distinct from an empty set,
    which means *the plan mapped nothing* and must model nothing. Collapsing
    those two into one value is how "no plan" silently becomes "no limits".
    """
    if plan_id is None:
        return None

    out: set[tuple[str, str]] = set()
    for spec in _plan_specs(scoped, plan_id, "table_mapping"):
        source, obj = spec.get("source"), spec.get("object")
        if source and obj:
            out.add((source, obj))
    return out


# --------------------------------------------------------------------------- #
#  1 · EXTRACT
# --------------------------------------------------------------------------- #
def extract(
    scoped: TenantSession,
    scope: CompileScope,
    *,
    actor: ledger.Actor,
    stream: StreamFn | None = None,
) -> dict[str, Any]:
    """One namespaced sub-ontology per source. **Zero cross-source guesses.**

    Everything written here is deterministic, from the source itself: tables,
    columns, types, nullability, declared foreign keys, row-count estimates, and
    the source-local joins **the system itself declares** — safe precisely
    because they are not inferences.

    What is *not* written: any relationship between two sources. That is
    RECONCILE's job, and it produces proposals rather than facts.
    """
    emit = stream or (lambda _: None)
    created: list[uuid.UUID] = []
    namespaces: list[str] = []

    # **The approved plan is the contract, not a suggestion.**
    #
    # This stage used to model every discovered object on every bound
    # connection, which quietly broke the plan's central promise: a plan whose
    # `will_not_do` read "not modelling grades.csv, leave_policy.md" would
    # compile them anyway, as `.../tables/grades_csv`. A human approving a plan
    # and then receiving something else is worse than no plan at all — it
    # teaches people that the approval gate is decorative.
    mapped = _planned_objects(scoped, scope.plan_id)
    documents = _planned_documents(scoped, scope.plan_id)
    skipped_by_plan: list[str] = []

    connections = scoped.session.execute(
        sqltext(
            """
            SELECT id, name, connector_kind, connector_version
            FROM helix_connections
            WHERE id = ANY(:ids) AND status = 'active'
            """
        ),
        {"ids": scope.connection_ids},
    ).all()

    for conn in connections:
        ns = _namespace_for(conn.name)
        namespaces.append(ns)
        emit({"phase": "EXTRACT", "namespace": ns, "state": "started"})

        sub_id = _upsert_sub_ontology(scoped, scope, namespace=ns, connection_id=conn.id)

        objects = scoped.session.execute(
            sqltext(
                """
                SELECT id, object_kind, schema_name, object_name, columns,
                       declared_foreign_keys, row_count_estimate,
                       suggested_sensitivity,
                       -- The document CHECKPOINT key. See `_already_ingested`.
                       content_hash
                FROM helix_discovered_objects
                WHERE connection_id = :cid AND disappeared_at IS NULL
                ORDER BY object_name
                """
            ),
            {"cid": conn.id},
        ).all()

        by_object_name: dict[tuple[str, str], uuid.UUID] = {}
        #: Documents this connection contributes, collected and then drained as
        #: durable work items rather than converted inline. See the queue note
        #: at the collection point below.
        pending_docs: list[Any] = []

        for obj in objects:
            # Honour the plan. `mapped is None` means this run has no plan to
            # honour, in which case fall back to the same structural rule the
            # planner uses — tables and views only — rather than to "everything",
            # so a plan-less path can never be the permissive one.
            qualified = qualified_name(obj.schema_name, obj.object_name)

            # A file planned as a Document takes the prose path: its TEXT is
            # ingested and it becomes a `Document` concept that can be cited
            # clause by clause. Modelling it as a Source Table -- which is what
            # happened before -- produced `tables/leave_policy_md` with no text
            # in it and nothing to cite.
            if documents is not None and (conn.name, qualified) in documents:
                # ---- CHECKPOINT ------------------------------------------- #
                # A build over 800 documents that failed on 780 re-converted
                # all 780 on the next attempt, because nothing recorded that
                # they were done. Conversion is the expensive step — OCR on a
                # scanned page is seconds — so a re-run cost the whole corpus
                # again to redo one document.
                #
                # Keyed on the CONTENT hash, not on existence: a document whose
                # bytes moved must be re-read, and that is the same key Pulse
                # uses to notice a change. A source with no hash (a table, a
                # connector that cannot fingerprint cheaply) is never skipped.
                # ---- QUEUED, not looped ----------------------------------- #
                #
                # EVERY planned document goes to the queue, including ones the
                # checkpoint will skip. That is deliberate and was got wrong
                # first time: short-circuiting the checkpoint here meant an
                # unchanged corpus produced ZERO work items, so the run's report
                # described nothing at all — the report that exists to say what
                # happened to each document was empty precisely when every
                # document was fine.
                #
                # The checkpoint is applied inside the drain instead, where a
                # skip is recorded as a completed item rather than as an absence.
                pending_docs.append(obj)
                continue

            if mapped is None:
                if (obj.object_kind or "").lower() not in ("table", "base table", "view"):
                    skipped_by_plan.append(f"{conn.name}:{qualified}")
                    continue
            elif (conn.name, qualified) not in mapped:
                skipped_by_plan.append(f"{conn.name}:{qualified}")
                continue

            path = _table_path(ns, obj.schema_name, obj.object_name)
            body = _render_table_body(obj)
            concept_id = write_concept(
                scoped,
                lake_id=scope.lake_id,
                product_id=scope.product_id,
                spec=ConceptWrite(
                    path=path,
                    node_type="Source Table",
                    namespace=ns,
                    title=obj.object_name,
                    description=(
                        f"{obj.object_kind} in {conn.name}"
                        + (f".{obj.schema_name}" if obj.schema_name else "")
                    ),
                    body_md=body,
                    # PII classification is SUGGESTED at discover time and
                    # surfaced for steward confirmation. Defaulting to internal
                    # rather than public means an unclassified column fails safe.
                    sensitivity=obj.suggested_sensitivity or "internal",
                    lifecycle="active",
                    connector_version=conn.connector_version,
                    frontmatter={
                        "resource": f"{conn.name}:{obj.schema_name or ''}.{obj.object_name}",
                        "physical_source": {
                            "connection_id": str(conn.id),
                            "schema": obj.schema_name,
                            "object": obj.object_name,
                        },
                        "sources": [
                            {
                                "id": f"{ns}-{_slug(obj.object_name)}",
                                "resource": _connection_resource(
                                    conn.id, obj.schema_name, obj.object_name
                                ),
                                "title": f"{conn.name} · {obj.object_name}",
                            }
                        ],
                        "generated": {
                            "by": f"process:extract/{conn.connector_kind}",
                            "at": datetime.now(timezone.utc).isoformat(),
                        },
                    },
                ),
                actor=actor,
                reason=f"EXTRACT from {conn.name}",
            )
            created.append(concept_id)
            by_object_name[(obj.schema_name or "", obj.object_name)] = concept_id

        # ---- DRAIN THE DOCUMENT QUEUE ------------------------------------ #
        #
        # After the tables, because a document's concept may reference one and
        # the cheap deterministic work should not wait behind OCR.
        created.extend(
            _drain_documents(
                scoped, scope, conn=conn, namespace=ns, docs=pending_docs,
                actor=actor, emit=emit,
            )
        )

        # Source-local joins only. These are declared by the source, so writing
        # them is transcription rather than inference.
        #
        # Normalised, because the connectors emit TWO shapes: a hand-written one
        # gives {column, references_table, references_column}; SQLAlchemy
        # reflection gives {constrained_columns, referred_table,
        # referred_columns}. This read only the first, so every Postgres source
        # produced ZERO join edges while the Lineage tab -- which normalises --
        # showed seven from the same rows. One dataset, two readers, one of them
        # silently wrong: the compile wrote concepts and no relationships, and a
        # graph of disconnected nodes looked like a modelling problem rather
        # than a parsing bug.
        from .lineage import _normalise_fk  # noqa: PLC0415

        joins_written = 0
        for obj in objects:
            for raw_fk in (obj.declared_foreign_keys or []):
                fk = _normalise_fk(raw_fk)
                if fk is None:
                    continue
                target_schema = str(
                    raw_fk.get("referred_schema")
                    or raw_fk.get("references_schema")
                    or obj.schema_name
                    or ""
                )
                source_key = (obj.schema_name or "", obj.object_name)
                source = by_object_name.get(source_key)
                target = by_object_name.get((target_schema, fk["table"]))
                if source and target and target != source:
                    write_edge(
                        scoped,
                        lake_id=scope.lake_id,
                        product_id=scope.product_id,
                        from_id=source,
                        to_id=target,
                        edge_type="joins_via",
                        actor=actor,
                        properties={
                            "from_column": ", ".join(c["from"] for c in fk["columns"]),
                            "to_column": ", ".join(c["to"] for c in fk["columns"]),
                            "constraint": fk.get("name"),
                            "declared_by_source": True,
                        },
                    )
                    joins_written += 1
        if joins_written:
            emit({"stage": "EXTRACT", "detail":
                  f"{joins_written} join(s) written from keys the source itself declares"})

        scoped.session.execute(
            sqltext(
                "UPDATE helix_sub_ontologies SET state = 'extracted', concept_count = :n "
                "WHERE id = :id"
            ),
            {"id": sub_id, "n": len(objects)},
        )
        emit({"phase": "EXTRACT", "namespace": ns, "state": "done", "concepts": len(objects)})

    ledger.write(
        scoped, event_type="lake.extract.completed", actor=actor,
        subject_kind="lake", subject_id=scope.lake_id, lake_id=scope.lake_id,
        payload={"namespaces": namespaces, "concepts": len(created), "scope": scope.kind},
    )

    if skipped_by_plan:
        # Reported, never silent. "12 concepts written" with no mention of the
        # 5 objects deliberately left out reads as full coverage, and someone
        # will eventually ask why a table they can see is missing.
        emit(
            {
                "phase": "EXTRACT",
                "state": "skipped",
                "count": len(skipped_by_plan),
                "objects": skipped_by_plan[:20],
                "why": (
                    "not mapped by the approved plan"
                    if mapped is not None
                    else "not a table or view, and this run carries no plan"
                ),
            }
        )

    return {
        "namespaces": namespaces,
        "concepts_created": len(created),
        "objects_skipped": len(skipped_by_plan),
        "skipped_objects": skipped_by_plan[:50],
        "honoured_plan": mapped is not None,
        # The assertion the phase exists to make. A non-zero value here means
        # something guessed, and a wrong guess at this stage is permanent.
        "cross_namespace_edges": _count_cross_namespace_edges(scoped, scope),
    }


def _upsert_sub_ontology(scoped, scope: CompileScope, *, namespace: str, connection_id) -> uuid.UUID:
    existing = scoped.session.execute(
        sqltext(
            """
            SELECT id FROM helix_sub_ontologies
            WHERE lake_id = :lake AND namespace = :ns
              AND product_id IS NOT DISTINCT FROM :pid
            """
        ),
        {"lake": scope.lake_id, "ns": namespace, "pid": scope.product_id},
    ).first()
    if existing:
        return existing.id

    sub_id = uuid.uuid4()
    scoped.session.execute(
        sqltext(
            """
            INSERT INTO helix_sub_ontologies
              (id, org_id, lake_id, product_id, namespace, connection_id, state, data_class)
            VALUES (:id, :org, :lake, :pid, :ns, :cid, 'extracting', 'operational_metadata')
            """
        ),
        {"id": sub_id, "org": scoped.org_id, "lake": scope.lake_id,
         "pid": scope.product_id, "ns": namespace, "cid": connection_id},
    )
    return sub_id


def _count_cross_namespace_edges(scoped, scope: CompileScope) -> int:
    """The extraction-isolation invariant, as a number.

    Asserted by a conformance test that fails the build. It is checked here as
    well because the compile should refuse to advance rather than let MEDIATE
    present decisions that were partly made already.
    """
    return scoped.session.execute(
        sqltext(
            """
            SELECT count(*) FROM helix_edges e
            JOIN helix_concepts a ON a.id = e.from_concept_id AND a.recorded_to IS NULL
            JOIN helix_concepts b ON b.id = e.to_concept_id AND b.recorded_to IS NULL
            WHERE e.lake_id = :lake
              AND e.product_id IS NOT DISTINCT FROM :pid
              AND a.namespace IS NOT NULL AND b.namespace IS NOT NULL
              AND a.namespace <> b.namespace
            """
        ),
        {"lake": scope.lake_id, "pid": scope.product_id},
    ).scalar_one()


# --------------------------------------------------------------------------- #
#  4 · UNIFY
# --------------------------------------------------------------------------- #
def unify(
    scoped: TenantSession,
    scope: CompileScope,
    *,
    actor: ledger.Actor,
    stream: StreamFn | None = None,
) -> dict[str, Any]:
    """Approved decisions become canonical entities and bridges.

    Refuses while any proposal is unresolved — **nothing unresolved is ever
    guessed**, and advancing past an open checkpoint is the one shortcut that
    would make every earlier safeguard pointless.

    Canonical entities emerge **above** the namespaces; the namespaced originals
    survive **beneath** as grounding, so *"which system said this?"* stays
    answerable forever.
    """
    from ..errors import checkpoint_unresolved

    emit = stream or (lambda _: None)

    unresolved = scoped.session.execute(
        sqltext(
            """
            SELECT count(*) FROM helix_graph_proposals
            WHERE lake_id = :lake AND product_id IS NOT DISTINCT FROM :pid
              AND state = 'proposed'
            """
        ),
        {"lake": scope.lake_id, "pid": scope.product_id},
    ).scalar_one()

    if unresolved:
        raise checkpoint_unresolved(
            details={"unresolved_count": unresolved},
            message=(
                f"{unresolved} reconciliation proposal(s) are still open. "
                "Unification cannot proceed while any cross-source question is "
                "unsettled."
            ),
        )

    approved = scoped.session.execute(
        sqltext(
            """
            SELECT p.id, p.conflict_type, p.left_concept_id, p.right_concept_id,
                   d.decision, d.payload, p.evidence
            FROM helix_graph_proposals p
            JOIN helix_reconciliation_decisions d ON d.proposal_id = p.id
            WHERE p.lake_id = :lake AND p.product_id IS NOT DISTINCT FROM :pid
              AND p.state = 'approved'
            """
        ),
        {"lake": scope.lake_id, "pid": scope.product_id},
    ).all()

    canonical_created = 0
    bridges = 0

    for row in approved:
        # "map" means the human said these are the same thing. What that writes
        # depends on WHAT is the same: two records of one real-world entity
        # (identity) collapse to a canonical concept; a source object that means
        # the same as a standard-vocabulary concept (synonymy) gets a
        # synonym_of edge. Both are the human's settled decision drawn — nothing
        # inferred.
        approving = row.decision in ("map", "accept_synonym", "set_system_of_record")

        if row.conflict_type == "identity" and row.decision == "map":
            canonical_id = _create_canonical(scoped, scope, row, actor=actor)
            canonical_created += 1
            # Bridges, not a merge. Both originals stay, and both keep pointing
            # at the canonical concept, which is what preserves per-source
            # lineage after unification.
            for side in (row.left_concept_id, row.right_concept_id):
                if side:
                    write_edge(
                        scoped, lake_id=scope.lake_id, product_id=scope.product_id,
                        from_id=side, to_id=canonical_id, edge_type="same_as",
                        actor=actor, provenance="reconciled",
                    )
                    bridges += 1

        elif (row.conflict_type == "reference" and approving
              and row.left_concept_id and row.right_concept_id):
            # A FOREIGN KEY IS A JOIN, DRAWN IN THE DIRECTION IT RUNS.
            #
            # This used to fall through to `synonym_of` below — the same edge a
            # settled synonymy gets — which said two tables MEAN the same thing.
            # They do not: one has a column whose every value appears in a
            # column of the other, which is what `joins_via` is for and what the
            # intra-source foreign keys already use.
            #
            # Direction matters and is measured. `right_in_left = 1.0` means the
            # RIGHT side is the one doing the referencing, so the edge runs
            # right -> left, matching how a declared foreign key is drawn
            # (`payslips -> pay_grades`, never the reverse).
            evidence = row.evidence or {}
            lir = float(evidence.get("left_in_right") or 0)
            ril = float(evidence.get("right_in_left") or 0)
            if ril >= lir:
                src, dst = row.right_concept_id, row.left_concept_id
                from_col, to_col = evidence.get("right_column"), evidence.get("left_column")
            else:
                src, dst = row.left_concept_id, row.right_concept_id
                from_col, to_col = evidence.get("left_column"), evidence.get("right_column")

            write_edge(
                scoped, lake_id=scope.lake_id, product_id=scope.product_id,
                from_id=src, to_id=dst, edge_type="joins_via",
                actor=actor, provenance="reconciled",
                # The columns are the whole content of the finding. Without
                # them the bundle says two tables join and cannot say on what,
                # which is exactly the complaint that "same as" produced.
                properties={"from_column": from_col, "to_column": to_col,
                            "measured": True,
                            "left_in_right": lir, "right_in_left": ril},
            )
            bridges += 1

        elif approving and row.left_concept_id and row.right_concept_id:
            # Synonymy (and any approved cross-source equivalence): connect the
            # source object to the standard concept. This is the edge that
            # missing left the business graph 72 disconnected boxes — a
            # synonymy pair decided "map" fell through every branch and drew
            # nothing. Now `drugs → synonym_of → Drug` exists, so the graph
            # walks from your data into the pack's ontology and its inherited
            # knowledge.
            write_edge(
                scoped, lake_id=scope.lake_id, product_id=scope.product_id,
                from_id=row.left_concept_id, to_id=row.right_concept_id,
                edge_type="synonym_of", actor=actor, provenance="reconciled",
            )
            bridges += 1

        elif row.decision == "keep_distinct":
            # A semantic collision resolved by keeping them apart writes NO
            # edge. That is the correct outcome, and it is the one people
            # mistake for "nothing happened" -- the decision is recorded, and
            # the proposal will not be re-raised.
            continue

    scoped.session.execute(
        sqltext(
            "UPDATE helix_sub_ontologies SET state = 'unified' "
            "WHERE lake_id = :lake AND product_id IS NOT DISTINCT FROM :pid"
        ),
        {"lake": scope.lake_id, "pid": scope.product_id},
    )

    emit({"phase": "UNIFY", "state": "done", "canonical": canonical_created, "bridges": bridges})

    ledger.write(
        scoped, event_type="lake.unify.completed", actor=actor,
        subject_kind="lake", subject_id=scope.lake_id, lake_id=scope.lake_id,
        payload={"canonical_entities": canonical_created, "bridges": bridges,
                 "scope": scope.kind},
    )

    return {"canonical_entities": canonical_created, "bridges": bridges}


def _create_canonical(scoped, scope: CompileScope, proposal_row, *, actor) -> uuid.UUID:
    """A canonical entity **above** the namespaces (``namespace IS NULL``)."""
    left = scoped.session.execute(
        sqltext("SELECT title, path FROM helix_concepts WHERE id = :id"),
        {"id": proposal_row.left_concept_id},
    ).first()
    name = (left.title if left else None) or "Entity"
    path = f"entities/{_slug(name)}"

    return write_concept(
        scoped,
        lake_id=scope.lake_id,
        product_id=scope.product_id,
        spec=ConceptWrite(
            path=path,
            node_type="Entity",
            namespace=None,  # canonical: above the namespaces
            title=name,
            description=(
                f"Canonical {name}, bridging the source representations below. "
                "The namespaced originals are retained as grounding."
            ),
            lifecycle="active",
            frontmatter={
                "generated": {
                    "by": "process:unify",
                    "at": datetime.now(timezone.utc).isoformat(),
                },
            },
        ),
        actor=actor,
        reason=f"UNIFY from proposal {proposal_row.id}",
    )


def _render_table_body(obj) -> str:
    """Structural markdown (§4.2) — headings, lists, tables.

    A consumer walking a bundle by hand needs the structure; a model reading it
    needs it more, because prose about a schema is a lossy encoding of a schema.
    """
    lines = ["# Schema", ""]
    for col in (obj.columns or []):
        nullable = "" if col.get("nullable", True) else " · required"
        lines.append(
            f"- `{col.get('name')}` — {col.get('type', 'unknown')}{nullable}"
        )
    if obj.declared_foreign_keys:
        # NORMALISED, like the edge writer already does.
        #
        # This read `column` / `references_table` / `references_column` — the
        # hand-written connector's shape. SQLAlchemy reflection, which is what
        # every PostgreSQL source produces, emits `constrained_columns` /
        # `referred_table` / `referred_columns` instead. So every relationship
        # in every Postgres-sourced concept rendered as
        # `None → None.None (declared by the source)`.
        #
        # The identical defect was found and fixed for the join EDGES, and the
        # note above `_normalise_fk` explains why both shapes are legitimate.
        # The graph was therefore right while the document a person READS was
        # wrong — one dataset, two readers, only one of them fixed.
        from .lineage import _normalise_fk  # noqa: PLC0415

        rendered = [n for n in (_normalise_fk(f) for f in obj.declared_foreign_keys) if n]
        if rendered:
            lines += ["", "# Relationships", ""]
            for fk in rendered:
                # Composite keys are why the reflection shape carries lists: a
                # two-column foreign key is one relationship, not two.
                cols = ", ".join(c["from"] for c in fk["columns"])
                tgts = ", ".join(f"{fk['table']}.{c['to']}" for c in fk["columns"])

                # A LINK, not prose. `method_okf`'s own docstring states the
                # premise: "a relationship here is `[patients](patients.md)`
                # inside a concept's body. That is all it is." The FK block was
                # the one place that wrote a relationship as plain text, so the
                # bundle's most navigable fact — this table points at that one —
                # was the one thing a reader could not click.
                #
                # A sibling filename, because every table of one source lands in
                # the same directory. `okf.writer` resolves it, and a bundle
                # unzipped on a laptop follows it in any markdown viewer.
                target = _table_file_name(obj, fk["table"])
                lines.append(
                    f"- `{cols}` → [`{tgts}`]({target}) (declared by the source)"
                    if target else
                    f"- `{cols}` → `{tgts}` (declared by the source)"
                )
    if obj.row_count_estimate is not None:
        lines += ["", f"_Approximately {obj.row_count_estimate:,} rows at discovery._"]
    return "\n".join(lines)


def _slug(name: str) -> str:
    """One spelling, shared. See `graph/naming.concept_slug`.

    This agreed with `build/accept` and disagreed with the ontology engine, and
    agreement by coincidence is not agreement: four helpers holding the same
    regex drift the moment one is edited, which is how the hyphen/underscore
    split arose in the first place.
    """
    return concept_slug(name)
