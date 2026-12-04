"""The context graph, as tools a consumer can call.

Two tools, both answering questions the base MCP catalogue cannot:

    traverse_context_graph   how things RELATE — the path between two things,
                             with the relationship names traversed.
    locate_data              where a business term actually lives — tables,
                             columns, joins, and the caveats that would make a
                             query wrong.

**Neither returns rows, and that is the contract.** A context graph holds what
the estate means and where the data is kept; `locate_data` tells a consumer
which table to query and the query goes to the source. Returning values here
would duplicate the system of record and be stale the moment it was written.

**No query language is exposed.** Handing a consumer Cypher would make the
tenant predicate, the cost ceiling and injection into consumer-facing concerns.
These take a starting point and a hop budget; the scope stays in
`neo4j_store`, where every statement carries it and none can omit it.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from sqlalchemy import text as sqltext

if TYPE_CHECKING:  # pragma: no cover
    from ..db.session import TenantSession

MAX_DEPTH = 4
MAX_RESULTS = 40


class GraphToolUnavailable(RuntimeError):
    """The product has no graph to answer from, said as a reason not an empty list."""


def _pinned_graph_id(scoped: "TenantSession", grant, live_graph_id: str) -> tuple[str, str | None]:
    """The graph a consumer should read: the version's copy, or the live one.

    **A grant pinned to a released version must not read dev.** The freeze
    snapshots the graph under a version-scoped name precisely because Neo4j
    cannot be read "as of" a timestamp the way concepts can — and that snapshot
    is worth nothing if the consumer keeps querying the name dev rebuilds into.
    A UAT consumer would then get answers from a graph nobody approved, with
    every field looking exactly as legitimate as an approved one.

    Falls back to the live graph when the snapshot is absent — a version frozen
    before snapshotting existed, or one whose copy failed. Reported alongside
    the answer rather than silently substituted, because "this is dev data" is
    something a consumer of a released product needs to be told.
    """
    version_id = getattr(grant, "product_version_id", None) if grant else None
    if not version_id:
        return live_graph_id, None

    row = scoped.session.execute(
        sqltext(
            "SELECT version, stage FROM helix_product_versions "
            " WHERE id = :v AND org_id = helix_current_org()"
        ),
        {"v": version_id},
    ).mappings().first()
    if row is None:
        return live_graph_id, None

    from ..api.release_routes import version_graph_id

    return version_graph_id(live_graph_id, row["version"]), row["version"]


def _scope_for(scoped: "TenantSession", product_id):
    """The graph this product owns, or a refusal naming what is missing.

    Three different absences — no product, no ontology, no connection — and each
    gets its own sentence. A consumer told "no results" cannot tell a product
    that models nothing from one whose graph was never built, and the remedies
    are not the same.
    """
    from ..compile import neo4j_store
    from . import graph_ontology as go

    row = scoped.session.execute(
        sqltext(
            "SELECT id, lake_id FROM helix_context_products "
            " WHERE id = :p AND org_id = helix_current_org()"
        ),
        {"p": product_id},
    ).mappings().first()
    if row is None:
        msg = "No such product."
        raise GraphToolUnavailable(msg)

    ontology = go.live(scoped, lake_id=row["lake_id"], product_id=product_id)
    if ontology is None:
        msg = (
            "This product has no context graph yet — its ontology has not been "
            "agreed. Nothing can be traversed until it is built."
        )
        raise GraphToolUnavailable(msg)

    store = neo4j_store.open_store(scoped)
    if store is None:
        msg = "No Neo4j connection is registered for this workspace."
        raise GraphToolUnavailable(msg)
    ok, why = store.available()
    if not ok:
        msg = f"The graph store is not reachable: {why}"
        raise GraphToolUnavailable(msg)

    return store, neo4j_store.scope_key(row["lake_id"], product_id), ontology


def dispatch(
    scoped: "TenantSession", *, tool: str, args: dict[str, Any], product_id, grant=None
) -> dict[str, Any]:
    """Run one graph tool. Called only for a product on the Neo4j method."""
    store, scope, ontology = _scope_for(scoped, product_id)
    graph_id, pinned_version = _pinned_graph_id(scoped, grant, ontology["graph_id"])

    # A pinned version whose snapshot is missing reads dev, and says so. Silence
    # here would let a released consumer receive unreleased data with nothing to
    # distinguish it.
    reading_live = False
    if pinned_version and store.counts(scope, graph_id)["nodes"] == 0:
        graph_id = ontology["graph_id"]
        reading_live = True

    def _stamp(payload: dict[str, Any]) -> dict[str, Any]:
        if pinned_version:
            payload["version"] = pinned_version
        if reading_live:
            payload["warning"] = (
                f"Version {pinned_version} has no graph snapshot, so this answers "
                f"from the current development graph. Re-freeze the version to "
                f"pin it."
            )
        return payload

    if tool == "traverse_context_graph":
        start = str(args.get("start") or "").strip()
        if not start:
            return {"paths": [], "note": "Give an entity type or a name to start from."}
        depth = max(1, min(int(args.get("depth", 2) or 2), MAX_DEPTH))
        paths = store.walk(scope, graph_id, start, hops=depth, limit=MAX_RESULTS)
        return _stamp({
            "graph_id": graph_id,
            "start": start,
            "depth": depth,
            "paths": [
                {
                    "from": f"{p.get('from_type')}: {p.get('from_name')}",
                    "to": f"{p.get('to_type')}: {p.get('to_name')}",
                    "hops": p.get("hops"),
                    # The route, not just the endpoint. This is the value the
                    # base catalogue cannot produce.
                    "via": p.get("via") or [],
                }
                for p in paths
            ],
            "note": (
                "Nothing connects to that in this graph."
                if not paths
                else "Each path lists the relationships traversed, in order."
            ),
        })

    if tool == "locate_data":
        from . import graph_answer

        term = str(args.get("term") or "").strip()
        if not term:
            return {"sources": [], "note": "Give a business term to locate."}
        terms = graph_answer.terms_of(term) or [term.lower()]
        found = store.search_context(scope, graph_id, terms, limit=MAX_RESULTS)
        types = [r["realises"] for r in found["sources"] if r.get("realises")]
        joins = store.joins_between(scope, graph_id, sorted(set(types)))
        return _stamp({
            "graph_id": graph_id,
            "term": term,
            "sources": [
                {
                    "table": ".".join(p for p in (s.get("schema"), s.get("table")) if p),
                    "connection": s.get("connection"),
                    "realises": s.get("realises"),
                    "columns": s.get("columns") or [],
                    "holds": s.get("purpose"),
                    "one_row_is": s.get("grain"),
                    "updates": s.get("update_pattern"),
                    "row_estimate": s.get("row_estimate"),
                    # The single most valuable field here: the fact that would
                    # have made the consumer's query wrong.
                    "caveats": s.get("caveats") or [],
                }
                for s in found["sources"]
            ],
            "joins": [
                {
                    "from": j.get("from_type"),
                    "to": j.get("to_type"),
                    "on": (
                        f"{j.get('join_left')} = {j.get('join_right')}"
                        if j.get("join_left")
                        else None
                    ),
                    "origin": j.get("origin"),
                }
                for j in joins
            ],
            "entities": [
                {"type": e.get("entity_type"), "means": e.get("description")}
                for e in found["entities"]
            ],
            "note": (
                "This is where the data lives, not the data. Query the tables "
                "above in their own system; the caveats change what the query "
                "should say."
            ),
        })

    msg = f"Unknown graph tool: {tool}"
    raise GraphToolUnavailable(msg)
