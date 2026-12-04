"""
Import any RDF/OWL ontology as a Helix pack.

**This is the piece that should have existed before a single pack was written by
hand.** A hand-authored pack does not scale to verticals no matter how many are
written; an importer means every published ontology is a pack:

    Schema.org      ~800 types — commerce, health, media, events, places
    FIBO            financial instruments, entities, market data
    OGIT            75 enterprise domains, MIT
    PROV-O          provenance and derivation
    SKOS            thesauri and controlled vocabularies
    FOAF / org      people and organisational structure
    A customer's own OWL file, exported from Protégé or Collibra

All of it arrives through one path, and a vertical Helix has never seen becomes
a pack by fetching a URL.

**The three problems this has to solve**, none of which are optional:

1. **RDF has no notion of our node types.** ``owl:Class`` is not ``Entity``, and
   ``rdf:Property`` is not an edge. Classes map to ``Entity``, and only
   properties whose ``rdfs:range`` is another *class* become edges — a property
   ranging over ``xsd:string`` is an attribute, and turning it into an edge
   would fabricate a relationship to a datatype.

2. **Predicates must map onto the 24 registered edge types.** Registering a type
   is an approved act with an impact preview; an importer that invented types
   would route around it. Unmapped predicates are **dropped and counted**, never
   forced — an edge in an approximate type is a relationship the graph asserts
   in a type a query will trust, which is worse than one it does not carry.

3. **Published ontologies are large and mostly irrelevant to any one customer.**
   Schema.org whole would be 800 concepts nobody reviewed. Imports are therefore
   *scoped* — by namespace prefix, by a root class and its subclasses, or by an
   explicit list — and the scope is recorded on the pack so a reader knows which
   slice they got.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Iterable

#: RDF/OWL predicate  ->  Helix registered edge type.
#:
#: Only the structural relations that genuinely correspond. `rdfs:seeAlso` and
#: `owl:equivalentClass` are conspicuously absent from the mapped set: the first
#: is the generic "related to" that typed edges exist to avoid, and the second
#: asserts identity between two ontologies' classes, which is a merge decision a
#: human makes rather than something an importer performs.
PREDICATE_MAP: dict[str, str] = {
    "http://www.w3.org/2000/01/rdf-schema#subClassOf": "instance_of",
    "http://www.w3.org/2002/07/owl#sameAs": "same_as",
    "http://www.w3.org/2004/02/skos/core#broader": "part_of",
    # INVERSE of broader — see INVERSE_PREDICATES. Both mapped to `part_of`
    # with the subject as the source, which imported every `narrower` edge
    # pointing the wrong way: `skos:narrower(A, B)` says B is narrower than A,
    # so it is B that is part of A.
    "http://www.w3.org/2004/02/skos/core#narrower": "part_of",
    # `synonym_of`, NOT `same_as`.
    #
    # SKOS is deliberate that `exactMatch` is not `owl:sameAs`: it asserts two
    # concepts can be used interchangeably in retrieval, not that they are one
    # thing. Importing it as identity contradicted this module's own rule two
    # comments up — that identity "is a merge decision a human makes rather
    # than something an importer performs" — and `same_as` feeds canonical
    # merging in `compile_stages`.
    #
    # It also broke the round trip, which is what an ontology team does first:
    # the exporter writes `synonym_of` AS `skos:exactMatch`, so exporting a
    # lake and re-importing it proposed merging every synonym pair in it.
    "http://www.w3.org/2004/02/skos/core#exactMatch": "synonym_of",
    "http://www.w3.org/ns/prov#wasDerivedFrom": "derived_from",
    "http://www.w3.org/ns/prov#wasGeneratedBy": "derived_from",
    "http://www.w3.org/ns/prov#used": "consumed_by",
    "http://www.w3.org/ns/prov#wasAttributedTo": "owned_by",
    "http://purl.org/dc/terms/isPartOf": "part_of",
    "http://purl.org/dc/terms/hasPart": "part_of",
    "http://purl.org/dc/terms/isReplacedBy": "supersedes",
    "http://purl.org/dc/terms/conformsTo": "governs",
    "http://xmlns.com/foaf/0.1/member": "part_of",
    "http://www.w3.org/ns/org#memberOf": "part_of",
    "http://www.w3.org/ns/org#subOrganizationOf": "part_of",
}

#: Local-name fallback, applied when the full IRI is unknown.
#:
#: Vocabularies are wildly inconsistent about IRIs and strikingly consistent
#: about local names — a property called `partOf` means containment whether it
#: is `dcterms:isPartOf`, `ogit:isPartOf` or `acme:partOf`. Matching the local
#: name recovers a large fraction of a custom ontology's structure that an
#: IRI-only map would drop.
LOCAL_NAME_MAP: dict[str, str] = {
    "partof": "part_of", "ispartof": "part_of", "haspart": "part_of",
    "memberof": "part_of", "belongsto": "part_of", "contains": "part_of",
    "subclassof": "instance_of", "instanceof": "instance_of", "typeof": "instance_of",
    "sameas": "same_as", "equivalentto": "same_as",
    "derivedfrom": "derived_from", "generatedby": "derived_from",
    "produces": "derived_from", "creates": "derived_from",
    "measures": "measures", "monitors": "measures",
    "governs": "governs", "regulates": "governs", "conformsto": "governs",
    "constrains": "constrains", "restricts": "constrains",
    "appliesto": "applies_to", "serves": "serves", "provides": "serves",
    "owns": "owned_by", "ownedby": "owned_by", "operatedby": "owned_by",
    "uses": "consumed_by", "consumes": "consumed_by", "dependson": "consumed_by",
    "supersedes": "supersedes", "replaces": "supersedes",
    "invokes": "invokes", "triggers": "invokes",
    "mapsto": "maps_via", "groundedin": "grounded_in",
    "diagnoses": "diagnoses", "mitigates": "mitigates",
    "locatedin": "part_of", "locatedat": "part_of", "hostedon": "part_of",
}

#: Predicates whose Helix edge runs the OTHER WAY.
#:
#: An importer that always writes `from = subject` is correct only while every
#: mapped predicate reads in the same direction as its target edge. `broader`
#: and `narrower` are exact inverses of each other and both map to `part_of`,
#: so one of the two was necessarily backwards: `skos:narrower(A, B)` says B is
#: narrower than A, which is B part_of A.
#:
#: Silent, and worse than a dropped edge — a hierarchy imported upside down
#: still walks, still retrieves, and answers "what is this part of" with the
#: children.
INVERSE_PREDICATES: frozenset[str] = frozenset({
    "http://www.w3.org/2004/02/skos/core#narrower",
})


#: Predicates deliberately NOT mapped, and why. Kept as data so the importer can
#: distinguish "we chose not to" from "we have not got round to it".
DELIBERATELY_UNMAPPED = {
    "seealso": "The generic 'related to' that typed edge families exist to avoid.",
    "relatedmatch": "SKOS's own hedge — an unspecified association.",
    "equivalentclass": "Asserting two ontologies' classes are the same thing is a merge decision, not an import step.",
    "closematch": "A similarity claim, not a stated relationship.",
    # The transitive closures of broader/narrower. Importing them duplicates
    # what the direct hierarchy already implies, as edges nobody asserted —
    # and a graph carrying both its hierarchy and its own closure double-counts
    # every ancestor in any walk.
    "broadertransitive": "The closure of broader; the direct edges already imply it.",
    "narrowertransitive": "The closure of narrower; the direct edges already imply it.",
    "relates": "Unspecified by construction.",
    "affects": "Directional but untyped — could be governs, feeds or constrains.",
}

_DATATYPE_NS = (
    "http://www.w3.org/2001/XMLSchema#",
    "http://www.w3.org/1999/02/22-rdf-syntax-ns#langString",
    "http://www.w3.org/2000/01/rdf-schema#Literal",
)


@dataclass
class ImportStats:
    """What came in, and — as importantly — what did not."""

    classes: int = 0
    edges: int = 0
    skipped_datatype_properties: int = 0
    """Properties whose range is a literal. These are ATTRIBUTES of a concept,
    not relationships, and emitting them as edges would fabricate links to
    xsd:string."""
    dropped_predicates: dict[str, int] = field(default_factory=dict)
    out_of_scope: int = 0
    capped: int = 0
    """In-scope classes dropped because ``max_classes`` was reached.

    Kept apart from :attr:`out_of_scope` because they are opposite facts. A term
    outside the scope was never wanted; a capped term was wanted and did not fit.
    Reporting a truncation as a filter is how a partial import reads as a
    complete one.
    """
    deliberate: dict[str, int] = field(default_factory=dict)

    def report(self) -> str:
        lines = [f"{self.classes} classes, {self.edges} edges"]
        if self.skipped_datatype_properties:
            lines.append(f"{self.skipped_datatype_properties} datatype properties "
                         f"kept as attributes rather than edges")
        if self.capped:
            lines.append(f"TRUNCATED: {self.capped} further in-scope classes were not "
                         f"imported because the {self.classes + self.capped}-class branch "
                         f"exceeds this pack's limit")
        if self.out_of_scope:
            lines.append(f"{self.out_of_scope} terms outside the requested scope")
        if self.dropped_predicates:
            n = sum(self.dropped_predicates.values())
            top = sorted(self.dropped_predicates.items(), key=lambda kv: -kv[1])[:5]
            lines.append(f"{n} edges dropped on {len(self.dropped_predicates)} unmapped "
                         f"predicates ({', '.join(f'{k}×{v}' for k, v in top)})")
        return " · ".join(lines)


def map_predicate(iri: str) -> str | None:
    """Registry edge type for an RDF predicate, or ``None`` to drop it."""
    if iri in PREDICATE_MAP:
        return PREDICATE_MAP[iri]
    local = _local_name(iri).lower()
    if local in DELIBERATELY_UNMAPPED:
        return None
    return LOCAL_NAME_MAP.get(local)


def _local_name(iri: str) -> str:
    return re.split(r"[#/]", str(iri).rstrip("#/"))[-1]


def _label_of(graph, subject) -> str:
    from rdflib import RDFS, URIRef  # noqa: PLC0415
    from rdflib.namespace import SKOS  # noqa: PLC0415

    for pred in (RDFS.label, SKOS.prefLabel, URIRef("http://purl.org/dc/terms/title")):
        for o in graph.objects(subject, pred):
            text = str(o).strip()
            if text:
                return _present(text)
    # A CamelCase local name is the fallback, spaced out: `MedicalCondition`
    # reads far better as "Medical Condition" on a review screen, and an
    # unlabelled class is common in machine-generated ontologies.
    #
    # Acronyms stay whole. Splitting before every capital turns
    # `MiFIDRegulatedSecurity` into "Mi F I D Regulated Security", which is
    # worse than the raw identifier — and financial and clinical vocabularies
    # are full of acronyms (MiFID, ISIN, LEI, OTC, ICD, HbA1c), so this is the
    # common case in exactly the domains that matter.
    return _split_camel(_local_name(subject))


def _present(label: str) -> str:
    """A source's own label, made readable in a browse list.

    Every vocabulary has a house style and none of them is ours. FIBO labels are
    lowercase (`security`, `equity instrument`); Schema.org's are the CamelCase
    class name (`MedicalEntity`); OGIT's are already sentence case. Rendered
    side by side in one catalogue they read as three different products.

    Two narrow rules, and nothing else — the label is the source's words and
    stays them:

    * A single CamelCase token is spaced out, since `MedicalEntity` is the
      identifier rather than a phrase anyone wrote.
    * The first letter is capitalised, unless the label already starts with an
      acronym or otherwise carries internal capitals to preserve.
    """
    # `eCommerce`, `iPhone`, `eXtensible` — a single lowercase letter followed
    # by a capital is a deliberate lowercase prefix, not a word boundary, and
    # both rules below would damage it.
    if re.match(r"^[a-z][A-Z]", label):
        return label
    if " " not in label and re.search(r"[a-z][A-Z]", label):
        label = _split_camel(label)
    if label[:1].islower() and not label[:4].isupper():
        label = label[0].upper() + label[1:]
    return label


def _split_camel(name: str) -> str:
    """`MiFIDRegulatedSecurity` -> `MiFID Regulated Security`."""
    # Break where a run of capitals ends and a new word begins (FIDRegulated ->
    # FID Regulated), and where lower meets upper (Regulated Security).
    spaced = re.sub(r"(?<=[A-Z])(?=[A-Z][a-z])", " ", name)
    spaced = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", spaced)
    return spaced.strip()


def _comment_of(graph, subject) -> str:
    from rdflib import RDFS, URIRef  # noqa: PLC0415
    from rdflib.namespace import SKOS  # noqa: PLC0415

    for pred in (RDFS.comment, SKOS.definition,
                 URIRef("http://purl.org/dc/terms/description")):
        for o in graph.objects(subject, pred):
            text = " ".join(str(o).split())
            if text:
                return text
    return ""


def load_graph(source: str, fmt: str | None = None):
    """Parse a file path, a URL, or Turtle/RDF text into an rdflib Graph.

    rdflib does the work. This wrapper exists only so callers do not have to
    know which of `parse`'s many argument shapes applies, and so a parse failure
    carries the source in its message.
    """
    from rdflib import Graph  # noqa: PLC0415

    g = Graph()
    try:
        if source.strip().startswith(("@prefix", "<", "{")) or "\n" in source:
            g.parse(data=source, format=fmt or "turtle")
        else:
            g.parse(source, format=fmt)
    except Exception as exc:  # noqa: BLE001
        raise ValueError(f"Could not parse {source[:80]!r} as RDF: {exc}") from exc
    return g


def subclass_closure(graph, root_iri: str, *, max_depth: int = 12) -> set[str]:
    """A root class and everything transitively beneath it.

    The scoping mechanism that ``namespace_prefix`` cannot provide. Schema.org is
    1,010 classes under a SINGLE namespace, so a prefix filter selects all of it
    or none of it — and a pack preview reading "1,010 new concepts" is accepted
    unread or rejected outright. Slicing by branch is what makes a review
    possible: `MedicalEntity` and its descendants is a healthcare pack.

    Depth-bounded because a published vocabulary can carry a subclass cycle, and
    an unbounded walk over one does not return.
    """
    from rdflib import RDFS, URIRef  # noqa: PLC0415

    return set(subclass_depths(graph, root_iri, max_depth=max_depth))


def subclass_depths(graph, root_iri: str, *, max_depth: int = 12) -> dict[str, int]:
    """``iri -> hops from the root``, breadth-first.

    Depth is what makes a capped import useful rather than arbitrary. When a
    branch is larger than a pack's limit, the classes worth keeping are the ones
    NEAR THE ROOT — a steward adopting "Securities" wants `Security`, `Share`
    and `DebtSecurity`, not three hundred leaf classes that happen to sort
    first. Ordering by depth also makes the cut deterministic and stable across
    installs, which alphabetical order gives too but at the cost of taking a
    contiguous slice of one sub-namespace and calling it a domain.
    """
    from rdflib import RDFS, URIRef  # noqa: PLC0415

    root = URIRef(root_iri)
    depths: dict[str, int] = {str(root): 0}
    frontier = {root}
    for hop in range(1, max_depth + 1):
        nxt = set()
        for node in frontier:
            for sub in graph.subjects(RDFS.subClassOf, node):
                if str(sub) not in depths:
                    depths[str(sub)] = hop
                    nxt.add(sub)
        if not nxt:
            break
        frontier = nxt
    return depths


def extract(
    graph,
    *,
    namespace_prefix: str | None = None,
    include: Iterable[str] | None = None,
    root_class: str | None = None,
    path_prefix: str = "imported",
    max_classes: int = 500,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], ImportStats]:
    """Turn a graph into pack items.

    ``namespace_prefix`` scopes the import — Schema.org entire is 800 concepts
    nobody reviewed, and a pack whose preview says "800 new concepts" will be
    accepted unread or rejected outright. Scoping is not a performance
    consideration; it is what makes the review meaningful.
    """
    from rdflib import OWL, RDF, RDFS  # noqa: PLC0415

    stats = ImportStats()
    wanted = set(include or ())
    depths: dict[str, int] = {}
    if root_class:
        # A branch of the hierarchy, not a namespace. Combined with `include`
        # rather than replacing it, so a caller can take a branch plus a few
        # named extras.
        depths = subclass_depths(graph, root_class)
        wanted |= set(depths)

    def in_scope(term) -> bool:
        s = str(term)
        if wanted:
            return s in wanted or _local_name(s) in wanted
        if namespace_prefix:
            return s.startswith(namespace_prefix)
        return True

    # ---- classes ----------------------------------------------------------
    #
    # ORDERED, never set order. Python randomises string hashing per process, so
    # iterating the set directly means a pack capped at `max_classes` takes a
    # DIFFERENT 300 classes on every install — the same pack key holding
    # different content each time, with nothing in the counts to show it.
    #
    # Shallowest first when a root class was given, so a truncated pack is the
    # TOP of the branch. Alphabetical is the tiebreak and the fallback, which
    # only has to be deterministic since without a root there is no hierarchy to
    # be near the top of.
    #
    # The URIRef is kept, never reduced to a str: `graph.objects()` matches on
    # term identity, so a plain string finds nothing and every class silently
    # falls back to a camel-cased identifier — losing every `rdfs:label` in the
    # source while still producing a plausible-looking title.
    candidates = sorted(
        (
            c
            for c in set(graph.subjects(RDF.type, OWL.Class))
            | set(graph.subjects(RDF.type, RDFS.Class))
            if hasattr(c, "toPython") and not str(c).startswith("_:")
            # blank nodes are anonymous restrictions, not concepts
        ),
        key=lambda term: (depths.get(str(term), 1 << 30), str(term)),
    )

    classes: dict[str, dict[str, Any]] = {}
    for cls in candidates:
        if not in_scope(cls):
            stats.out_of_scope += 1
            continue
        if len(classes) >= max_classes:
            # NOT out_of_scope. This class IS in scope and we stopped taking
            # them, which is a truncation the steward has to be told about --
            # counting it as "outside the requested scope" makes a cap look like
            # a filter and hides the loss entirely.
            stats.capped += 1
            continue
        local = _local_name(cls)
        classes[str(cls)] = {
            "node_type": "Entity",
            "path": f"{path_prefix}/entities/{_slug(local)}",
            "title": _label_of(graph, cls),
            "description": _comment_of(graph, cls) or f"{_label_of(graph, cls)}, imported from RDF.",
            "iri": str(cls),
        }
    stats.classes = len(classes)

    # ---- edges ------------------------------------------------------------
    edges: list[dict[str, Any]] = []
    seen: set[tuple[str, str, str]] = set()

    def add_edge(subj: str, pred_iri: str, obj: str) -> None:
        # Scope FIRST, then mapping. The other order counted every unmapped
        # predicate anywhere in the source, so six packs sliced from one FIBO
        # file each reported the same 302 dropped edges — a number about the
        # file, printed on a pack, where a reader can only read it as this
        # pack's loss.
        if subj not in classes or obj not in classes:
            return
        etype = map_predicate(pred_iri)
        if etype is None:
            local = _local_name(pred_iri).lower()
            if local in DELIBERATELY_UNMAPPED:
                stats.deliberate[local] = stats.deliberate.get(local, 0) + 1
            else:
                stats.dropped_predicates[local] = stats.dropped_predicates.get(local, 0) + 1
            return
        # An inverse predicate reads the other way round: the Helix edge runs
        # from the OBJECT to the SUBJECT. Applied before dedupe so a graph
        # stating both `broader(A,B)` and `narrower(B,A)` — which is the same
        # fact twice, and common in published vocabularies — collapses to one
        # edge instead of two contradictory ones.
        src, dst = classes[subj]["path"], classes[obj]["path"]
        if pred_iri in INVERSE_PREDICATES:
            src, dst = dst, src

        key = (src, etype, dst)
        if key in seen or key[0] == key[2]:
            return
        seen.add(key)
        edges.append({
            "edge_type": etype,
            "from_path": src,
            "to_path": dst,
            "notes": f"{_local_name(pred_iri)} (from RDF)",
        })

    # Class hierarchy.
    for s, o in graph.subject_objects(RDFS.subClassOf):
        add_edge(str(s), str(RDFS.subClassOf), str(o))

    # Object properties: domain -> range, but ONLY where range is a class.
    for prop in set(graph.subjects(RDF.type, OWL.ObjectProperty)) | \
            set(graph.subjects(RDF.type, RDF.Property)):
        ranges = list(graph.objects(prop, RDFS.range))
        domains = list(graph.objects(prop, RDFS.domain))
        if not ranges or not domains:
            continue
        for rng in ranges:
            if any(str(rng).startswith(ns) for ns in _DATATYPE_NS):
                # A property ranging over a literal is an ATTRIBUTE of the
                # class, not a relationship. Emitting it as an edge would
                # fabricate a link to xsd:string.
                stats.skipped_datatype_properties += 1
                continue
            for dom in domains:
                add_edge(str(dom), str(prop), str(rng))

    stats.edges = len(edges)
    return list(classes.values()), edges, stats


def _slug(text: str) -> str:
    s = re.sub(r"(?<!^)(?=[A-Z])", "_", text)
    s = re.sub(r"[^a-zA-Z0-9]+", "_", s).strip("_").lower()
    return s or "concept"
