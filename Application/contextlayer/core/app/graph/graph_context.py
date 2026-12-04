"""Building the context layer: what exists, what it means, and where it lives.

**The graph holds CONTEXT, not data.** A context layer over a warehouse
describes its meaning — the business entities, how they relate, and the tables
and columns that realise them. It does not hold the rows. That is the property
that makes this scale: graph size tracks SCHEMA complexity, so a table with a
billion rows is one node, exactly like a table with ten. A pipeline that copied
records into the graph would grow with the data, duplicate the system of record,
and be stale the moment it finished.

So a query for *"what does a customer mean here and where is it kept"* is
answered by this graph, and a query for *"which customers churned in March"* is
answered by the database — with this graph having told the caller which tables
and columns to ask about.

**What is written**

    (:HelixEntity:Customer)-[:GROUNDED_IN]->(:HelixSource {table: 'sales.customers'})
    (:HelixEntity:Customer)-[:PLACES]->(:HelixEntity:Order)

Entities come from the frozen ontology; sources from discovery; the edge between
two entities carries the join that realises it and whether that join was
DECLARED by the database or INFERRED by a model. A context layer that cannot
tell a reader which is which has made every relationship equally trustworthy,
which is to say equally untrustworthy.

**Row data is opt-in, bounded, and off by default.** `GroundingPolicy` decides
whether representative values or small reference sets are carried as context.
The default carries neither, and the reference-data path is gated on a distinct
-value cap so a fact table cannot qualify by accident.

**Deterministic, and mostly model-free.** The build reads the frozen ontology
and the catalogue. It calls no model at all unless a policy asks it to profile
values, so a rebuild costs almost nothing and produces the same graph twice.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Callable

from sqlalchemy import text as sqltext

if TYPE_CHECKING:  # pragma: no cover
    from ..db.session import TenantSession


class ContextBuildError(RuntimeError):
    def __init__(self, message: str, *, problems: list[str] | None = None):
        super().__init__(message)
        self.problems = problems or []


@dataclass(frozen=True)
class GroundingPolicy:
    """How much of the source is carried into the graph as context.

    Deliberately a policy object rather than a boolean: deployments differ on
    what may leave the database, and that is a governance decision rather than a
    build setting. Every field has a safe default, so a caller that passes
    nothing gets the schema-only graph.
    """

    #: Derive the semantics a catalogue cannot state — table purpose and grain,
    #: column meaning, caveats, undeclared joins.
    #:
    #: **On by default, because without it this is a schema diagram.** The point
    #: of a context layer is that an agent can use the estate without opening
    #: the tables, and nothing in a catalogue says what one row IS or which
    #: status code means deleted. It reads structure only — never values — and
    #: is cached against a schema fingerprint, so it costs a model call on the
    #: first build and nothing on every rebuild until the schema moves.
    enrich_semantics: bool = True

    #: Representative values per column — `status ∈ {active, churned}`. Helps a
    #: retriever phrase a query it would otherwise guess at.
    include_samples: bool = False
    max_samples_per_column: int = 8

    #: Small reference sets as real nodes: departments, regions, categories.
    #: Fact and transaction tables must never qualify, which is what the cap
    #: below is for — it is a property of the DATA, not a list of table names
    #: somebody has to maintain.
    include_reference_data: bool = False
    max_reference_rows: int = 200

    #: Columns whose values must never be carried, whatever the policy says.
    #: Matched on the classification discovery already assigned, so this does
    #: not depend on anybody naming columns correctly by hand.
    exclude_classified: tuple[str, ...] = ("pii", "sensitive", "restricted", "secret")

    def as_dict(self) -> dict[str, Any]:
        return {
            "enrich_semantics": self.enrich_semantics,
            "include_samples": self.include_samples,
            "max_samples_per_column": self.max_samples_per_column,
            "include_reference_data": self.include_reference_data,
            "max_reference_rows": self.max_reference_rows,
        }


SCHEMA_ONLY = GroundingPolicy()


def _catalogue(scoped: "TenantSession", *, product_id) -> dict[str, dict[str, Any]]:
    """Discovered objects for this product, keyed for grounding lookups.

    Keyed on several forms of the same name — `schema.table`, `table` — because
    an ontology's grounding is written by a model or a person and will not
    reliably carry the schema. Resolving generously here is what stops a correct
    grounding being reported as a missing table.
    """
    from ..api.product_routes import product_connection_ids

    try:
        connection_ids = product_connection_ids(scoped, product_id) if product_id else None
    except Exception:  # noqa: BLE001
        connection_ids = []

    sql = (
        "SELECT c.name AS connection, o.schema_name, o.object_name, o.object_kind, "
        "       o.columns, o.declared_foreign_keys, o.row_count_estimate "
        "  FROM helix_discovered_objects o "
        "  JOIN helix_connections c ON c.id = o.connection_id "
        " WHERE o.org_id = helix_current_org() AND o.disappeared_at IS NULL "
    )
    params: dict[str, Any] = {}
    if connection_ids is not None:
        if not connection_ids:
            return {}
        sql += " AND o.connection_id = ANY(:conns) "
        params["conns"] = connection_ids

    index: dict[str, dict[str, Any]] = {}
    for r in scoped.session.execute(sqltext(sql), params).all():
        entry = {
            "connection": r.connection,
            "schema": r.schema_name,
            "table": r.object_name,
            "kind": r.object_kind,
            "columns": [
                c.get("name") for c in (r.columns or []) if isinstance(c, dict) and c.get("name")
            ],
            "column_types": {
                c.get("name"): c.get("type")
                for c in (r.columns or [])
                if isinstance(c, dict) and c.get("name")
            },
            "foreign_keys": r.declared_foreign_keys or [],
            "rows": r.row_count_estimate,
        }
        qualified = ".".join(p for p in (r.schema_name, r.object_name) if p)
        for alias in {qualified.lower(), (r.object_name or "").lower()}:
            if alias:
                index.setdefault(alias, entry)
    return index


def _resolve(grounding: dict[str, Any], catalogue: dict[str, dict[str, Any]]):
    table = (grounding.get("table") or "").strip()
    schema = (grounding.get("schema") or "").strip()
    for alias in (f"{schema}.{table}".lower().strip("."), table.lower()):
        if alias and alias in catalogue:
            return catalogue[alias]
    return None


def _enrichment(
    scoped: "TenantSession",
    *,
    ontology: dict[str, Any],
    catalogue: dict[str, dict[str, Any]],
    lake_id,
    product_id,
    enrich_semantics: bool,
    emit,
) -> dict[str, Any]:
    """The cached enrichment, re-derived only when the schema fingerprint moves."""
    from . import graph_enrich

    if not enrich_semantics or not catalogue:
        return ontology.get("enrichment") or {}

    want = graph_enrich.fingerprint(catalogue)
    have = ontology.get("enrichment_hash")
    cached = ontology.get("enrichment") or {}
    if have == want and cached.get("tables"):
        emit({"phase": "ENRICH", "state": "cached", "tables": len(cached["tables"])})
        return cached

    emit({"phase": "ENRICH", "state": "deriving", "tables": len(catalogue)})
    fresh = graph_enrich.enrich(
        scoped,
        catalogue=catalogue,
        ontology=ontology,
        lake_id=lake_id,
        product_id=product_id,
        emit=emit,
    )

    # Written only when something was actually described. Storing an empty
    # result against the current fingerprint would cache the FAILURE, and every
    # later build would skip enrichment believing it had already been done.
    if fresh.get("tables"):
        scoped.session.execute(
            sqltext(
                "UPDATE helix_graph_ontologies "
                "   SET enrichment = CAST(:e AS jsonb), enrichment_hash = :h, "
                "       enriched_at = now(), enriched_by_model = :m, updated_at = now() "
                " WHERE org_id = helix_current_org() AND id = :i"
            ),
            {
                "i": ontology["id"],
                "e": json.dumps(fresh, default=str),
                "h": want,
                "m": fresh.get("model"),
            },
        )
    return fresh


def build(
    scoped: "TenantSession",
    *,
    lake_id,
    product_id,
    policy: GroundingPolicy = SCHEMA_ONLY,
    emit: Callable[[dict], None] | None = None,
    _replace: bool = True,
) -> dict[str, Any]:
    """Project the frozen ontology and its grounding into Neo4j.

    Returns what was written and what could not be resolved, both counted. An
    entity whose grounding names a table discovery has never seen is REPORTED
    rather than dropped: it is the single most useful signal that an ontology
    and a source have drifted apart, and silently omitting it makes a shrinking
    graph look like a stable one.
    """
    from ..compile import neo4j_store
    from . import graph_ontology as go

    say = emit or (lambda _: None)

    ontology = go.live(scoped, lake_id=lake_id, product_id=product_id)
    if ontology is None:
        raise ContextBuildError("There is no ontology for this product yet.")
    if ontology["state"] != "frozen":
        raise ContextBuildError(
            "The ontology must be frozen before the graph can be built.",
            problems=[
                "Freezing is the point at which somebody takes responsibility "
                "for what the graph will assert."
            ],
        )

    store = neo4j_store.open_store(scoped)
    if store is None:
        raise ContextBuildError("No active Neo4j connection is registered.")
    ok, why = store.available()
    if not ok:
        raise ContextBuildError("Neo4j is not reachable.", problems=[why or ""])

    catalogue = _catalogue(scoped, product_id=product_id)

    # ---- the semantics, cached against the structure they describe ----------
    #
    # This is the part a catalogue cannot supply and the only part of a context
    # build that costs anything. Re-derived only when the SCHEMA moves: a
    # nightly rebuild over unchanged tables reuses the cached prose and calls no
    # model at all, which is what makes rebuilding cheap enough to do on every
    # change rather than on a schedule somebody has to justify.
    enrichment = _enrichment(
        scoped,
        ontology=ontology,
        catalogue=catalogue,
        lake_id=lake_id,
        product_id=product_id,
        enrich_semantics=policy.enrich_semantics,
        emit=say,
    )
    described = (enrichment or {}).get("tables") or {}

    entities = ontology["entities"] or []
    relationships = ontology["relationships"] or []
    graph_id = ontology["graph_id"]
    scope = neo4j_store.scope_key(lake_id, product_id)

    say({"phase": "RESOLVE", "entities": len(entities), "catalogue": len(catalogue)})

    entity_rows: list[dict[str, Any]] = []
    source_rows: list[dict[str, Any]] = []
    grounded_edges: list[dict[str, Any]] = []
    unresolved: list[dict[str, str]] = []

    for e in entities:
        props: dict[str, Any] = {
            "label": e.get("label") or e["key"],
            "description": e.get("description") or "",
            # The property names a reader can ask for, and the column each maps
            # to. Carried on the node so "where does `email` live" is answered
            # by the graph rather than by a second lookup.
            "property_names": [p["name"] for p in (e.get("properties") or [])],
            "property_columns": json.dumps(
                {p["name"]: p.get("column") or p.get("maps_to") or ""
                 for p in (e.get("properties") or [])}
            ),
        }
        entity_rows.append({
            "entity_type": e["key"],
            "name": e.get("label") or e["key"],
            "name_key": e["key"].lower(),
            "properties": props,
            "mentions": 0,
        })

        for g in e.get("grounding") or []:
            hit = _resolve(g, catalogue)
            if hit is None:
                unresolved.append({
                    "entity": e["key"],
                    "table": g.get("table") or "?",
                    "why": "no discovered object matches this table",
                })
                continue
            qualified = ".".join(p for p in (hit["schema"], hit["table"]) if p)
            # THE SEMANTICS RIDE ON THE NODE, not in a side table.
            #
            # An agent reading this graph asks it one question and needs the
            # answer whole: what this table is, what one row means, and what
            # would mislead it. Splitting the prose into a store the graph
            # merely points at would make every useful read a two-hop join
            # against something that may not be there.
            desc = described.get(qualified.lower()) or {}
            source_rows.append({
                "source_key": qualified.lower(),
                "connection": hit["connection"],
                "schema": hit["schema"] or "",
                "table": hit["table"],
                "kind": hit["kind"] or "table",
                "row_estimate": hit["rows"] or 0,
                "column_count": len(hit["columns"]),
                "purpose": str(desc.get("purpose") or ""),
                "grain": str(desc.get("grain") or ""),
                "update_pattern": str(desc.get("update_pattern") or ""),
                # Neo4j takes arrays of scalars but not nested maps, so the
                # per-column detail is carried as JSON text. It is read whole by
                # whoever needs it and never queried field-by-field in Cypher.
                "caveats": [str(c) for c in (desc.get("caveats") or [])][:12],
                "column_semantics": json.dumps(desc.get("columns") or {}, default=str)[:20000],
            })
            grounded_edges.append({
                "entity_type": e["key"],
                "entity_key": e["key"].lower(),
                "source_key": qualified.lower(),
                # Which columns of this table realise the entity. The whole
                # point of a context layer: not "Customer is in this table" but
                # "Customer is these columns of this table".
                "columns": [c for c in (g.get("columns") or []) if c in hit["column_types"]],
            })

    if not entity_rows:
        raise ContextBuildError("The ontology defines no entities to project.")

    say({"phase": "WRITE", "graph_id": graph_id,
         "entities": len(entity_rows), "sources": len(source_rows)})

    store.ensure_entity_schema(scope)
    store.ensure_context_schema(scope)

    # REPLACE, not append — but only when this stage runs alone.
    #
    # A rebuild after the ontology changed must not leave the previous schema's
    # nodes answering questions with types nobody agreed to any more. When the
    # orchestrator runs both stages it owns that single clear instead, because a
    # second clear here would delete the meaning layer the records stage is
    # about to link into.
    removed = store.drop_graph(scope, graph_id) if _replace else 0

    written = store.merge_entities(scope, graph_id, entity_rows)
    sources = store.merge_sources(scope, graph_id, source_rows)
    grounded = store.merge_grounding(scope, graph_id, grounded_edges)

    rel_rows = [
        {
            "rel_type": r["key"],
            "from_type": r["from"], "from_key": r["from"].lower(),
            "to_type": r["to"], "to_key": r["to"].lower(),
            "join_left": (r.get("join") or {}).get("left") or "",
            "join_right": (r.get("join") or {}).get("right") or "",
            "origin": r.get("origin") or "inferred",
            "description": r.get("description") or "",
        }
        for r in relationships
    ]
    linked = store.merge_context_relationships(scope, graph_id, rel_rows)
    counts = store.counts(scope, graph_id)

    stats = {
        "entities": written,
        "sources": sources,
        "grounding_edges": grounded,
        "relationships": linked,
        "unresolved_grounding": len(unresolved),
        "nodes_in_graph": counts["nodes"],
        "relationships_in_graph": counts["relationships"],
        "replaced": removed,
        "policy": policy.as_dict(),
    }

    scoped.session.execute(
        sqltext(
            "UPDATE helix_graph_ontologies "
            "   SET built_at = now(), build_stats = CAST(:s AS jsonb), updated_at = now() "
            " WHERE org_id = helix_current_org() AND id = :i"
        ),
        {"i": ontology["id"], "s": json.dumps(stats)},
    )

    # CONTEXT_DONE, not DONE: this is one STAGE finishing, and the records
    # stage runs after it. Emitting a bare DONE here told the progress bar the
    # whole build was over, so it sat at 100% through every remaining minute of
    # record extraction.
    say({"phase": "CONTEXT_DONE", **stats})
    return {"ok": True, "graph_id": graph_id, "unresolved": unresolved[:20], **stats}
