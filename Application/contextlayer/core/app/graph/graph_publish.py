"""Making a context graph releasable — and consumable exactly like any other product.

**Why a graph product must also write concepts.** Release and MCP are
method-agnostic but concept-DEPENDENT: `versions:freeze` builds its manifest
from `resolved_concept_ids`, and every MCP tool a consumer knows —
`search_concepts`, `get_concept`, `describe_product`, `ask_question` — reads
`helix_concepts`. That is precisely why OKF works: the bundle is a *rendering*
of concepts, not a replacement for them, and the release machinery reads the
concepts underneath it.

A Neo4j product that wrote only to Neo4j would therefore freeze an empty
manifest and expose nothing over MCP. Not because release rejects it — because
there would be nothing there to release.

So the graph build ends here, materialising the FROZEN ONTOLOGY as concepts:
one per entity type, carrying the grounding, purpose, grain and caveats that the
enrichment derived. A consumer asking *"where is customer churn kept"* gets an
answer through the same tools they already use, without knowing this product
compiles into Neo4j.

**This does not make the graph a projection of concepts.** The graph is still
built directly from the ontology and the sources — that direction is unchanged.
The concepts are the portable record the platform releases and serves, which is
the same relationship OKF has with its bundle. Two renderings of one agreed
schema, neither derived from the other.

**Types, never records.** One concept per entity TYPE. Extracted records stay in
the graph: they grow with the corpus, they are already traversable where they
are, and a concept per record would make a release manifest that changes size
every time somebody uploads a document.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any, Callable

from sqlalchemy import text as sqltext

if TYPE_CHECKING:  # pragma: no cover
    from ..db.session import TenantSession

#: Where a graph product's concepts live in the path namespace.
#:
#: Its own segment so they are recognisable as the context layer's own output
#: rather than mixed in with concepts a compile derived from documents — and so
#: a rebuild can supersede exactly its own and nothing else.
NAMESPACE = "context_graph"


def _node_type_for(scoped: "TenantSession", preferred: str) -> str:
    """A node type the registry actually has, preferring the natural one.

    The registry is seeded per deployment and a type this code assumed would
    exist may not. Falling back keeps a release working on a deployment whose
    registry is narrower, rather than failing a publish over a vocabulary
    choice nobody made deliberately.
    """
    have = {
        r.key
        for r in scoped.session.execute(
            sqltext(
                "SELECT key FROM helix_node_type_registry "
                " WHERE org_id = helix_current_org()"
            )
        ).all()
    }
    for candidate in (preferred, "Entity", "Concept", "Term"):
        if candidate in have:
            return candidate
    return next(iter(sorted(have))) if have else preferred


def _body(entity: dict[str, Any], described: dict[str, Any]) -> str:
    """The concept's readable body — what a consumer is actually handed.

    Written as prose rather than a JSON dump because this is what
    `get_concept` returns to an agent and what a bundle would print. The
    grounding is the useful part: an entity nobody can locate in a source is a
    glossary term, not a context layer.
    """
    lines: list[str] = []
    if entity.get("description"):
        lines += [entity["description"], ""]

    grounding = entity.get("grounding") or []
    if grounding:
        lines.append("## Where this lives")
        for g in grounding:
            table = ".".join(p for p in (g.get("schema"), g.get("table")) if p)
            line = f"- `{table}`"
            if g.get("columns"):
                line += f" — columns: {', '.join(f'`{c}`' for c in g['columns'][:16])}"
            lines.append(line)
            detail = described.get(table.lower()) or {}
            if detail.get("purpose"):
                lines.append(f"  - {detail['purpose']}")
            if detail.get("grain"):
                lines.append(f"  - one row is: {detail['grain']}")
            for caveat in (detail.get("caveats") or [])[:4]:
                lines.append(f"  - **Caveat:** {caveat}")
        lines.append("")
    else:
        lines += [
            "_Not grounded in a table — this entity comes from documents, which "
            "have no schema to point at._",
            "",
        ]

    props = entity.get("properties") or []
    if props:
        lines.append("## Properties")
        for p in props[:30]:
            line = f"- `{p.get('name')}`"
            if p.get("type"):
                line += f" ({p['type']})"
            if p.get("description"):
                line += f" — {p['description']}"
            lines.append(line)
    return "\n".join(lines).strip()


def publish(
    scoped: "TenantSession",
    *,
    lake_id,
    product_id,
    actor,
    emit: Callable[[dict], None] | None = None,
) -> dict[str, Any]:
    """Materialise the frozen ontology as concepts, so the product can ship.

    Idempotent: `write_concept` supersedes by path, so rebuilding updates the
    same concepts rather than accumulating a new set each time. Entities removed
    from the ontology are retired, not left behind answering questions with a
    vocabulary nobody agreed to any more.
    """
    from .. import ledger  # noqa: F401 - typing only, actor is built by the caller
    from . import graph_ontology as go, repository

    say = emit or (lambda _: None)

    ontology = go.live(scoped, lake_id=lake_id, product_id=product_id)
    if ontology is None or ontology["state"] != "frozen":
        return {"published": 0, "note": "no frozen ontology to publish"}

    entities = ontology["entities"] or []
    relationships = ontology["relationships"] or []
    described = ((ontology.get("enrichment") or {}).get("tables")) or {}

    say({"phase": "PUBLISH", "entities": len(entities)})

    written: dict[str, Any] = {}
    for e in entities:
        path = f"{NAMESPACE}/{e['key'].lower()}"
        spec = repository.ConceptWrite(
            path=path,
            node_type=_node_type_for(scoped, "Entity"),
            title=e.get("label") or e["key"],
            description=(e.get("description") or "")[:2000],
            body_md=_body(e, described),
            namespace=NAMESPACE,
            # `active`, not `draft`. A release freezes what is active, and the
            # ontology has ALREADY been through a human gate — freezing it is
            # exactly that decision. Writing these as drafts would mean a
            # steward approving the same schema twice.
            lifecycle="active",
            frontmatter={
                "graph_id": ontology["graph_id"],
                "entity_key": e["key"],
                "grounding": e.get("grounding") or [],
                "properties": e.get("properties") or [],
                "source": "context_graph",
            },
        )
        written[e["key"]] = repository.write_concept(
            scoped, lake_id=lake_id, spec=spec, actor=actor, product_id=product_id,
            reason="context graph published",
        )

    # Relationships between the concepts just written. Only where BOTH ends
    # exist — an edge to a missing concept would be a dangling reference in a
    # manifest a consumer is about to be handed.
    edges = 0
    #: Why edges were NOT written, if they were not.
    #:
    #: This loop used to `continue` past every failure, so a publish that could
    #: not write a single relationship reported `edges: 0` — indistinguishable
    #: from an ontology that HAS no relationships. The graph carried seventeen.
    #: One swallowed exception, repeated, and the only trace was a zero.
    edge_problem: str | None = None

    for r in relationships:
        src, dst = written.get(r.get("from")), written.get(r.get("to"))
        if not (src and dst):
            continue
        try:
            repository.write_edge(
                scoped, lake_id=lake_id, from_id=src, to_id=dst,
                edge_type=_edge_type_for(scoped, r),
                actor=actor, product_id=product_id,
                properties={
                    "graph_relationship": r.get("key"),
                    "join": r.get("join") or {},
                    "origin": r.get("origin") or "inferred",
                },
                # A DECLARED foreign key is the database's own statement; an
                # inferred join is a proposal. Recorded distinctly so a consumer
                # can weigh them, exactly as the graph does.
                provenance="human" if r.get("origin") == "declared" else "inferred",
            )
            edges += 1
        except Exception as exc:  # noqa: BLE001 - one edge must not lose the publish
            # Recorded once. A hundred identical refusals are one fact, and the
            # publish still succeeds: the concepts are written and the real
            # relationships are in the graph itself.
            if edge_problem is None:
                edge_problem = f"{type(exc).__name__}: {exc}"[:300]
            continue

    # Retire concepts this ontology no longer defines. Without this, an entity
    # removed in an edit keeps answering `search_concepts` forever — and a
    # release would ship a vocabulary the schema abandoned.
    keep = [f"{NAMESPACE}/{e['key'].lower()}" for e in entities]
    retired = scoped.session.execute(
        sqltext(
            "UPDATE helix_concepts SET lifecycle = 'retired' "
            " WHERE org_id = helix_current_org() AND lake_id = :l "
            "   AND product_id IS NOT DISTINCT FROM :p "
            "   AND namespace = :ns AND recorded_to IS NULL "
            "   AND lifecycle <> 'retired' "
            "   AND NOT (path = ANY(:keep)) "
            "RETURNING id"
        ),
        {"l": lake_id, "p": product_id, "ns": NAMESPACE, "keep": keep},
    ).rowcount or 0

    stats: dict[str, Any] = {
        "published": len(written), "edges": edges, "retired": retired,
    }
    if edge_problem and not edges:
        stats["edges_note"] = edge_problem
    if relationships and not edges and not edge_problem:
        stats["edges_note"] = (
            "no registered edge type accepts this product's node types"
        )
    say({"phase": "PUBLISH", **stats})
    return stats


def _edge_type_for(
    scoped: "TenantSession", rel: dict[str, Any], node_type: str = "Entity"
) -> str:
    """A registered edge type for this relationship.

    The ontology's own verbs are not in the edge registry and registering them
    from here would widen the lake's type system as a side effect of a build —
    which `accept_synthesis` caps at forty per request precisely because it is a
    modelling decision. So the concept edge uses a registered type and carries
    the ontology's verb as a property, while the graph keeps the real one.

    **`joins_via` is the honest mapping**, not a generic fallback: a context
    layer's relationship IS a join between two entities, and the registry has a
    structural type that says exactly that. Reaching for `part_of` instead —
    which was the first fallback here and is what this deployment's registry
    would have given — would have asserted CONTAINMENT on every relationship in
    the product. `Customer part_of Order` is not a weaker claim than the truth,
    it is a different and wrong one, and it would have shipped in a manifest.
    """
    # **REGISTERED IS NOT THE SAME AS APPLICABLE**, and that distinction cost
    # this function its correctness. The registry constrains DIRECTION as well as
    # existence: `joins_via` is declared `Source Table -> Source Table`, so on a
    # graph product — whose concepts are all `Entity` — it exists, was chosen,
    # and was then refused at write time with
    #
    #     graph.edge.direction_invalid: A 'joins_via' edge cannot start at a
    #     'Entity'. Valid sources: Source Table.
    #
    # Every relationship failed that way, the caller swallowed it, and a publish
    # reported six concepts and zero edges as though the ontology had none.
    #
    # An empty or absent allow-list means unconstrained, which is why NULL
    # counts as a match rather than as a refusal.
    rows = scoped.session.execute(
        sqltext(
            "SELECT key, allowed_source_types, allowed_target_types "
            "  FROM helix_edge_type_registry "
            " WHERE org_id = helix_current_org()"
        )
    ).mappings().all()

    def permits(row: dict[str, Any], node_type: str, column: str) -> bool:
        allowed = row.get(column)
        return not allowed or node_type in allowed

    have = {
        r["key"]
        for r in rows
        if permits(r, node_type, "allowed_source_types")
        and permits(r, node_type, "allowed_target_types")
    }
    for candidate in ("joins_via", "related_to", "relates_to", "associated_with"):
        if candidate in have:
            return candidate
    # Nothing structural is registered. Better to write no edge than to assert
    # a relationship the registry only offers under a wrong name — the concepts
    # still carry their grounding, and the graph still carries the real edges.
    msg = "no neutral relationship type is registered for this lake"
    raise LookupError(msg)
