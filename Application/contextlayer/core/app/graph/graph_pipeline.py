"""One graph, built from every kind of source, each contributing what it can.

**A source's kind decides what it may put in the graph, and the rule is one
sentence:** a system that holds its own records keeps them; a document has no
system to keep them in.

    A DATABASE contributes CONTEXT.   Entity types, grounded in the tables and
                                      columns that realise them, joined by the
                                      foreign keys the database itself declares.
                                      Its rows stay where they are — the graph
                                      says which table to ask.

    A DOCUMENT contributes RECORDS.   The entities and relationships stated in
                                      its text, extracted under the same frozen
                                      ontology. There is no schema to point at,
                                      so the content is the evidence.

Both land in one graph under one `graph_id`, sharing one ontology, in three
layers that stay distinguishable: `:HelixEntity` is the meaning, `:HelixSource`
the physical, `:HelixInstance` the records.

**Routing is per OBJECT, never per connector.** A filesystem connection holding
CSVs and PDFs contributes both kinds, and a rule written per connector would
send its PDFs down the schema path and find no columns. Deciding on the
discovered object's own kind is also what makes this generic: a connector added
next year is routed correctly without this file knowing it exists.

**Scale is bounded by the right thing in each half.** The context half is
deterministic, model-free and proportional to SCHEMA size — a billion-row table
is one node. The records half is proportional to document volume and is the only
part that costs model calls, batched and retried. A deployment that connects
only databases therefore builds its whole graph without a model at all.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any, Callable

from sqlalchemy import text as sqltext

if TYPE_CHECKING:  # pragma: no cover
    from ..db.session import TenantSession

#: Object kinds whose content is prose rather than rows.
#:
#: Taken from `autopilot.compose.DOCUMENT_KINDS` at call time rather than copied,
#: so a kind added there is routed correctly here without anyone remembering
#: this module exists. The fallback exists only for the case where that import
#: moves; a stale copy that silently mis-routes would be worse than a small
#: duplicated set.
_DOCUMENT_FALLBACK = frozenset({"text", "document", "pdf", "email", "html", "markdown"})


def document_kinds() -> frozenset[str]:
    try:
        from ..autopilot.compose import DOCUMENT_KINDS

        return frozenset(DOCUMENT_KINDS) | _DOCUMENT_FALLBACK
    except Exception:  # noqa: BLE001 - routing must not depend on an import
        return _DOCUMENT_FALLBACK


#: Connector kinds that are a place to WRITE a graph, not a place to read from.
#:
#: The catalogue is a flat list of active connections, so a Neo4j target sits in
#: the source picker beside the databases and file stores — and gets counted in
#: "2 sources", which invites an operator to bind the very store the graph is
#: written to as an input to itself. It has no discoverable objects, so binding
#: it produces a product that reads nothing and says nothing about why.
GRAPH_TARGET_KINDS = frozenset({"neo4j"})


def survey(scoped: "TenantSession", *, product_id) -> dict[str, Any]:
    """What this product's sources can contribute, before anything is built.

    Answered from the catalogue alone so a screen can tell an operator what a
    build will do — and, more usefully, what it will NOT. "No documents" and
    "no tables" are different situations with different remedies, and a single
    object count distinguishes neither.

    **Four situations used to render as one number.** "Nothing chosen",
    "chosen but never discovered", "genuinely empty" and "the resolver raised
    and we caught it" all arrived at the screen as `documents: 0`, which is the
    exact failure this module's docstrings warn about everywhere else: a zero
    that means *I could not tell* is worse than an error, because it reads as a
    fact. Each now travels as itself, and `error` is never silently a count.
    """
    from ..api.product_routes import _resolve_sources

    empty: dict[str, Any] = {
        "structured": 0, "documents": 0, "by_kind": {}, "passages": 0,
        "chosen": 0, "available": 0, "undiscovered": [], "error": None,
    }
    if not product_id:
        return empty

    try:
        rows, selection = _resolve_sources(scoped, product_id)
    except Exception as exc:  # noqa: BLE001 - reported, never rendered as zero
        return {**empty, "error": f"Could not resolve this product's sources: {exc}"}

    # The shelf, minus the stores that are a destination rather than an input.
    offerable = [r for r in rows if (r.connector_kind or "") not in GRAPH_TARGET_KINDS]
    bound = selection["bound_ids"]
    chosen = [r for r in offerable if r.id in bound]

    result = {
        **empty,
        "chosen": len(chosen),
        "available": len(offerable),
        # Chosen, but discovery has never looked at it. The remedy is a scan,
        # not a different selection — and those are opposite actions.
        "undiscovered": [r.name for r in chosen if not r.objects],
    }
    if not chosen:
        return result

    docs = document_kinds()
    by_kind: dict[str, int] = {}
    structured = documents = 0
    for r in scoped.session.execute(
        sqltext(
            "SELECT o.object_kind, count(*) AS n "
            "  FROM helix_discovered_objects o "
            " WHERE o.org_id = helix_current_org() AND o.disappeared_at IS NULL "
            "   AND o.connection_id = ANY(:conns) "
            " GROUP BY o.object_kind"
        ),
        {"conns": [r.id for r in chosen]},
    ).all():
        kind = (r.object_kind or "unknown").lower()
        by_kind[kind] = int(r.n)
        if kind in docs:
            documents += int(r.n)
        else:
            structured += int(r.n)

    passages = scoped.session.execute(
        sqltext(
            "SELECT count(*) FROM helix_passages p "
            "  JOIN helix_concepts c ON c.id = p.document_concept_id "
            " WHERE p.org_id = helix_current_org() "
            "   AND c.product_id IS NOT DISTINCT FROM :p"
        ),
        {"p": product_id},
    ).scalar() or 0

    return {
        **result,
        "structured": structured,
        "documents": documents,
        "by_kind": by_kind,
        "passages": int(passages),
    }


def build(
    scoped: "TenantSession",
    *,
    lake_id,
    product_id,
    policy=None,
    extract_records: bool = True,
    emit: Callable[[dict], None] | None = None,
    job_id=None,
) -> dict[str, Any]:
    """Build the whole graph: context from structured sources, records from documents.

    **The single replace lives here**, not in either stage. Each stage only adds,
    so a rebuild clears the graph exactly once and the meaning layer is in place
    before the records layer tries to link to it. Two stages that each cleared
    the graph would leave whichever ran second as the only survivor.

    Stages are independent: a failure to extract records leaves the context
    layer standing and says so, because a context graph without its records is
    still a useful answer to "what does this estate mean" and pretending
    otherwise would throw away work that succeeded.
    """
    from ..compile import neo4j_store
    from . import graph_context, graph_ontology as go

    say = emit or (lambda _: None)
    policy = policy or graph_context.SCHEMA_ONLY

    ontology = go.live(scoped, lake_id=lake_id, product_id=product_id)
    if ontology is None:
        raise graph_context.ContextBuildError("There is no ontology for this product yet.")
    if ontology["state"] != "frozen":
        raise graph_context.ContextBuildError(
            "The ontology must be frozen before the graph can be built.",
            problems=[
                "Freezing is the point at which somebody takes responsibility "
                "for what the graph will assert."
            ],
        )

    store = neo4j_store.open_store(scoped)
    if store is None:
        raise graph_context.ContextBuildError("No active Neo4j connection is registered.")
    ok, why = store.available()
    if not ok:
        raise graph_context.ContextBuildError("Neo4j is not reachable.", problems=[why or ""])

    graph_id = ontology["graph_id"]
    scope = neo4j_store.scope_key(lake_id, product_id)
    inventory = survey(scoped, product_id=product_id)
    say({"phase": "SURVEY", "graph_id": graph_id, **inventory})

    # THE ONE REPLACE. Everything after this only adds.
    removed = store.drop_graph(scope, graph_id)
    say({"phase": "REPLACE", "removed": removed})

    # ---- context, from whatever holds a schema -------------------------------
    context_stats = graph_context.build(
        scoped, lake_id=lake_id, product_id=product_id, policy=policy,
        emit=say, _replace=False,
    )

    # ---- records, from documents ---------------------------------------------
    record_stats: dict[str, Any] = {"skipped": "no documents in scope"}
    if extract_records and inventory["passages"] > 0:
        from . import graph_build

        try:
            record_stats = graph_build.build(
                scoped, lake_id=lake_id, product_id=product_id, emit=say, job_id=job_id
            )
        except graph_build.BuildError as exc:
            # The context layer stands. Reported as a partial build rather than
            # a failed one, because "the schema landed and the documents did
            # not" is a different situation from "nothing was built".
            record_stats = {
                "ok": False,
                "error": str(exc),
                "problems": getattr(exc, "problems", []),
            }
            say({"phase": "RECORDS", "state": "failed", "why": str(exc)[:200]})
    elif extract_records:
        say({"phase": "RECORDS", "state": "skipped", "why": "no passages in scope"})

    # ---- make it releasable and consumable -----------------------------------
    #
    # The graph is built; this is what lets the PRODUCT ship. Release builds its
    # manifest from concepts and every MCP tool a consumer knows reads them, so
    # a graph product that wrote none would freeze an empty version and expose
    # nothing — not because release rejects it, but because there would be
    # nothing there. Materialising the frozen ontology as concepts is what makes
    # `versions:freeze`, `:promote` and `search_concepts` work with no
    # Neo4j-specific code anywhere in them.
    #
    # Failure here does not fail the build: the graph is written and usable in
    # its own right, and a publish that could not run is a reason the product
    # cannot be RELEASED yet — reported, not fatal.
    publish_stats: dict[str, Any] = {}
    try:
        from .. import ledger
        from . import graph_publish

        publish_stats = graph_publish.publish(
            scoped,
            lake_id=lake_id,
            product_id=product_id,
            actor=ledger.Actor(actor_type="system", actor_id="graph_pipeline"),
            emit=say,
        )
    except Exception as exc:  # noqa: BLE001
        publish_stats = {"published": 0, "error": str(exc)[:300]}
        say({"phase": "PUBLISH", "state": "failed", "why": str(exc)[:200]})

    # ---- make it RELEASABLE, not merely built ------------------------------
    #
    # `versions:freeze` refuses a product with no `dev_manifest_digest`, and
    # nothing was producing one for a graph product. For OKF the Atlas approval
    # compiles the pack; a Neo4j product has no Atlas, so a fully built graph
    # arrived at the Release page unable to cut a candidate — with a Recompile
    # button the operator had to guess at, and a banner telling them to approve
    # something that does not exist for their method.
    #
    # The route function is CALLED rather than reimplemented: what a Dev pack
    # contains, how its digest is computed and which readiness checks run must
    # not fork by compilation method, or a graph product would be released
    # against different rules from every other product.
    #
    # Publishing to Dev is deliberately NOT done here. That step runs the
    # readiness checks and makes somebody acknowledge the advisories, which is a
    # decision a person takes on the Release page — building a graph is not
    # consent to serve it.
    pack_stats: dict[str, Any] = {}
    try:
        from ..api.steward_routes import compile_dev_pack

        pack = compile_dev_pack(product_id, scoped)
        pack_stats = {
            "manifest_digest": pack.get("manifest_digest"),
            "concepts": pack.get("concept_count"),
            "can_publish": (pack.get("readiness") or {}).get("can_publish"),
            "blocking": (pack.get("readiness") or {}).get("blocking_failures") or [],
        }
        say({"phase": "PUBLISH", "state": "packed", **pack_stats})
    except Exception as exc:  # noqa: BLE001 - a graph that built is still built
        pack_stats = {"error": str(exc)[:300]}
        say({"phase": "PUBLISH", "state": "pack_failed", "why": str(exc)[:200]})

    counts = store.counts(scope, graph_id)

    # ---- was this a whole build, or half of one? -----------------------------
    #
    # The context layer standing alone is a legitimate outcome for a
    # DATABASE-backed product: the graph holds what the estate MEANS and the
    # rows stay in the source, which is the entire design.
    #
    # It is NOT a legitimate outcome when documents were the only source.
    # There, the records ARE the graph, and what survives a failed extraction is
    # the ontology echoed into Neo4j — type nodes that were already sitting in
    # Postgres. Reporting that as a successful build is how somebody ends up
    # looking at six nodes and asking why only their ontology is in there.
    #
    # Still reported rather than raised: the schema layer is real and the
    # enrichment behind it is cached. But it must not present as a whole graph.
    records_failed = bool(record_stats) and record_stats.get("ok") is False
    documents_only = not inventory.get("structured") and bool(inventory.get("documents"))
    if not records_failed:
        status = "built"
    elif documents_only:
        status = "schema_only"
    else:
        status = "partial"

    stats = {
        "graph_id": graph_id,
        "status": status,
        "replaced": removed,
        "sources_surveyed": inventory,
        "context": {k: v for k, v in context_stats.items() if k != "unresolved"},
        "records": record_stats,
        "published": publish_stats,
        "dev_pack": pack_stats,
        "graph": counts,
    }

    scoped.session.execute(
        sqltext(
            "UPDATE helix_graph_ontologies "
            "   SET built_at = now(), build_stats = CAST(:s AS jsonb), "
            "       built_by_model = :m, updated_at = now() "
            " WHERE org_id = helix_current_org() AND id = :i"
        ),
        {
            "i": ontology["id"],
            "s": json.dumps(stats, default=str),
            "m": (record_stats or {}).get("model"),
        },
    )

    say({"phase": "DONE", "status": status, **counts})
    return {
        "ok": True,
        "unresolved_grounding": context_stats.get("unresolved", []),
        **stats,
    }
