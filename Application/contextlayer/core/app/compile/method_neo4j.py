"""Neo4j — a CONTEXT LAYER, and where it is written.

**The graph holds what the estate means and where the data lives, not the data.**
A database contributes its entity types with the tables and columns realising
them, and the joins between them; its rows stay in the database, and the graph
tells a caller which table to ask. Documents contribute the records they name,
because a document has no system of record to point at. Graph size therefore
tracks SCHEMA complexity — a table with a billion rows is one node, exactly like
a table with ten.

**This module is a thin adapter, and deliberately owns nothing.** The pipeline
lives in `app.graph.graph_pipeline`: agree an ontology, freeze it, build under
it. The SPI methods here delegate. An earlier version of this file projected
`helix_concepts` into Neo4j itself, from when the method was a rendering of the
semantic layer — keeping that would have put two writers with two node shapes
into one store, which is two answers to every question rather than a redundancy.

**The human gate is the ONTOLOGY FREEZE**, not MEDIATE. A graph product does not
derive concepts, so running identity mediation over concepts it never writes
would gate the wrong artifact. Freezing is where somebody takes responsibility
for what the graph will assert, and `compile` refuses a draft.

**Isolation is structural and lives in `neo4j_store`.** Neo4j has no row-level
security, so every statement carries a scope predicate. No Cypher is written in
this file — the store exposes operations that take `scope` and inject it
themselves, so this module cannot forget one.
"""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING, Any

from . import neo4j_store
from .registry import CompilationMethod, CompileOutcome, GraphView, MethodUnavailable, register

if TYPE_CHECKING:  # pragma: no cover
    from ..db.session import TenantSession

_REMEDIATION = (
    "Register a Neo4j connection in Catalogue → Connections with a `uri` in its "
    'config (for example bolt://localhost:7687), and install the "neo4j" extra.'
)

#: How far a retrieval walks from its seed. Three hops covers the "A relates to
#: D through B and C" question this method exists to answer, and stops well
#: short of the point where a dense graph returns most of itself. The store
#: clamps it again; this is the product decision, that one is the safety net.
DEFAULT_HOPS = 3


class Neo4jGraphRag:
    key = "neo4j_graphrag"
    label = "Neo4j + GraphRAG"
    description = (
        "Concepts and relationships in a property graph, retrieved by GraphRAG "
        "over multi-hop paths."
    )
    best_at = "Multi-hop path finding across a dense graph — 'how is A connected to D'."

    # ----------------------------------------------------------- availability
    def available(self, scoped: "TenantSession") -> tuple[bool, str | None]:
        """`(usable, why not)`. Must not raise — this renders a picker."""
        try:
            store = neo4j_store.open_store(scoped)
        except Exception as exc:  # noqa: BLE001
            return False, f"Could not read the Neo4j connection: {exc}"
        if store is None:
            return False, (
                "No active Neo4j connection is registered in this workspace. "
                "Add one in Catalogue → Connections."
            )
        return store.available()

    def _require(self, scoped: "TenantSession") -> neo4j_store.Neo4jStore:
        """The store, or a typed refusal naming what is missing.

        Never returns a half-working store. An unreachable Neo4j must surface as
        `MethodUnavailable` with remediation, not as a compile that writes
        nothing and reports success.
        """
        store = neo4j_store.open_store(scoped)
        if store is None:
            raise MethodUnavailable(
                self.key, "No active Neo4j connection is registered.", _REMEDIATION
            )
        ok, why = store.available()
        if not ok:
            raise MethodUnavailable(self.key, why or "Neo4j is unavailable.", _REMEDIATION)
        return store

    # ---------------------------------------------------------------- compile
    def compile(
        self,
        scoped: "TenantSession",
        *,
        lake_id: uuid.UUID,
        product_id: uuid.UUID | None,
        connection_ids: list[uuid.UUID],
        actor: Any,
        job_id: uuid.UUID | None = None,
    ) -> CompileOutcome:
        """Build the context graph. Delegates to the pipeline, and owns nothing.

        **This used to project `helix_concepts` into Neo4j**, from when the
        method was a rendering of the semantic layer. It is not any more: the
        graph is built from an agreed ontology and the sources directly, and
        `app.graph.graph_pipeline` owns that. Leaving the old projection here
        would put a SECOND writer, with a different node shape, into the same
        store — `:HelixConcept` nodes nothing in the current pipeline reads,
        beside the graph everything does. Two shapes in one store is not a
        redundancy, it is two answers to every question.

        The shared spine is not run here either, and that is the same decision.
        This method's contract is *"read the chosen sources and write meaning in
        this representation"*; for a context layer the human gate is the ONTOLOGY
        FREEZE, which happens before this is reached. Running MEDIATE over
        concepts a graph product does not build would gate the wrong artifact.
        """
        from ..graph import graph_context, graph_pipeline  # noqa: PLC0415

        self._require(scoped)
        try:
            result = graph_pipeline.build(
                scoped, lake_id=lake_id, product_id=product_id, job_id=job_id
            )
        except graph_context.ContextBuildError as exc:
            raise MethodUnavailable(
                self.key,
                str(exc),
                "Agree and freeze an ontology on the Build Context Graph tab, "
                "then build from there.",
            ) from exc

        counts = result.get("graph") or {}
        return CompileOutcome(
            method=self.key,
            concepts=int(counts.get("entities") or 0),
            relationships=int(counts.get("relationships") or 0),
            location=str(result.get("graph_id") or ""),
            detail={
                "backend": "neo4j",
                "sources": counts.get("sources"),
                "records": counts.get("instances"),
                "published_concepts": (result.get("published") or {}).get("published"),
            },
            warnings=[
                w
                for w in [
                    (result.get("records") or {}).get("error"),
                    (result.get("context") or {}).get("note"),
                ]
                if w
            ],
        )

    def render(
        self,
        scoped: "TenantSession",
        *,
        lake_id: uuid.UUID,
        product_id: uuid.UUID | None,
        job_id: uuid.UUID | None = None,
    ) -> CompileOutcome:
        """Re-project from the frozen ontology. Same work, no source re-read.

        The context half of a build is deterministic and its enrichment is
        cached, so re-rendering costs almost nothing — which is what makes this
        safe to reach from a resume path without a second thought.
        """
        return self.compile(
            scoped,
            lake_id=lake_id,
            product_id=product_id,
            connection_ids=[],
            actor=None,
            job_id=job_id,
        )

    # -------------------------------------------------------------- read back
    def graph(
        self,
        scoped: "TenantSession",
        *,
        lake_id: uuid.UUID,
        product_id: uuid.UUID | None,
        limit: int = 400,
    ) -> GraphView:
        """The built graph, in the one shape the explorer renders."""
        from ..graph import graph_ontology as go  # noqa: PLC0415

        store = self._require(scoped)
        ontology = go.live(scoped, lake_id=lake_id, product_id=product_id)
        if ontology is None:
            # Never agreed and never built look identical on screen and are
            # different situations underneath, so this reports the distinction
            # the `GraphView` contract exists to preserve.
            return GraphView(rendered=False)

        scope = neo4j_store.scope_key(lake_id, product_id)
        raw_nodes, raw_edges = store.entity_graph(scope, ontology["graph_id"], limit)
        nodes = [
            {
                "id": f"{n.get('entity_type')}:{n.get('name_key')}",
                "path": n.get("name_key"),
                "title": n.get("name"),
                "type": n.get("entity_type"),
                "graph_layer": n.get("layer"),
                "layer": "product" if product_id else "lake",
            }
            for n in raw_nodes
        ]
        known = {n["id"] for n in nodes}
        edges = [
            {
                "from": f"{e.get('from_type')}:{e.get('from_key')}",
                "to": f"{e.get('to_type')}:{e.get('to_key')}",
                "edge_type": e.get("rel_type"),
                "family": "graph",
                "state": "accepted",
            }
            for e in raw_edges
        ]
        edges = [e for e in edges if e["from"] in known and e["to"] in known]

        if not nodes and not edges:
            return GraphView(rendered=False)
        return GraphView(nodes=nodes, edges=edges, truncated=len(nodes) >= limit)

    # --------------------------------------------------------------- retrieve
    def retrieve(
        self,
        scoped: "TenantSession",
        *,
        lake_id: uuid.UUID,
        product_id: uuid.UUID | None,
        question: str,
        limit: int = 12,
    ) -> list[dict[str, Any]]:
        """What this graph considers relevant, in the shape the harness compares.

        **`path`, `title` and `why` are fixed by the evaluation harness**, which
        lines this method up beside the bundle and the edge table. Answering in a
        richer shape would leave the comparison unable to render it — so the
        richness goes into `why`, which is where a reader looks anyway.

        Searched across all three layers: a question may be about what the estate
        MODELS, about where something is KEPT, or about a record a document
        stated. Returning one layer would make this method look empty for two
        thirds of the questions it can actually answer.
        """
        from ..graph import graph_answer, graph_ontology as go  # noqa: PLC0415

        store = self._require(scoped)
        ontology = go.live(scoped, lake_id=lake_id, product_id=product_id)
        if ontology is None:
            return []

        terms = graph_answer.terms_of(question)
        if not terms:
            return []

        scope = neo4j_store.scope_key(lake_id, product_id)
        found = store.search_context(scope, ontology["graph_id"], terms, limit=limit)

        out: list[dict[str, Any]] = []
        for e in found["entities"]:
            out.append(
                {
                    "path": f"entity/{e.get('entity_type')}",
                    "title": e.get("name") or e.get("entity_type"),
                    "type": "Entity",
                    "score": float(e.get("score") or 1) + 3.0,
                    "why": e.get("description") or "An entity type this estate models.",
                }
            )
        for s in found["sources"]:
            table = ".".join(p for p in (s.get("schema"), s.get("table")) if p)
            why = s.get("purpose") or f"Holds data for {s.get('realises')}."
            if s.get("caveats"):
                why += f" Caveat: {s['caveats'][0]}"
            out.append(
                {
                    "path": f"source/{table}",
                    "title": table,
                    "type": "Source",
                    "score": float(s.get("score") or 1) + 2.0,
                    "why": why,
                }
            )
        for i in found["instances"]:
            out.append(
                {
                    "path": f"record/{i.get('entity_type')}/{i.get('name_key')}",
                    "title": i.get("name"),
                    "type": i.get("entity_type") or "Record",
                    "score": float(i.get("score") or 1),
                    "why": f"Named in the documents as a {i.get('entity_type')}.",
                }
            )

        out.sort(key=lambda r: r["score"], reverse=True)
        return out[:limit]

    # --------------------------------------------------------------- teardown
    def teardown(
        self, scoped: "TenantSession", *, lake_id: uuid.UUID, product_id: uuid.UUID | None
    ) -> dict[str, Any]:
        """Delete this scope's subgraph. Idempotent, and never raises.

        Teardown runs when a product switches AWAY from this method. Refusing
        because Neo4j is unreachable would block somebody leaving — the one
        direction that must always work — so an unavailable store reports that
        it removed nothing and says why.
        """
        scope = neo4j_store.scope_key(lake_id, product_id)
        try:
            store = neo4j_store.open_store(scoped)
            if store is None:
                return {"removed": 0, "location": None,
                        "note": "no Neo4j connection is registered; nothing was written"}
            # EVERY layer, not just the concept projection. A product
            # leaving this method must not keep its context graph live in an
            # instance nothing will read again — including any snapshot a
            # released version pinned, which `drop_scope` would also have left.
            removed = store.drop_everything_in_scope(scope)
        except Exception as exc:  # noqa: BLE001
            return {
                "removed": 0,
                "location": scope,
                "note": f"Neo4j could not be reached, so nothing was removed: {exc}",
            }
        return {"removed": removed, "location": scope, "backend": "neo4j"}


METHOD: CompilationMethod = register(Neo4jGraphRag())
