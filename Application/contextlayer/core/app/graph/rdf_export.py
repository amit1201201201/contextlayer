"""
RDF out, and a SPARQL door — the graph as a lens, never as the system of record.

Helix stores meaning in PostgreSQL because bitemporality, row-level security and
composite tenancy keys are things a triple store does not give you. But an
enterprise ontology team lives in Turtle and SPARQL, and telling them to learn a
REST API is how a platform gets rejected by the people it is for.

So: **project the graph into RDF on demand, answer the question, discard the
projection.** Postgres stays authoritative. Nothing is synchronised, so nothing
can drift.

**Export fidelity is asymmetric, and the UI says so.** Concepts survive whole.
The seven typed edge families do not: RDF has no vocabulary for *"this is a
governance edge proposed by the inference engine and not yet accepted"*, so an
export flattens `proposal_state`, `confidence` and `inferred_by_rule` into
plain triples. An OKF or RDF export is therefore a faithful snapshot of
*meaning* and a lossy export of *reasoning* — and a customer who does not know
that will re-import it and quietly lose their review history.

What is deliberately NOT here: a synchronised triple store. Two systems of
record for one graph is two answers to every question, and the second one is
always the stale one.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from sqlalchemy import text as sqltext

if TYPE_CHECKING:  # pragma: no cover
    from ..db.session import TenantSession

#: The namespace exported concepts live under. A real deployment overrides this
#: per org; the default is deliberately obvious rather than clever, so a triple
#: pasted into an email is traceable back here.
BASE = "https://helix.pwc.com/ns/"

#: Helix node types mapped to published vocabulary where an honest equivalent
#: exists, and to our own namespace where it does not.
#:
#: `Business Rule` and `Anti-Pattern` map to Helix terms on purpose. SKOS and
#: PROV have nothing that means "a governed rule with tiers and an authority
#: chain", and borrowing `skos:Concept` for it would tell a consuming system
#: something false about what it can do with the object.
NODE_TYPE_IRI: dict[str, str] = {
    "Entity": "http://www.w3.org/2002/07/owl#Class",
    "Glossary Term": "http://www.w3.org/2004/02/skos/core#Concept",
    "Document": "http://purl.org/dc/dcmitype/Text",
    "Source Table": BASE + "SourceTable",
    "Metric": BASE + "Metric",
    "Business Rule": BASE + "BusinessRule",
    "Process": "http://www.w3.org/ns/prov#Activity",
    "Skill": BASE + "Skill",
    "Anti-Pattern": BASE + "AntiPattern",
    "Attested Computation": BASE + "AttestedComputation",
    "Few-Shot Example": BASE + "FewShotExample",
}

#: Edge types mapped to published predicates where the meaning genuinely
#: matches. Everything else keeps a Helix predicate rather than being forced
#: into `skos:related`, which is where the fidelity loss usually happens.
EDGE_TYPE_IRI: dict[str, str] = {
    "part_of": "http://purl.org/dc/terms/isPartOf",
    "synonym_of": "http://www.w3.org/2004/02/skos/core#exactMatch",
    "same_as": "http://www.w3.org/2002/07/owl#sameAs",
    "derived_from": "http://www.w3.org/ns/prov#wasDerivedFrom",
    "grounded_in": "http://www.w3.org/ns/prov#wasDerivedFrom",
    "instance_of": "http://www.w3.org/1999/02/22-rdf-syntax-ns#type",
    "supersedes": "http://purl.org/dc/terms/replaces",
}


@dataclass
class ExportReport:
    """What survived the projection, and what did not."""

    triples: int = 0
    concepts: int = 0
    edges: int = 0
    #: Edges whose type has no published equivalent and kept a Helix predicate.
    unmapped_edge_types: dict[str, int] = field(default_factory=dict)
    #: Properties RDF cannot carry. Named, not counted — a customer re-importing
    #: this file loses exactly these, and a number does not tell them which.
    dropped_properties: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return {
            "triples": self.triples, "concepts": self.concepts,
            "edges": self.edges,
            "unmapped_edge_types": self.unmapped_edge_types,
            "dropped_properties": self.dropped_properties,
            "fidelity": (
                "Concepts export whole. Edge REASONING does not: proposal state, "
                "confidence and the inference rule that produced an edge have no "
                "RDF equivalent and are dropped. Re-importing this file will not "
                "restore your review history."
            ),
        }


def _iri(kind: str, path: str) -> str:
    safe = str(path).replace(" ", "_")
    return f"{BASE}{kind}/{safe}"


def _lit(value: Any) -> str:
    """A Turtle literal with quotes, backslashes and newlines escaped.

    Hand-rolled rather than via a serialiser because this builds Turtle text
    directly. An unescaped quote in a description silently truncates a triple
    and produces a file that parses into something subtly different.
    """
    s = (str(value).replace("\\", "\\\\").replace('"', '\\"')
         .replace("\n", "\\n").replace("\r", ""))
    return f'"{s}"'


def to_turtle(
    scoped: "TenantSession",
    *,
    lake_id: uuid.UUID,
    product_id: uuid.UUID | None = None,
    include_proposed: bool = False,
) -> tuple[str, ExportReport]:
    """Project one scope into Turtle.

    ``include_proposed`` defaults False. A proposed edge is a suggestion nobody
    has accepted, and exporting it as an ordinary triple would present the
    platform's guesses as the organisation's facts — the single most damaging
    thing an export can do.

    **The layer filter is a disclosure control, not a convenience.** This query
    had no `product_id` predicate at all, so a lake-level export emitted every
    product's private overlay into one file — meaning a Finance product's
    private redefinition of *revenue* left the building inside an export
    somebody took for the lake's shared vocabulary. A lake now exports the
    shared layer only; a product exports what it actually resolves, its own
    concepts winning over the lake's on the same path.
    """
    report = ExportReport()
    lines = [
        "@prefix helix: <" + BASE + "> .",
        "@prefix owl:   <http://www.w3.org/2002/07/owl#> .",
        "@prefix rdf:   <http://www.w3.org/1999/02/22-rdf-syntax-ns#> .",
        "@prefix rdfs:  <http://www.w3.org/2000/01/rdf-schema#> .",
        "@prefix skos:  <http://www.w3.org/2004/02/skos/core#> .",
        "@prefix dct:   <http://purl.org/dc/terms/> .",
        "@prefix prov:  <http://www.w3.org/ns/prov#> .",
        "",
    ]

    concepts = scoped.session.execute(
        sqltext(
            """
            SELECT DISTINCT ON (c.path)
                   c.id, c.path, c.title, c.description, c.namespace,
                   c.lifecycle, nt.key AS node_type,
                   c.frontmatter->>'resource' AS resource
              FROM helix_concepts c
              JOIN helix_node_type_registry nt
                ON nt.id = c.node_type_id AND nt.org_id = c.org_id
             WHERE c.org_id = :org AND c.lake_id = :lake AND c.recorded_to IS NULL
               AND (c.product_id IS NULL OR c.product_id = :pid)
             -- Product layer first, so DISTINCT ON keeps the override and drops
             -- the lake's version of the same path rather than emitting both.
             ORDER BY c.path, c.product_id NULLS LAST
            """
        ),
        {"org": scoped.org_id, "lake": lake_id, "pid": product_id},
    ).all()

    by_id: dict[uuid.UUID, str] = {}
    for c in concepts:
        iri = _iri("concept", c.path)
        by_id[c.id] = iri
        type_iri = NODE_TYPE_IRI.get(c.node_type, BASE + "Concept")
        lines.append(f"<{iri}> a <{type_iri}> ;")
        lines.append(f"    rdfs:label {_lit(c.title)} ;")
        if c.description:
            lines.append(f"    skos:definition {_lit(c.description)} ;")
        if c.namespace:
            lines.append(f"    helix:namespace {_lit(c.namespace)} ;")
        if c.resource:
            lines.append(f"    prov:wasDerivedFrom {_lit(c.resource)} ;")
        # Lifecycle IS exported, and it is now the only state axis in the file.
        # `helix:certification` used to sit above it and asserted "uncertified"
        # about every concept in the graph, because nothing ever wrote that
        # ladder — a consuming system read our silence as a finding.
        lines.append(f"    helix:lifecycle {_lit(c.lifecycle)} .")
        lines.append("")
        report.concepts += 1
        # 3, not 4: `a`, `rdfs:label`, `helix:lifecycle`. The fourth was
        # `helix:certification`, no longer emitted — and `sparql()` hands this
        # number to the UI as `projected_triples`, so a stale 4 would report
        # triples the file does not contain.
        report.triples += 3 + sum(bool(x) for x in (c.description, c.namespace, c.resource))

    edges = scoped.session.execute(
        sqltext(
            """
            SELECT e.from_concept_id, e.to_concept_id, r.key AS edge_type,
                   e.proposal_state, e.confidence, e.inferred_by_rule
              FROM helix_edges e
              JOIN helix_edge_type_registry r
                ON r.id = e.edge_type_id AND r.org_id = e.org_id
             WHERE e.org_id = :org AND e.lake_id = :lake AND e.recorded_to IS NULL
               AND (e.product_id IS NULL OR e.product_id = :pid)
               AND (:proposed OR e.proposal_state = 'accepted')
            """
        ),
        {"org": scoped.org_id, "lake": lake_id, "pid": product_id,
         "proposed": include_proposed},
    ).all()

    for e in edges:
        s_iri, o_iri = by_id.get(e.from_concept_id), by_id.get(e.to_concept_id)
        if not s_iri or not o_iri:
            continue
        pred = EDGE_TYPE_IRI.get(e.edge_type)
        if pred is None:
            pred = BASE + e.edge_type
            report.unmapped_edge_types[e.edge_type] = (
                report.unmapped_edge_types.get(e.edge_type, 0) + 1)
        lines.append(f"<{s_iri}> <{pred}> <{o_iri}> .")
        report.edges += 1
        report.triples += 1

    # Named rather than counted. A customer re-importing this file loses exactly
    # these, and "3 properties dropped" does not tell them which.
    if edges:
        report.dropped_properties = [
            "edge.proposal_state — whether a human accepted this relationship",
            "edge.confidence — how strongly it was measured",
            "edge.inferred_by_rule — which inference rule proposed it",
            "concept bitemporality — valid time and record time intervals",
            "concept revision history",
        ]

    return "\n".join(lines) + "\n", report


# ---------------------------------------------------------------------------
#  The SPARQL door — projected, queried, discarded
# ---------------------------------------------------------------------------
class SparqlUnavailable(RuntimeError):
    """No SPARQL engine is installed. Said plainly rather than returning empty."""


def sparql(
    scoped: "TenantSession",
    *,
    lake_id: uuid.UUID,
    product_id: uuid.UUID | None = None,
    query: str,
    limit: int = 500,
) -> dict[str, Any]:
    """Run one SPARQL SELECT/ASK against a fresh projection of the lake.

    The projection is built, queried and thrown away inside this call. That is
    the whole design: no synchronisation job, no staleness window, and no second
    system of record that can disagree with the first.

    **Read-only, enforced by construction.** The projection is discarded, so an
    `INSERT DATA` would mutate a graph that ceases to exist a microsecond later
    and could never reach Postgres. Update forms are refused anyway, because a
    query that silently does nothing is worse than one that says it cannot.
    """
    try:
        from pyoxigraph import Store  # noqa: PLC0415
    except ImportError as exc:  # pragma: no cover
        raise SparqlUnavailable(
            "pyoxigraph is not installed, so the SPARQL door is closed. The "
            "Turtle export still works and can be queried in your own tools."
        ) from exc

    forbidden = ("insert", "delete", "drop", "clear", "load", "create")
    lowered = " ".join(query.lower().split())
    if any(f" {w} " in f" {lowered} " for w in forbidden):
        raise ValueError(
            "This door is read-only. Postgres is the system of record; the RDF "
            "projection is discarded when this call returns, so an update here "
            "would change nothing and mislead you into thinking it had."
        )

    # The projection SPARQL queries must be the same projection the export
    # emits, or a query answers about triples no download would contain.
    turtle, report = to_turtle(scoped, lake_id=lake_id, product_id=product_id)
    store = Store()
    store.load(turtle.encode("utf-8"), format="text/turtle")

    results = store.query(query)
    rows: list[dict[str, Any]] = []

    if isinstance(results, bool):  # ASK
        return {"ask": results, "projected_triples": report.triples}

    for i, solution in enumerate(results):
        if i >= limit:
            break
        row: dict[str, Any] = {}
        for var in getattr(results, "variables", []) or []:
            name = str(var).lstrip("?")
            term = solution[var]
            row[name] = str(term.value) if hasattr(term, "value") else str(term)
        rows.append(row)

    return {
        "rows": rows,
        "count": len(rows),
        "truncated": len(rows) >= limit,
        "projected_triples": report.triples,
        "note": (
            "Answered against a projection built for this query and discarded "
            "afterwards. PostgreSQL remains the system of record."
        ),
    }
