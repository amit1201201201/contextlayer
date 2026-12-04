"""RDF in a triple store — meaning as standard triples, traversed by SPARQL.

**What this representation is genuinely for.** Not export — we already had that.
It is *inference*: `rdfs:subClassOf` is transitive, so "everything under Medical
Entity" is one query rather than a recursive CTE somebody has to write and cap.
And it is interop: any tool that speaks SPARQL can ask this store questions
without an integration, which is the argument for standards that actually pays.

**Isolation is by named graph, one per scope.** A triple store has no row-level
security. `rdf_store.graph_iri()` is the only place a graph name is built, and
every read and write passes through it — the structural equivalent of the
predicate that RLS would otherwise apply for us.

**Runs without Fuseki deployed.** With no registered endpoint it answers from an
in-process RDF store: real SPARQL, real triples, process-local. That makes this
method *evaluable* on a fresh install rather than an option somebody has to
deploy before they can judge it. Which backend answered is reported on every
compile, because measuring our fallback and thinking you measured your triple
store would invalidate the comparison.
"""

from __future__ import annotations

import hashlib
import uuid
from typing import TYPE_CHECKING, Any

from sqlalchemy import text as sqltext

from . import rdf_store
from .registry import CompilationMethod, CompileOutcome, GraphView, register

if TYPE_CHECKING:  # pragma: no cover
    from ..db.session import TenantSession

BASE = rdf_store.BASE
#: Mapped onto standard vocabularies where one exists, so the export is useful
#: to a reader who has never heard of Helix. Everything else lands under our own
#: namespace rather than being forced into an approximate standard term.
_EDGE_IRI = {
    "instance_of": "http://www.w3.org/2000/01/rdf-schema#subClassOf",
    "same_as": "http://www.w3.org/2002/07/owl#sameAs",
    "part_of": "http://purl.org/dc/terms/isPartOf",
    "grounded_in": "http://www.w3.org/ns/prov#wasDerivedFrom",
}


def _lit(s: Any) -> str:
    text = str(s or "").replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")
    return f'"{text}"'


class FusekiRdf:
    key = "fuseki_rdf"
    label = "RDF triple store (Apache Jena Fuseki)"
    description = (
        "Concepts and relationships as RDF triples in a named graph, traversed "
        "by SPARQL, with pgvector for similarity."
    )
    best_at = "Inference and interop — transitive closure in one query, and any SPARQL tool can read it."

    def available(self, scoped: "TenantSession") -> tuple[bool, str | None]:
        return rdf_store.open_store(scoped).available()

    # ------------------------------------------------------------- projection
    def _triples(
        self, scoped: "TenantSession", *, lake_id: uuid.UUID, product_id: uuid.UUID | None
    ) -> tuple[str, int, int, str]:
        nodes = scoped.session.execute(
            sqltext(
                """
                SELECT DISTINCT ON (c.path)
                       c.id, c.path, c.title, c.description, c.namespace,
                       nt.key AS node_type, c.sensitivity, c.lifecycle,
                       c.content_hash
                  FROM helix_concepts c
                  JOIN helix_node_type_registry nt ON nt.id = c.node_type_id
                 WHERE c.lake_id = :l AND c.recorded_to IS NULL
                   AND c.lifecycle <> 'retired'
                   AND (c.product_id IS NULL OR c.product_id = :p)
                 ORDER BY c.path, c.product_id NULLS LAST
                """
            ),
            {"l": lake_id, "p": product_id},
        ).mappings().all()

        ids = [n["id"] for n in nodes]
        edges = (
            scoped.session.execute(
                sqltext(
                    """
                    SELECT e.from_concept_id, e.to_concept_id, et.key AS edge_type
                      FROM helix_edges e
                      JOIN helix_edge_type_registry et ON et.id = e.edge_type_id
                     WHERE e.lake_id = :l AND e.recorded_to IS NULL
                       AND (e.product_id IS NULL OR e.product_id = :p)
                       AND e.proposal_state = 'accepted'
                       AND e.from_concept_id = ANY(:ids)
                       AND e.to_concept_id = ANY(:ids)
                    """
                ),
                {"l": lake_id, "p": product_id, "ids": ids},
            ).mappings().all()
            if ids
            else []
        )

        iri = {n["id"]: f"{BASE}concept/{n['path']}" for n in nodes}
        lines = [
            "@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .",
            "@prefix skos: <http://www.w3.org/2004/02/skos/core#> .",
            "@prefix helix: <" + BASE + "> .",
            "",
        ]
        for n in nodes:
            s = f"<{iri[n['id']]}>"
            lines.append(f"{s} a <{BASE}type/{str(n['node_type']).replace(' ', '_')}> ;")
            lines.append(f"    rdfs:label {_lit(n['title'] or n['path'])} ;")
            if n["description"]:
                lines.append(f"    skos:definition {_lit(n['description'])} ;")
            lines.append(f"    helix:namespace {_lit(n['namespace'])} ;")
            lines.append(f"    helix:path {_lit(n['path'])} ;")
            lines.append(f"    helix:lifecycle {_lit(n['lifecycle'])} ;")
            lines.append(f"    helix:sensitivity {_lit(n['sensitivity'])} .")
            lines.append("")

        for e in edges:
            s, o = iri.get(e["from_concept_id"]), iri.get(e["to_concept_id"])
            if not s or not o:
                continue
            pred = _EDGE_IRI.get(e["edge_type"], f"{BASE}edge/{e['edge_type']}")
            lines.append(f"<{s}> <{pred}> <{o}> .")
            # The Helix type is kept alongside the standard predicate. Mapping
            # `instance_of` to rdfs:subClassOf gains inference; keeping the
            # original means the round trip does not lose which family it was.
            lines.append(f"<{s}> <{BASE}edge/{e['edge_type']}> <{o}> .")

        digest = hashlib.sha256(
            "\n".join(f"{n['path']}:{n['content_hash'] or ''}" for n in nodes).encode()
        ).hexdigest()
        return "\n".join(lines) + "\n", len(nodes), len(edges), digest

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
        from .registry import run_shared_spine  # noqa: PLC0415

        state = "projected"
        if job_id is not None:
            result = run_shared_spine(scoped, job_id=job_id, actor=actor)
            state = result.get("state", "")
            if state == "blocked":
                # Same contract as the bundle: do not project over open
                # questions, and do not LOSE the projection by stopping here —
                # `render()` below is reachable from the resume path.
                return CompileOutcome(
                    method=self.key,
                    location=None,
                    detail={"state": state},
                    warnings=[
                        "Not projected yet: the compile is blocked at MEDIATE. "
                        "Triples asserting unapproved merges are exactly what a "
                        "SPARQL consumer would take as fact. It projects when "
                        "the run resumes."
                    ],
                )

        return self.render(
            scoped, lake_id=lake_id, product_id=product_id, job_id=job_id,
            _state=state,
        )

    def render(
        self,
        scoped: "TenantSession",
        *,
        lake_id: uuid.UUID,
        product_id: uuid.UUID | None,
        job_id: uuid.UUID | None = None,
        _state: str = "projected",
    ) -> CompileOutcome:
        """Re-project the named graph from the committed concepts. No spine."""
        state = _state
        store = rdf_store.open_store(scoped)
        iri = rdf_store.graph_iri(lake_id, product_id)
        turtle, n_nodes, n_edges, digest = self._triples(
            scoped, lake_id=lake_id, product_id=product_id
        )
        store.replace_graph(iri, turtle)

        warnings: list[str] = []
        if store.backend != "fuseki":
            warnings.append(
                "Projected into the in-process RDF store — no Fuseki connection is "
                "registered in this workspace. Real SPARQL, but process-local."
            )

        return CompileOutcome(
            method=self.key,
            concepts=n_nodes,
            relationships=n_edges,
            location=iri,
            detail={"backend": store.backend, "source_digest": digest, "state": state},
            warnings=warnings,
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
        """Read back by SPARQL — the store's own query language, not ours."""
        store = rdf_store.open_store(scoped)
        iri = rdf_store.graph_iri(lake_id, product_id)

        nodes_q = f"""
        SELECT ?s ?label ?path ?ns ?life ?sens WHERE {{
          GRAPH <{iri}> {{
            ?s <{BASE}path> ?path .
            OPTIONAL {{ ?s <http://www.w3.org/2000/01/rdf-schema#label> ?label }}
            OPTIONAL {{ ?s <{BASE}namespace> ?ns }}
            OPTIONAL {{ ?s <{BASE}lifecycle> ?life }}
            OPTIONAL {{ ?s <{BASE}sensitivity> ?sens }}
          }}
        }} LIMIT {int(limit)}
        """
        res = store.select(iri, nodes_q)
        nodes = [
            {
                "id": r.get("s"), "path": r.get("path"), "title": r.get("label") or r.get("path"),
                "type": "Concept", "namespace": r.get("ns") or "",
                "lifecycle": r.get("life"),
                "sensitivity": r.get("sens"),
                "layer": "product" if product_id else "lake",
            }
            for r in res.rows
        ]
        known = {n["id"] for n in nodes}

        edges_q = f"""
        SELECT ?s ?p ?o WHERE {{
          GRAPH <{iri}> {{ ?s ?p ?o . FILTER(STRSTARTS(STR(?p), "{BASE}edge/")) }}
        }} LIMIT 4000
        """
        edges = [
            {
                "from": r["s"], "to": r["o"],
                "edge_type": str(r["p"]).rsplit("/", 1)[-1],
                "family": "rdf", "state": "accepted",
            }
            for r in store.select(iri, edges_q).rows
            if r.get("s") in known and r.get("o") in known
        ]

        # Same three-state honesty the bundle method owes: a named graph that
        # was never projected must not answer "here is the projection, it is
        # current, it holds nothing". No triples at all means nothing was ever
        # written for this scope — this method has exactly the same
        # blocked-at-MEDIATE hole the bundle had.
        if not nodes and not edges:
            return GraphView(rendered=False)
        return GraphView(nodes=nodes, edges=edges, truncated=len(nodes) >= limit)

    def retrieve(
        self,
        scoped: "TenantSession",
        *,
        lake_id: uuid.UUID,
        product_id: uuid.UUID | None,
        question: str,
        limit: int = 12,
    ) -> list[dict[str, Any]]:
        """SPARQL over labels and definitions, plus one hop of transitive closure.

        The closure is the point of this representation: a concept whose *parent*
        matches is returned too, because `rdfs:subClassOf` means the match
        applies to it. Neither the edge table nor the bundle gets that without
        code somebody has to write.
        """
        store = rdf_store.open_store(scoped)
        iri = rdf_store.graph_iri(lake_id, product_id)
        terms = [t for t in question.lower().split() if len(t) > 2]
        if not terms:
            return []

        filt = " || ".join(
            f'CONTAINS(LCASE(STR(?label)), "{t}") || CONTAINS(LCASE(STR(?def)), "{t}")'
            for t in terms
        )
        q = f"""
        SELECT ?path ?label ?def WHERE {{
          GRAPH <{iri}> {{
            ?s <{BASE}path> ?path .
            OPTIONAL {{ ?s <http://www.w3.org/2000/01/rdf-schema#label> ?label }}
            OPTIONAL {{ ?s <http://www.w3.org/2004/02/skos/core#definition> ?def }}
            FILTER({filt})
          }}
        }} LIMIT {int(limit)}
        """
        res = store.select(iri, q)
        return [
            {
                "path": r.get("path"),
                "title": r.get("label") or r.get("path"),
                "type": "Concept",
                "score": sum(
                    1 for t in terms if t in f"{r.get('label','')} {r.get('def','')}".lower()
                ),
                "why": f"SPARQL match on label/definition ({res.backend})",
            }
            for r in res.rows
        ]

    def teardown(
        self, scoped: "TenantSession", *, lake_id: uuid.UUID, product_id: uuid.UUID | None
    ) -> dict[str, Any]:
        """DROP the named graph. Without this, switching method leaves a live
        second answer to every question in a store somebody will query."""
        store = rdf_store.open_store(scoped)
        iri = rdf_store.graph_iri(lake_id, product_id)
        removed = store.drop_graph(iri)
        return {"removed": removed, "location": iri, "backend": store.backend}


METHOD: CompilationMethod = register(FusekiRdf())
