"""Reading sources into evidence, for the Neo4j graph flow.

**Why this is its own step and its own route.** The Neo4j path asks a human to
agree an ontology BEFORE anything is built, and an ontology is proposed from
evidence — the passages of the documents in scope. But passages were only ever
written *during* a compile, so the order the flow needs was impossible: propose
needed text, and text needed a build.

This route breaks that deadlock by doing the one thing that has to happen first,
and nothing else.

**Reading is not modelling, which is why this needs no plan.** `extract()` is
plan-driven on purpose — the approved plan is the contract for what gets
MODELLED, and a compile that modelled objects the plan excluded would make the
approval gate decorative. Turning a file into passages asserts nothing: it
records what the document says, verbatim and citable. No concept is proposed, no
relationship inferred, no identity decided. So this reads, and stops.

**Nothing here is Neo4j-specific**, and it deliberately does not touch the
compilation method: it writes the same passages, on the same document concepts,
that a compile would have written. A product on any method could call it and get
the same result — the Neo4j flow is simply the one that needs it to be a
separate step.
"""

from __future__ import annotations

import json
import uuid
from types import SimpleNamespace
from typing import Any

from fastapi import APIRouter, BackgroundTasks, Depends
from pydantic import BaseModel, Field
from sqlalchemy import text as sqltext

from ..db.session import Principal, TenantSession
from ..jobs import dispatch
from .deps import get_principal, get_scoped, requires

router = APIRouter(prefix="/helix/api/v1", tags=["graph-build"])


def _product(scoped: TenantSession, product_id: uuid.UUID):
    row = scoped.session.execute(
        sqltext(
            "SELECT id, lake_id, name FROM helix_context_products "
            " WHERE id = :p AND org_id = helix_current_org()"
        ),
        {"p": product_id},
    ).mappings().first()
    if row is None:
        from ..errors import not_found

        raise not_found(what="product", key=str(product_id))
    return row


def _refused(exc: Exception):
    """An ontology or build refusal as the platform's typed envelope.

    These carry `problems` — the specific things wrong, as sentences a person
    can act on — and flattening them into one message would turn "five
    relationships point at an entity you deleted" into "invalid ontology".
    """
    from ..errors import invalid_action

    return invalid_action(
        message=str(exc),
        details={"problems": getattr(exc, "problems", [])},
    )


# --------------------------------------------------------------------------- #
#  The ontology
# --------------------------------------------------------------------------- #
class OntologyIn(BaseModel):
    """A whole ontology, as the editor holds it.

    Written whole rather than patched field-by-field: an ontology is validated
    as a unit — a relationship is only valid against the entity list it is saved
    with — so accepting a partial update would mean validating against a state
    that exists in no request.
    """

    graph_id: str = Field(min_length=1, max_length=120)
    entities: list[dict[str, Any]] = Field(default_factory=list, max_length=200)
    relationships: list[dict[str, Any]] = Field(default_factory=list, max_length=400)


@router.get("/products/{product_id}/graph/ontology")
def get_ontology(
    product_id: uuid.UUID, scoped: TenantSession = Depends(get_scoped)
) -> dict[str, Any]:
    """The live ontology, plus what the sources can contribute.

    The survey travels with it because the two questions are always asked
    together: an editor showing an ontology without saying "this product has 40
    tables and no documents" leaves the reader to guess why the graph will have
    no records in it.
    """
    from ..graph import graph_ontology as go, graph_pipeline

    product = _product(scoped, product_id)
    current = go.live(scoped, lake_id=product["lake_id"], product_id=product_id)
    return {
        "ontology": current,
        "sources": graph_pipeline.survey(scoped, product_id=product_id),
        "default_graph_id": (current or {}).get("graph_id")
        or _slug(product["name"] or "context-graph"),
    }


def _slug(text: str) -> str:
    out = "".join(ch if ch.isalnum() else "-" for ch in (text or "").lower())
    return "-".join(p for p in out.split("-") if p)[:60] or "context-graph"


@router.post(
    "/products/{product_id}/graph/ontology:propose",
    dependencies=[Depends(requires("compile.run"))],
)
def propose_ontology(
    product_id: uuid.UUID,
    body: OntologyIn | None = None,
    scoped: TenantSession = Depends(get_scoped),
    principal: Principal = Depends(get_principal),
) -> dict[str, Any]:
    """Derive a schema from this product's sources. Writes a DRAFT.

    Supersedes whatever was live, including a frozen ontology — re-proposing is
    an explicit act and the previous row is kept, so the schema a past build
    used stays readable.
    """
    from ..graph import graph_ontology as go

    product = _product(scoped, product_id)
    graph_id = (body.graph_id if body else "") or _slug(product["name"] or "")
    try:
        result = go.propose(
            scoped,
            lake_id=product["lake_id"],
            product_id=product_id,
            graph_id=graph_id,
            created_by=principal.user_id,
        )
    except go.OntologyError as exc:
        raise _refused(exc) from exc
    return {"ontology": result}


@router.put(
    "/products/{product_id}/graph/ontology",
    dependencies=[Depends(requires("concept.write"))],
)
def save_ontology(
    product_id: uuid.UUID,
    body: OntologyIn,
    scoped: TenantSession = Depends(get_scoped),
    principal: Principal = Depends(get_principal),
) -> dict[str, Any]:
    """Save an edited ontology as a draft. This is the add/modify/remove path."""
    from ..graph import graph_ontology as go

    product = _product(scoped, product_id)
    try:
        result = go.save(
            scoped,
            lake_id=product["lake_id"],
            product_id=product_id,
            graph_id=body.graph_id,
            entities=body.entities,
            relationships=body.relationships,
            created_by=principal.user_id,
        )
    except go.OntologyError as exc:
        raise _refused(exc) from exc
    return {"ontology": result}


@router.post(
    "/products/{product_id}/graph/ontology:freeze",
    dependencies=[Depends(requires("concept.write"))],
)
def freeze_ontology(
    product_id: uuid.UUID,
    scoped: TenantSession = Depends(get_scoped),
    principal: Principal = Depends(get_principal),
) -> dict[str, Any]:
    """Lock the ontology. The build refuses anything that is not frozen."""
    from ..graph import graph_ontology as go

    product = _product(scoped, product_id)
    try:
        result = go.freeze(
            scoped,
            lake_id=product["lake_id"],
            product_id=product_id,
            frozen_by=principal.user_id,
        )
    except go.OntologyError as exc:
        raise _refused(exc) from exc
    return {"ontology": result}


@router.post(
    "/products/{product_id}/graph/ontology:unfreeze",
    dependencies=[Depends(requires("concept.write"))],
)
def unfreeze_ontology(
    product_id: uuid.UUID, scoped: TenantSession = Depends(get_scoped)
) -> dict[str, Any]:
    """Back to draft, so it can be edited again.

    Available on purpose. A frozen ontology that turns out to be wrong is the
    normal case, and a gate with no way back is one people route around.
    """
    from ..graph import graph_ontology as go

    product = _product(scoped, product_id)
    return {
        "ontology": go.unfreeze(
            scoped, lake_id=product["lake_id"], product_id=product_id
        )
    }


@router.post(
    "/products/{product_id}/graph:read-sources",
    dependencies=[Depends(requires("compile.run"))],
)
def read_sources(
    product_id: uuid.UUID,
    scoped: TenantSession = Depends(get_scoped),
    principal: Principal = Depends(get_principal),
) -> dict[str, Any]:
    """Turn this product's documents into passages. Idempotent.

    Returns what it read and what it skipped, both counted, because "12
    documents, 0 read" and "0 documents" are different situations with different
    remedies and a single number tells them apart from neither.
    """
    from .. import ledger
    from ..autopilot.compose import DOCUMENT_KINDS
    from ..graph import compile_stages
    from .product_routes import product_connection_ids

    product = scoped.session.execute(
        sqltext(
            "SELECT id, lake_id FROM helix_context_products "
            " WHERE id = :p AND org_id = helix_current_org()"
        ),
        {"p": product_id},
    ).mappings().first()
    if product is None:
        from ..errors import not_found

        raise not_found(what="product", key=str(product_id))

    connection_ids = product_connection_ids(scoped, product_id)
    if not connection_ids:
        return {
            "ok": False,
            "note": (
                "No sources are chosen for this product, so there is nothing to "
                "read. Choose them in the Data Fabric first."
            ),
            "documents": 0,
            "read": 0,
            "passages": 0,
        }

    rows = scoped.session.execute(
        sqltext(
            """
            -- EVERY column `_ingest_document` reads off this row, not just the
            -- ones this route needs itself.
            --
            -- `suggested_sensitivity` was missing, and a SQLAlchemy Row raises
            -- AttributeError for a column that was never selected — five
            -- statements into the ingest, after the text had been read and the
            -- concept path built. `keep_going` then swallowed it as "the write
            -- failed", so a document that converts perfectly well produced no
            -- passages, no error on screen, and no reason anywhere.
            SELECT o.id, o.object_name, o.schema_name, o.object_kind,
                   o.suggested_sensitivity, o.content_hash,
                   c.id AS connection_id, c.name AS connection_name
              FROM helix_discovered_objects o
              JOIN helix_connections c ON c.id = o.connection_id
             WHERE o.org_id = helix_current_org()
               AND o.connection_id = ANY(:conns)
               AND o.disappeared_at IS NULL
               AND c.status = 'active'
             ORDER BY c.name, o.object_name
            """
        ),
        {"conns": connection_ids},
    ).all()

    documents = [r for r in rows if (r.object_kind or "") in DOCUMENT_KINDS]
    if not documents:
        return {
            "ok": False,
            "note": (
                f"{len(rows)} object(s) are in scope and none of them is a document. "
                "Tables are read by the build itself; only documents need this step."
            ),
            "documents": 0,
            "read": 0,
            "passages": 0,
        }

    actor = ledger.Actor(actor_type="user", actor_id=str(principal.user_id))
    scope = compile_stages.CompileScope(
        lake_id=product["lake_id"],
        product_id=product_id,
        connection_ids=connection_ids,
    )

    read = 0
    skipped = 0
    failures: list[dict[str, str]] = []
    for obj in documents:
        conn = scoped.session.execute(
            sqltext(
                "SELECT id, name, connector_kind, connector_version "
                "  FROM helix_connections WHERE id = :c"
            ),
            {"c": obj.connection_id},
        ).mappings().first()
        if conn is None:  # pragma: no cover - the join above proves it exists
            continue

        namespace = compile_stages._namespace_for(conn["name"])

        # The SAME checkpoint the compile uses, for the same reason: an
        # unchanged document costs one indexed lookup instead of a re-read.
        # Crucially it also requires passages to EXIST, so a document that was
        # catalogued but never successfully read is retried here rather than
        # being skipped forever.
        already = compile_stages._already_ingested(
            scoped, scope, namespace=namespace, obj=obj,
            content_hash=getattr(obj, "content_hash", None),
        )
        if already is not None:
            skipped += 1
            continue

        # `keep_going` for the same reason the compile uses it: on PostgreSQL a
        # raised statement aborts the whole transaction, so one unreadable file
        # would discard every document read before it.
        from ..db.session import keep_going

        # `_ingest_document` reads the connection by ATTRIBUTE (`conn.name`,
        # `conn.connector_kind`), because the compile hands it a Row. A mapping
        # would raise AttributeError partway through, after the concept path had
        # already been built — so it is adapted here rather than at the callee.
        connection = SimpleNamespace(**dict(conn))

        doc_id = None
        why = ""
        notes: list[dict[str, Any]] = []

        # **The reason is caught here, not left to `keep_going`.**
        #
        # `keep_going` logs the traceback and hands the caller a count, which is
        # right for a sweep over thousands of files and wrong for a button a
        # person just pressed. This route reported every failure as "the write
        # failed" — so an `AttributeError` five statements into the ingest
        # looked exactly like a corrupt PDF, and the screen showed neither.
        #
        # Re-raised so the savepoint still rolls back: one bad document must not
        # take the transaction, which is what `keep_going` is for.
        with keep_going(scoped, what=f"document {obj.object_name}"):
            try:
                doc_id = compile_stages._ingest_document(
                    scoped,
                    scope,
                    conn=connection,
                    obj=obj,
                    namespace=namespace,
                    actor=actor,
                    emit=notes.append,
                )
            except Exception as exc:
                why = f"{type(exc).__name__}: {exc}"[:300]
                raise

        if doc_id is None:
            failures.append(
                {"object": obj.object_name, "why": why or "the write failed"}
            )
        else:
            # Ingested but unreadable is its own outcome: the concept lands, the
            # passages do not, and reporting it as read would leave somebody
            # looking at "1 read, 0 passages" with nothing to explain the gap.
            unreadable = next(
                (n for n in notes if n.get("state") == "document_unreadable"), None
            )
            if unreadable:
                failures.append({
                    "object": obj.object_name,
                    "why": str(unreadable.get("why") or "the file could not be read"),
                })
            read += 1

    scoped.session.commit()
    scoped.renew_context()

    passages = scoped.session.execute(
        sqltext(
            "SELECT count(*) FROM helix_passages p "
            "  JOIN helix_concepts c ON c.id = p.document_concept_id "
            " WHERE p.org_id = helix_current_org() AND c.lake_id = :l "
            "   AND c.product_id IS NOT DISTINCT FROM :p"
        ),
        {"l": product["lake_id"], "p": product_id},
    ).scalar() or 0

    return {
        "ok": passages > 0,
        "documents": len(documents),
        "read": read,
        "skipped": skipped,
        "passages": int(passages),
        "failures": failures,
        "note": (
            f"{read} document(s) read, {skipped} already current. "
            f"{passages} passage(s) available to model."
            if passages
            else (
                "The documents were processed but produced no passages. Their "
                "format may need the document converter, which is not installed "
                "on this deployment."
            )
        ),
    }


# --------------------------------------------------------------------------- #
#  Building the graph
# --------------------------------------------------------------------------- #
class BuildIn(BaseModel):
    """What this build is allowed to carry into the graph.

    Every field has a safe default, so a caller that passes nothing gets the
    schema-and-semantics graph and no row data. Widening it is an explicit act,
    which is what a governance decision should be.
    """

    #: Derive table purpose, grain, column meaning and undeclared joins. Cached
    #: against a schema fingerprint, so leaving it on costs nothing on a rebuild
    #: whose schema has not moved.
    enrich_semantics: bool = True
    #: Extract records from documents. Structured sources never contribute
    #: records whatever this says — their rows stay in the source.
    extract_records: bool = True
    include_samples: bool = False
    include_reference_data: bool = False


@router.post(
    "/products/{product_id}/graph:build",
    dependencies=[Depends(requires("compile.run"))],
)
def build_graph(
    product_id: uuid.UUID,
    background: BackgroundTasks,
    body: BuildIn | None = None,
    scoped: TenantSession = Depends(get_scoped),
    principal: Principal = Depends(get_principal),
) -> dict[str, Any]:
    """Build the context graph. Returns a job id; the work runs on the server.

    **Backgrounded because the first build is the slow one.** Enrichment reads
    every table once and a large estate is minutes of model calls — held on a
    request, that is a socket timing out halfway through with the work abandoned
    and nothing to resume. On a job row a refresh loses nothing, and the rebuild
    that follows is fast because the enrichment is cached.

    Refuses BEFORE the job row exists wherever it can: an unfrozen ontology is a
    typed 4xx now rather than a job that fails a minute later, and a failure a
    caller could have been told about immediately is a worse failure.
    """
    from ..errors import invalid_action
    from ..graph import graph_ontology as go

    product = _product(scoped, product_id)
    options = body or BuildIn()

    ontology = go.live(scoped, lake_id=product["lake_id"], product_id=product_id)
    if ontology is None:
        raise invalid_action(
            message="There is no ontology for this product yet.",
            details={"problems": ["Propose one, review it, then freeze it."]},
        )
    if ontology["state"] != "frozen":
        raise invalid_action(
            message="The ontology must be frozen before the graph can be built.",
            details={
                "problems": [
                    "Freezing is the point at which somebody takes "
                    "responsibility for what the graph will assert."
                ]
            },
        )

    # Single flight. Two builds writing one graph_id would interleave a replace
    # with the other's writes, and the loser's nodes would vanish mid-run.
    live_job = scoped.session.execute(
        sqltext(
            "SELECT id, state FROM helix_jobs "
            " WHERE org_id = helix_current_org() AND kind = 'graph_build' "
            "   AND product_id = :p AND state IN ('queued','leased','running') LIMIT 1"
        ),
        {"p": product_id},
    ).mappings().first()
    if live_job is not None:
        raise invalid_action(
            message="A graph build is already running for this product.",
            details={"job_id": str(live_job["id"]), "state": live_job["state"]},
        )

    job_id = scoped.session.execute(
        sqltext(
            """
            INSERT INTO helix_jobs
                (org_id, kind, state, lake_id, product_id, phase, last_event_seq,
                 acting_user_id, payload, data_class)
            VALUES (helix_current_org(), 'graph_build', 'queued', :l, :p, 'SURVEY', 0,
                    :u, CAST(:payload AS jsonb), 'operational_metadata')
            RETURNING id
            """
        ),
        {
            "l": product["lake_id"],
            "p": product_id,
            "u": principal.user_id,
            # Everything the run needs, in the row. A worker resuming this after
            # a restart has no closure and no request context — `preferred_model`
            # especially, because a ContextVar does not survive into a background
            # task, let alone another process. A build that silently fell back to
            # the org default would produce a graph that looks fine and was
            # written by a model nobody chose.
            "payload": json.dumps(
                {
                    "graph_id": ontology["graph_id"],
                    "options": options.model_dump(),
                    "preferred_model": _preferred_model(),
                }
            ),
        },
    ).scalar_one()

    # Same transaction as the INSERT, deliberately: a dispatch row for a job
    # that rolled back is a worker claiming work that does not exist, and a job
    # with no dispatch row is work nothing will ever run. Both are silent.
    #
    # `max_attempts=1` because a retry here is not free. Record extraction is
    # minutes of model calls and is NOT cached, so a job that failed at PUBLISH
    # and retried three times would spend three times over, without anybody
    # asking for it. A build follows a human freezing an ontology; deciding to
    # pay for it again is the same person's call.
    dispatch.enqueue(
        scoped.session,
        job_id=job_id,
        org_id=scoped.org_id,
        kind="graph_build",
        max_attempts=1,
    )
    scoped.session.commit()
    scoped.renew_context()

    # The fast path. It goes through `_run_claimed`, never straight to the
    # handler, so this request and a worker cannot both run the same job — the
    # single-flight check above prevents two JOBS, not two RUNS of one job, and
    # two runs would write one graph twice from two connections.
    background.add_task(
        _run_claimed,
        org_id=scoped.org_id,
        user_id=principal.user_id,
        job_id=job_id,
    )

    return {
        "job_id": str(job_id),
        "state": "queued",
        "graph_id": ontology["graph_id"],
        "durable": True,
        "stream": f"/helix/api/v1/jobs/{job_id}/stream",
    }


def _run_claimed(*, org_id: uuid.UUID, user_id: uuid.UUID, job_id: uuid.UUID) -> None:
    """Run the build here, but only if this process wins the claim.

    The claim is the mutual exclusion between this fast path and the worker
    pool. Losing it is a NORMAL outcome — a worker got there first — and is
    logged rather than raised: the job is running, just not here.

    On failure the dispatch row is released, which is the durability the
    in-process path never had. Before this, an exception left the job `running`
    for ever with nothing able to reclaim it.
    """
    import logging  # noqa: PLC0415

    from ..db.session import get_engine  # noqa: PLC0415
    from ..graph.graph_build_job import run_graph_build  # noqa: PLC0415
    from ..jobs.worker import worker_id  # noqa: PLC0415

    log = logging.getLogger("helix.graph_build")
    me = f"api:{worker_id()}"
    engine = get_engine()
    with engine.begin() as conn:
        if not dispatch.claim_specific(conn, job_id=job_id, worker_id=me):
            log.info("graph build %s already claimed elsewhere; not running here", job_id)
            return

    try:
        run_graph_build(org_id=org_id, user_id=user_id, job_id=job_id)
    except Exception as exc:  # noqa: BLE001
        with engine.begin() as conn:
            dispatch.fail(conn, job_id=job_id, error_class=type(exc).__name__)
        raise
    else:
        with engine.begin() as conn:
            dispatch.complete(conn, job_id=job_id)


def _preferred_model() -> str | None:
    """The model the caller chose, captured while the request context still exists.

    A ContextVar does not survive into a background task, so reading it there
    would resolve to the org default and quietly ignore the picker — the same
    defect `induct.completer` documents for the lake and product ids, which is
    why those are passed explicitly too.
    """
    try:
        from ..model.selection import preferred_model

        return preferred_model.get()
    except Exception:  # noqa: BLE001
        return None


@router.get("/products/{product_id}/graph/context")
def read_graph(
    product_id: uuid.UUID,
    limit: int = 400,
    scoped: TenantSession = Depends(get_scoped),
) -> dict[str, Any]:
    """Read the built graph back, in the shape the explorer draws.

    Reports `rendered: false` for a graph that was never built, distinct from
    one built and empty — the two look identical on screen and have completely
    different remedies.
    """
    from ..compile import neo4j_store
    from ..graph import graph_ontology as go

    product = _product(scoped, product_id)
    ontology = go.live(scoped, lake_id=product["lake_id"], product_id=product_id)
    if ontology is None:
        return {"rendered": False, "nodes": [], "edges": [], "note": "no ontology yet"}

    store = neo4j_store.open_store(scoped)
    if store is None:
        return {
            "rendered": False, "nodes": [], "edges": [],
            "note": "no Neo4j connection is registered",
        }
    ok, why = store.available()
    if not ok:
        return {"rendered": False, "nodes": [], "edges": [], "note": why}

    scope = neo4j_store.scope_key(product["lake_id"], product_id)
    graph_id = ontology["graph_id"]
    nodes, edges = store.entity_graph(scope, graph_id, limit=limit)
    counts = store.counts(scope, graph_id)

    # What the LAST build concluded about itself. Read back rather than
    # recomputed, because "this graph holds only its schema" is a fact about the
    # run that produced it, and Neo4j cannot tell you why a layer is missing —
    # an empty records layer looks identical whether extraction failed, was
    # switched off, or had no documents to read.
    last: dict[str, Any] = ontology.get("build_stats") or {}
    records = last.get("records") or {}

    return {
        "rendered": bool(nodes),
        "graph_id": graph_id,
        "counts": counts,
        "status": last.get("status") or ("built" if nodes else "never_built"),
        "records_note": records.get("error") if records.get("ok") is False else None,
        "records_problems": (records.get("problems") or [])[:4],
        "built_at": ontology.get("built_at"),
        "nodes": [
            {
                "id": f"{n.get('entity_type')}:{n.get('name_key')}",
                "path": n.get("name_key"),
                "title": n.get("name"),
                "type": n.get("entity_type"),
                # Which of the three layers this node belongs to — meaning,
                # source or record. Carried through so the explorer can tell
                # them apart; a graph that drew all three identically would
                # hide the distinction it exists to show.
                "graph_layer": n.get("layer"),
                "detail": n.get("detail") or "",
                "layer": "product",
            }
            for n in nodes
        ],
        "edges": [
            {
                "from": f"{e.get('from_type')}:{e.get('from_key')}",
                "to": f"{e.get('to_type')}:{e.get('to_key')}",
                "edge_type": e.get("rel_type"),
                "family": "graph",
                "state": "accepted",
            }
            for e in edges
        ],
    }


# --------------------------------------------------------------------------- #
#  The sandbox
# --------------------------------------------------------------------------- #
class AskIn(BaseModel):
    question: str = Field(min_length=2, max_length=2000)
    limit: int = Field(default=12, ge=1, le=50)

    #: The conversation this turn belongs to. Optional: asking
    #: without one is still a valid single question, and the route
    #: opens a conversation rather than refusing.
    chat_id: uuid.UUID | None = None


@router.post(
    "/products/{product_id}/graph:ask",
    dependencies=[Depends(requires("lake.read"))],
)
def ask_graph(
    product_id: uuid.UUID,
    body: AskIn,
    scoped: TenantSession = Depends(get_scoped),
) -> dict[str, Any]:
    """Ask the built context graph. The sandbox for a Neo4j product.

    **A separate route rather than a branch inside the existing playground.**
    That endpoint runs `hybrid.ask` — governed retrieval over passages, SQL
    planning, masking — and every product on every other method depends on it
    behaving exactly as it does. Putting an `if` inside it would make the OKF
    path carry a condition it has no interest in, on the one endpoint whose
    behaviour a consumer contract already pins down.

    So the two live side by side and the screen picks. Nothing here can change
    what a non-Neo4j product does, because nothing here is reachable from one.

    Returns the CONTEXT alongside the answer: a sandbox exists to show whether
    the graph carries what an answer needs, and an answer with its sources
    hidden tests nothing.
    """
    from ..graph import graph_answer

    import time

    product = _product(scoped, product_id)
    started = time.monotonic()
    try:
        result = graph_answer.ask(
            scoped,
            lake_id=product["lake_id"],
            product_id=product_id,
            question=body.question,
            limit=body.limit,
        )
    except graph_answer.NoGraph as exc:
        from ..errors import invalid_action

        raise invalid_action(
            message=str(exc),
            details={"problems": ["Build the graph before asking it questions."]},
        ) from exc

    # ---- the turn is kept, and its EVIDENCE with it -------------------------
    #
    # Storing the answer without the context it came from would leave a
    # transcript nobody can re-examine: re-running the question does not
    # reproduce the evidence, because the graph moves underneath it.
    #
    # Recording never fails the answer. The person asked a question and got one;
    # losing the transcript is a smaller harm than turning a good answer into an
    # error, so this is reported into the payload rather than raised.
    chat_id = body.chat_id
    try:
        if chat_id is None:
            chat_id = scoped.session.execute(
                sqltext(
                    "INSERT INTO helix_graph_chats (product_id, title, created_by) "
                    "VALUES (:p, :t, :u) RETURNING id"
                ),
                {"p": product_id, "t": _chat_title(body.question), "u": _actor_id(scoped)},
            ).scalar_one()
        else:
            # A title somebody typed is never overwritten; the first question
            # only names a conversation that is still called 'New chat'.
            scoped.session.execute(
                sqltext(
                    "UPDATE helix_graph_chats SET updated_at = now(), "
                    "       title = CASE WHEN title = 'New chat' THEN :t ELSE title END "
                    " WHERE org_id = helix_current_org() AND id = :c"
                ),
                {"c": chat_id, "t": _chat_title(body.question)},
            )

        scoped.session.execute(
            sqltext(
                "INSERT INTO helix_graph_chat_turns "
                "  (chat_id, product_id, question, answer_md, context, breadth, "
                "   grounded, model, latency_ms, asked_by) "
                "VALUES (:c, :p, :q, :a, CAST(:ctx AS jsonb), :b, :g, :m, :ms, :u)"
            ),
            {
                "c": chat_id, "p": product_id,
                "q": body.question[:4000],
                "a": result.get("answer"),
                "ctx": json.dumps(result.get("context") or {}, default=str),
                "b": (result.get("context") or {}).get("breadth"),
                "g": bool(result.get("grounded", True)),
                "m": result.get("model"),
                "ms": int((time.monotonic() - started) * 1000),
                "u": _actor_id(scoped),
            },
        )
        scoped.session.commit()
        scoped.renew_context()
    except Exception as exc:  # noqa: BLE001 - see the note above
        result["transcript_error"] = str(exc)[:200]

    return {**result, "chat_id": str(chat_id) if chat_id else None}


def _chat_title(question: str) -> str:
    """A conversation names itself after the question that opened it."""
    text = " ".join((question or "").split())
    return (text[:57] + "...") if len(text) > 60 else (text or "New chat")


def _actor_id(scoped: TenantSession):
    try:
        return scoped.principal.user_id
    except Exception:  # noqa: BLE001 - authorship is not worth an error
        return None


# --------------------------------------------------------------------------- #
#  Conversations
# --------------------------------------------------------------------------- #
#
# A sandbox is used by returning to it. Without a transcript every question is
# asked into a void: you cannot compare an answer with the one before it, show a
# colleague what the graph said, or tell whether a rebuild improved anything —
# which is most of what a sandbox is FOR.
#
# Tenancy is not enforced here. Every statement carries `org_id =
# helix_current_org()` and both tables are `FORCE ROW LEVEL SECURITY`, so a
# missing predicate in this file is caught by the database rather than by
# review.


@router.get("/products/{product_id}/graph/chats")
def list_chats(
    product_id: uuid.UUID, scoped: TenantSession = Depends(get_scoped)
) -> dict[str, Any]:
    """This product's conversations, most recently used first."""
    rows = scoped.session.execute(
        sqltext(
            """
            SELECT c.id, c.title, c.created_at, c.updated_at,
                   count(t.id) AS turns,
                   max(t.created_at) AS last_asked
              FROM helix_graph_chats c
              LEFT JOIN helix_graph_chat_turns t ON t.chat_id = c.id
             WHERE c.org_id = helix_current_org() AND c.product_id = :p
             GROUP BY c.id, c.title, c.created_at, c.updated_at
             ORDER BY c.updated_at DESC
             LIMIT 200
            """
        ),
        {"p": product_id},
    ).mappings().all()
    return {"chats": [dict(r) for r in rows]}



# `lake.read` on the writes below, deliberately. A conversation is the record
# of ASKING, and `graph:ask` is itself `lake.read` — so anything stronger would
# leave a reader able to ask the graph but unable to keep or tidy the transcript
# of having done so. It is a scratchpad, not a governed artifact.
@router.post("/products/{product_id}/graph/chats", status_code=201,
             dependencies=[Depends(requires("lake.read"))])
def new_chat(
    product_id: uuid.UUID,
    body: dict[str, Any] | None = None,
    scoped: TenantSession = Depends(get_scoped),
) -> dict[str, Any]:
    """Open a conversation. Empty until something is asked in it."""
    _product(scoped, product_id)
    title = str((body or {}).get("title") or "New chat")[:120]
    chat_id = scoped.session.execute(
        sqltext(
            "INSERT INTO helix_graph_chats (product_id, title, created_by) "
            "VALUES (:p, :t, :u) RETURNING id"
        ),
        {"p": product_id, "t": title, "u": _actor_id(scoped)},
    ).scalar_one()
    scoped.session.commit()
    scoped.renew_context()
    return {"id": str(chat_id), "title": title, "turns": 0}


@router.patch("/graph/chats/{chat_id}",
              dependencies=[Depends(requires("lake.read"))])
def rename_chat(
    chat_id: uuid.UUID,
    body: dict[str, Any],
    scoped: TenantSession = Depends(get_scoped),
) -> dict[str, Any]:
    """Rename a conversation."""
    from ..errors import not_found

    title = str(body.get("title") or "").strip()[:120]
    if not title:
        from ..errors import invalid_action

        raise invalid_action(
            message="A conversation needs a name.",
            details={"problems": ["Send a non-empty `title`."]},
        )
    row = scoped.session.execute(
        sqltext(
            "UPDATE helix_graph_chats SET title = :t, updated_at = now() "
            " WHERE org_id = helix_current_org() AND id = :c RETURNING id"
        ),
        {"c": chat_id, "t": title},
    ).first()
    if row is None:
        raise not_found(what="conversation", key=str(chat_id))
    scoped.session.commit()
    scoped.renew_context()
    return {"id": str(chat_id), "title": title}


@router.delete("/graph/chats/{chat_id}", status_code=204,
               dependencies=[Depends(requires("lake.read"))])
def delete_chat(
    chat_id: uuid.UUID, scoped: TenantSession = Depends(get_scoped)
) -> None:
    """Delete a conversation and its turns.

    A hard delete, deliberately. A sandbox turn is a rehearsal against a graph
    that has since moved; keeping it superseded would preserve evidence for a
    question nobody is asking, and the turns cascade for the same reason.
    """
    from ..errors import not_found

    row = scoped.session.execute(
        sqltext(
            "DELETE FROM helix_graph_chats "
            " WHERE org_id = helix_current_org() AND id = :c RETURNING id"
        ),
        {"c": chat_id},
    ).first()
    if row is None:
        raise not_found(what="conversation", key=str(chat_id))
    scoped.session.commit()
    scoped.renew_context()


@router.get("/graph/chats/{chat_id}/turns")
def chat_turns(
    chat_id: uuid.UUID, scoped: TenantSession = Depends(get_scoped)
) -> dict[str, Any]:
    """The transcript, oldest first — the order a conversation is read in."""
    rows = scoped.session.execute(
        sqltext(
            """
            SELECT t.id, t.question, t.answer_md, t.context, t.breadth,
                   t.grounded, t.model, t.latency_ms, t.created_at
              FROM helix_graph_chat_turns t
             WHERE t.org_id = helix_current_org() AND t.chat_id = :c
             ORDER BY t.created_at
             LIMIT 500
            """
        ),
        {"c": chat_id},
    ).mappings().all()
    return {"chat_id": str(chat_id), "turns": [dict(r) for r in rows]}
