"""
Mine the OGIT ontology into Helix ontology packs.

Run:
    python scripts/mine_ogit.py --survey          # what is extractable, per vertical
    python scripts/mine_ogit.py --emit  DIR       # write pack modules

OGIT (github.com/arago/OGIT) is a published, openly-licensed ontology of ~75
enterprise domains contributed by named organisations. It is a **vocabulary with
a governance model**, not software, which makes it exactly the right source for
starter packs: the content is standards-grounded and attributable rather than
invented by us.

**Where the edges are.** OGIT verbs (``NTO/*/verbs/*.ttl``) declare a name and a
description and — checked across all 265 of them — **no ``rdfs:domain`` or
``rdfs:range``**. Taken alone they would give a list of relationship names with
nothing to connect. The endpoints live on the *entity*, in ``ogit:allowed``::

    ogit:allowed (
        [ ogit.Academy:enrolledIn   ogit:Course ]
        [ ogit.Academy:resultedIn   ogit:Certificate ]
    )

That is ``source --verb--> target``, which is a real edge. Reading only the
verbs directory would have produced a glossary and called it an ontology.

**Verbs are mapped onto the registry, never invented.** Helix has 24 registered
edge types, and registering a new one is an approved act carrying an impact
preview. A pack that introduced its own would route around that. So each OGIT
verb is mapped to a registry type; an unmapped verb means the edge is **dropped
and counted**, and the count is printed rather than swallowed — a silently
discarded relationship is meaning the pack claimed to carry and did not.
"""

from __future__ import annotations

import argparse
import re
import sys
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass

OGIT = Path(r"C:\Users\durej\Downloads\Ontology-Innovation-Hub\OGIT-master")

#: OGIT verb  ->  Helix registered edge type.
#:
#: Deliberately conservative. A verb whose meaning is not clearly one of ours is
#: left unmapped and its edges are dropped, because forcing a relationship into
#: an approximate type is worse than not carrying it: the graph then asserts
#: something nobody said, and it asserts it in a type a query will trust.
#: OGIT verb  ->  (registered edge type, reverse the direction?)
#:
#: **The second element is the whole reason this is a tuple.** OGIT declares
#: inverse pairs — `Diagram consistsOf DiagramObject` and `DiagramObject
#: isPartOf Diagram` describe one containment from both ends. Mapping both onto
#: `part_of` while keeping direction turns a correct parent/child pair into
#:
#:     diagram --part_of--> diagram_object --part_of--> diagram
#:
#: a cycle in a transitive relation, which is not a hierarchy and which makes an
#: `impacted_by` blast radius reach everything. Four of fifteen packs shipped
#: with exactly this before the validator caught it.
#:
#: So an inverse verb carries `True` and its edge is emitted backwards. The
#: canonical direction for each family is fixed and stated: `part_of` points
#: CHILD to PARENT, `owned_by` points THING to OWNER, `derived_from` points
#: RESULT to SOURCE.
VERB_MAP: dict[str, tuple[str, bool]] = {
    # ---- part_of · child -> parent ----------------------------------------
    "ispartof": ("part_of", False), "partof": ("part_of", False),
    "belongs": ("part_of", False), "belongsto": ("part_of", False),
    "memberof": ("part_of", False), "ismemberof": ("part_of", False),
    "locatedin": ("part_of", False), "locatedat": ("part_of", False),
    "residesin": ("part_of", False), "installedin": ("part_of", False),
    "deployedon": ("part_of", False), "hostedon": ("part_of", False),
    "terminalof": ("part_of", False),
    #   ...and the INVERSES, emitted backwards
    "contains": ("part_of", True), "consistsof": ("part_of", True),
    "includes": ("part_of", True), "haspart": ("part_of", True),
    "hascomponent": ("part_of", True), "hasterminal": ("part_of", True),
    "groups": ("part_of", True), "has": ("part_of", True),
    # ---- serves · provider -> consumer ------------------------------------
    "serves": ("serves", False), "worksfor": ("serves", False),
    "worksin": ("serves", False), "assignedto": ("serves", False),
    "provides": ("serves", False), "supports": ("serves", False),
    "responsiblefor": ("serves", False), "manages": ("serves", False),
    "operates": ("serves", False),
    # ---- derived_from · result -> source ----------------------------------
    "derivedfrom": ("derived_from", False), "basedon": ("derived_from", False),
    "resultedin": ("derived_from", True), "resultsin": ("derived_from", True),
    "generates": ("derived_from", True), "generated": ("derived_from", True),
    "produces": ("derived_from", True), "creates": ("derived_from", True),
    # ---- governance -------------------------------------------------------
    "governs": ("governs", False), "regulates": ("governs", False),
    "mandates": ("governs", False),
    "complies": ("governs", True), "complieswith": ("governs", True),
    "conformsto": ("governs", True), "governedby": ("governs", True),
    "constrains": ("constrains", False), "restricts": ("constrains", False),
    "requires": ("constrains", False),
    "appliesto": ("applies_to", False),
    # ---- measurement ------------------------------------------------------
    "measures": ("measures", False), "monitors": ("measures", False),
    "evaluates": ("measures", False), "rates": ("measures", False),
    "scores": ("measures", False),
    # ---- typing / identity ------------------------------------------------
    "isinstanceof": ("instance_of", False), "instanceof": ("instance_of", False),
    "typeof": ("instance_of", False),
    "sameas": ("same_as", False), "identifies": ("same_as", False),
    # ---- grounding / mapping ----------------------------------------------
    "groundedin": ("grounded_in", False), "storedin": ("grounded_in", False),
    "mapsto": ("maps_via", False), "maps": ("maps_via", False),
    "correlates": ("maps_via", False),
    # ---- flow -------------------------------------------------------------
    "uses": ("consumed_by", True), "consumes": ("consumed_by", True),
    "reads": ("consumed_by", True), "dependson": ("consumed_by", True),
    "feeds": ("feeds", False), "sends": ("feeds", False),
    "transfers": ("feeds", False),
    # ---- ownership · thing -> owner ---------------------------------------
    "ownedby": ("owned_by", False), "operatedby": ("owned_by", False),
    "managedby": ("owned_by", False), "maintainedby": ("owned_by", False),
    "owns": ("owned_by", True),
    # ---- diagnosis / mitigation / lifecycle -------------------------------
    "diagnoses": ("diagnoses", False), "detects": ("diagnoses", False),
    "mitigates": ("mitigates", False), "resolves": ("mitigates", False),
    "fixes": ("mitigates", False),
    "supersedes": ("supersedes", False), "replaces": ("supersedes", False),
    "invokes": ("invokes", False), "calls": ("invokes", False),
    "triggers": ("invokes", False), "executes": ("invokes", False),
}

#: Verbs left UNMAPPED on purpose, and why.
#:
#: `relates` (55 occurrences), `affects` (57) and `corresponds` (41) are the
#: three largest sources of dropped edges, and mapping them would be the single
#: worst change available here. Helix's 24 typed families exist precisely so the
#: graph never carries a generic "related to" — a typed edge is what lets a
#: citation read "Bonus -> measures -> Compensation Rule" rather than four
#: disconnected chips, and what lets `impacted_by` mean something.
#:
#: An edge dropped is a relationship the pack does not claim. An edge forced
#: into an approximate type is a relationship the graph ASSERTS, in a type a
#: query will trust. The second is worse, so these stay dropped and counted.
DELIBERATELY_UNMAPPED = {
    "relates", "affects", "corresponds", "references", "connects", "extends",
    "causes",  # a genuine causal relation we have no family for
}

#: Verticals worth shipping as packs, and the OGIT namespaces each draws on.
#:
#: Grouped rather than one-pack-per-namespace: a steward thinks in business
#: domains, not in the contributing organisation's file layout, and a
#: 4-concept "Cost" pack is not a starting ontology.
VERTICALS: dict[str, dict] = {
    "healthcare": {"title": "Healthcare", "namespaces": ["Health"]},
    "financial_services": {"title": "Financial Services",
                           "namespaces": ["FinancialMarket", "Credit", "FinancialAccounting",
                                          "Accounting", "Cost", "Price"]},
    "it_operations": {"title": "IT Operations & Service Management",
                      "namespaces": ["ServiceManagement", "Datacenter", "Network",
                                     "Automation", "Software", "Integration"]},
    "manufacturing": {"title": "Manufacturing & Supply Chain",
                      "namespaces": ["Factory", "MRO", "MRP", "MaterialManagement",
                                     "Procurement", "PLM", "Transport"]},
    "hr_workforce": {"title": "HR & Workforce", "namespaces": ["HR", "Academy"]},
    "sales_marketing": {"title": "Sales & Marketing",
                        "namespaces": ["SalesDistribution", "Advertising", "CustomerSupport"]},
    "risk_compliance": {"title": "Risk, Legal & Compliance",
                        "namespaces": ["Compliance", "Legal", "Audit", "Security", "Auth"]},
    "data_governance": {"title": "Data & Knowledge",
                        "namespaces": ["Data", "DataProcessing", "Knowledge",
                                       "Documents", "Publications"]},
    "utilities_energy": {"title": "Utilities & Energy", "namespaces": ["Utilities", "Meteorology"]},
    "project_delivery": {"title": "Project Delivery", "namespaces": ["Project", "Schedule", "Forms"]},
}


@dataclass
class Entity:
    namespace: str
    name: str
    label: str
    description: str
    creator: str = ""
    #: ``(verb, target_entity)`` from ``ogit:allowed``.
    allowed: list[tuple[str, str]] = field(default_factory=list)


_LABEL = re.compile(r'rdfs:label\s+"((?:[^"\\]|\\.)*)"', re.S)
_DESC = re.compile(r'dcterms:description\s+"{3}(.*?)"{3}|dcterms:description\s+"((?:[^"\\]|\\.)*)"', re.S)
_CREATOR = re.compile(r'dcterms:creator\s+"((?:[^"\\]|\\.)*)"')
_ALLOWED = re.compile(r"ogit:allowed\s*\((.*?)\)\s*;", re.S)
_PAIR = re.compile(r"\[\s*([\w.:-]+)\s+([\w.:-]+)\s*\]")


def _local(term: str) -> str:
    """``ogit.Academy:enrolledIn`` -> ``enrolledIn``."""
    return term.split(":")[-1].strip()


def parse_entity(path: Path, namespace: str) -> Entity | None:
    text = path.read_text(encoding="utf-8", errors="replace")
    label_m = _LABEL.search(text)
    desc_m = _DESC.search(text)
    if not label_m:
        return None
    desc = ""
    if desc_m:
        desc = (desc_m.group(1) or desc_m.group(2) or "").strip()
    creator_m = _CREATOR.search(text)

    allowed: list[tuple[str, str]] = []
    block = _ALLOWED.search(text)
    if block:
        for verb, target in _PAIR.findall(block.group(1)):
            allowed.append((_local(verb), _local(target)))

    return Entity(
        namespace=namespace,
        name=path.stem,
        label=label_m.group(1),
        description=" ".join(desc.split()),
        creator=creator_m.group(1) if creator_m else "",
        allowed=allowed,
    )


def load_namespace(namespace: str) -> list[Entity]:
    """Every entity under a namespace, at ANY depth.

    Namespaces are not uniformly flat. `Health` has no `entities/` of its own —
    its content is at `NTO/Health/Diagnostics/entities/`, one level down. A glob
    fixed at `NTO/<ns>/entities` reports that namespace as empty, which is a
    fact about the glob and reads as a fact about OGIT.
    """
    root = OGIT / "NTO" / namespace
    if not root.is_dir():
        return []
    out = []
    for f in sorted(root.rglob("entities/*.ttl")):
        e = parse_entity(f, namespace)
        if e:
            out.append(e)
    return out


def survey() -> None:
    print(f"OGIT at {OGIT}\n")
    all_ns = sorted(p.name for p in (OGIT / "NTO").iterdir() if p.is_dir())
    print(f"{len(all_ns)} namespaces present\n")

    unmapped: Counter[str] = Counter()
    print(f"{'vertical':26} {'ns':>3} {'concepts':>9} {'edges':>6} {'dropped':>8}")
    print("-" * 62)
    totals = [0, 0, 0]
    for key, spec in VERTICALS.items():
        entities: list[Entity] = []
        for ns in spec["namespaces"]:
            entities.extend(load_namespace(ns))
        names = {e.name for e in entities}
        edges = dropped = 0
        for e in entities:
            for verb, target in e.allowed:
                if VERB_MAP.get(verb.lower()) and target in names:
                    edges += 1
                else:
                    dropped += 1
                    if not VERB_MAP.get(verb.lower()):
                        unmapped[verb] += 1
        print(f"{spec['title'][:25]:26} {len(spec['namespaces']):>3} "
              f"{len(entities):>9} {edges:>6} {dropped:>8}")
        totals[0] += len(entities); totals[1] += edges; totals[2] += dropped
    print("-" * 62)
    print(f"{'TOTAL':26} {'':>3} {totals[0]:>9} {totals[1]:>6} {totals[2]:>8}")

    print(f"\nTop unmapped verbs ({len(unmapped)} distinct) — edges dropped rather than")
    print("forced into an approximate registry type:")
    for verb, n in unmapped.most_common(12):
        print(f"    {verb:24} {n}")


def _find_cycle(pairs: list[tuple[str, str]]) -> list[str]:
    """One cycle as an ordered path, or []. Same algorithm as the validator's."""
    from collections import defaultdict
    adj = defaultdict(list)
    for a, b in pairs:
        adj[a].append(b)
    WHITE, GREY, BLACK = 0, 1, 2
    colour = defaultdict(int)
    for start in list(adj):
        if colour[start] != WHITE:
            continue
        stack, path = [(start, 0)], [start]
        colour[start] = GREY
        while stack:
            node, i = stack[-1]
            if i < len(adj[node]):
                stack[-1] = (node, i + 1)
                nxt = adj[node][i]
                if colour[nxt] == GREY:
                    return path[path.index(nxt):] + [nxt]
                if colour[nxt] == WHITE:
                    colour[nxt] = GREY
                    stack.append((nxt, 0))
                    path.append(nxt)
            else:
                colour[node] = BLACK
                stack.pop()
                path.pop()
    return []


def build(vertical_key: str) -> tuple[list[dict], list[dict], dict]:
    """One vertical, as pack concepts and edges.

    Returns the counts too, including what was dropped: a caller that installs
    this pack should be able to tell a steward how much of the source ontology
    survived the mapping onto registered edge types.
    """
    spec = VERTICALS[vertical_key]
    entities: list[Entity] = []
    for ns in spec["namespaces"]:
        entities.extend(load_namespace(ns))

    # Deduplicate by entity name across namespaces. OGIT reuses core types
    # (`Person`, `Organization`) in several namespaces, and importing each copy
    # would give a steward the same concept three times with three sources.
    by_name: dict[str, Entity] = {}
    for e in entities:
        if e.name not in by_name or len(e.description) > len(by_name[e.name].description):
            by_name[e.name] = e

    slug = lambda n: re.sub(r"[^a-z0-9]+", "_", re.sub(r"(?<!^)(?=[A-Z])", "_", n).lower()).strip("_")
    concepts = [
        {
            "node_type": "Entity",
            "path": f"{vertical_key}/entities/{slug(e.name)}",
            "title": e.label,
            "description": e.description or f"{e.label}, from the OGIT {e.namespace} namespace.",
            "frontmatter": {"ogit_namespace": e.namespace, "ogit_entity": e.name,
                            "creator": e.creator, "source": "OGIT (MIT)"},
        }
        for e in sorted(by_name.values(), key=lambda x: x.name)
    ]
    paths = {slug(e.name): c["path"] for e, c in zip(sorted(by_name.values(), key=lambda x: x.name), concepts)}

    edges, dropped, seen = [], 0, set()
    for e in by_name.values():
        src = paths.get(slug(e.name))
        for verb, target in e.allowed:
            mapping = VERB_MAP.get(verb.lower())
            dst = paths.get(slug(target))
            if not mapping or not dst or src == dst:
                dropped += 1
                continue
            etype, reverse = mapping
            # An inverse verb is the SAME edge read backwards, not a second
            # edge of the same type — see the note on VERB_MAP.
            a, b = (dst, src) if reverse else (src, dst)
            key = (a, etype, b)
            if key in seen:
                continue
            seen.add(key)
            edges.append({"edge_type": etype, "from_path": a, "to_path": b,
                          "notes": f"OGIT verb `{verb}`" + (" (inverse)" if reverse else "")})
    # ---- break cycles present in the SOURCE ontology -----------------------
    #
    # Not a mapping bug. OGIT's Accounting namespace declares
    #   CompanyEntity                 contains CompanySpecificCategorization
    #   CompanySpecificCategorization contains CompanyEntity
    # — mutual containment, which is a modelling error in the source. A
    # transitive relation that loops is not a hierarchy, and `impacted_by` walks
    # every transitive family, so one such pair makes a blast-radius report for
    # the whole pack reach everything.
    #
    # The edge is DROPPED and COUNTED rather than silently kept, and rather than
    # rejecting a 53-concept pack over one bad pair in somebody else's data.
    broken = []
    for family in ("part_of", "instance_of", "derived_from", "supersedes"):
        while True:
            fam = [(e["from_path"], e["to_path"]) for e in edges if e["edge_type"] == family]
            cycle = _find_cycle(fam)
            if not cycle:
                break
            a, b = cycle[0], cycle[1]
            before = len(edges)
            edges = [e for e in edges
                     if not (e["edge_type"] == family
                             and e["from_path"] == a and e["to_path"] == b)]
            if len(edges) == before:
                break  # could not remove it; stop rather than loop forever
            broken.append(f"{family}: {a.split('/')[-1]} -> {b.split('/')[-1]}")

    return concepts, edges, {"dropped_edges": dropped,
                             "namespaces": len(spec["namespaces"]),
                             "deduplicated": len(entities) - len(by_name),
                             "cycles_broken": broken}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--survey", action="store_true")
    ap.add_argument("--build", metavar="VERTICAL", help="print one vertical's pack")
    args = ap.parse_args()
    if not OGIT.exists():
        print(f"OGIT not found at {OGIT}")
        return 2
    if args.build:
        c, e, stats = build(args.build)
        print(f"{args.build}: {len(c)} concepts, {len(e)} edges, {stats}")
        for x in c[:5]:
            print(f"  {x['title']:26} {x['path']}")
        for x in e[:5]:
            print(f"  {x['from_path'].split('/')[-1]:24} --{x['edge_type']}--> {x['to_path'].split('/')[-1]}")
        return 0
    survey()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
