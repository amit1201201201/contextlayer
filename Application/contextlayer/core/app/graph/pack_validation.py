"""
Three-tier validation for an ontology pack.

**Ported from the AWS Context Ontology Accelerator** (Apache 2.0, Copyright
Amazon.com Inc. — ``packages/ontology-engine/src/coa_ontology/validation``),
adapted from its rdflib ``Graph`` model to Helix pack items. The tier model is
theirs and it is the useful part:

    tier1_blocking   error     the pack cannot be offered
    tier2_scoring    warning   offered, with a quality score
    tier3_review     info      offered, with a note for the steward

That split answers a question we were handling ad hoc: **which ontology problems
stop a release and which merely lower a score?** A validator that only ever
produced errors would make every imported pack unusable; one that only produced
warnings would let a broken taxonomy through.

**Why it matters more now than when there was one hand-written pack.** With 651
concepts arriving from OGIT namespaces and W3C ontologies, nobody has read the
content. A cycle in `part_of` or a pack that is really four disconnected islands
is invisible in a count and fatal in a graph — `impacted_by` walks a cycle
forever, and an island produces a concept no traversal can reach.

Of the accelerator's validators, these are ported:

* **taxonomy cycles** — theirs runs on `rdfs:subClassOf`; ours runs on every
  transitive edge family, because `part_of` and `derived_from` have the same
  problem and our graph walks all of them.
* **connectivity** — a pack whose concepts form several disconnected components.
* **label completeness** — concepts with no description a human can read.

Not ported, and why: **HermiT consistency** needs `owlready2` and an OWL
projection, which is worth doing once packs carry OWL axioms — ours carry typed
edges, and a reasoner over them would be checking a model we do not assert.
**SHACL** needs `pyshacl` and shapes per node type, which belongs with the
structured editors rather than here. Both are listed rather than quietly
dropped.
"""

from __future__ import annotations

from collections import defaultdict, deque
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any, Iterable


class Tier(StrEnum):
    BLOCKING = "tier1_blocking"
    SCORING = "tier2_scoring"
    REVIEW = "tier3_review"


class Severity(StrEnum):
    ERROR = "error"      # tier 1 — blocks
    WARNING = "warning"  # tier 2 — scored
    INFO = "info"        # tier 3 — flagged


@dataclass
class Finding:
    validator: str
    tier: Tier
    severity: Severity
    code: str
    message: str
    subjects: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return {
            "validator": self.validator, "tier": str(self.tier),
            "severity": str(self.severity), "code": self.code,
            "message": self.message, "subjects": self.subjects[:20],
        }


@dataclass
class Report:
    findings: list[Finding] = field(default_factory=list)
    concepts: int = 0
    edges: int = 0

    @property
    def blocking(self) -> list[Finding]:
        return [f for f in self.findings if f.tier == Tier.BLOCKING]

    @property
    def ok(self) -> bool:
        """A pack with a blocking finding is not offered. Everything else is."""
        return not self.blocking

    @property
    def score(self) -> int:
        """0-100. Warnings cost 5, info costs 1, a blocking finding costs 40.

        A score is a prioritisation aid, not a verdict — the verdict is `ok`.
        Quoting a score without the findings would reproduce exactly the problem
        the drill-through rule exists to prevent: a red number with no list.
        """
        penalty = sum({Severity.ERROR: 40, Severity.WARNING: 5, Severity.INFO: 1}[f.severity]
                      for f in self.findings)
        return max(0, 100 - penalty)

    def as_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok, "score": self.score,
            "concepts": self.concepts, "edges": self.edges,
            "counts": {
                t: sum(1 for f in self.findings if f.tier == t) for t in Tier
            },
            "findings": [f.as_dict() for f in self.findings],
        }


#: Edge families that are transitive and therefore must not contain a cycle.
#:
#: `part_of` is the obvious one — A part_of B part_of A is not a hierarchy. The
#: others matter because `impacted_by` is a deliberately UNBOUNDED recursive
#: walk: it has a visited-set guard, so a cycle does not hang it, but it does
#: make a blast radius report meaningless by reaching everything.
TRANSITIVE = {"part_of", "instance_of", "derived_from", "supersedes"}


def load_constraints(scoped) -> dict[str, tuple[list[str], list[str]]]:
    """`edge_type -> (allowed sources, allowed targets)` from the live registry.

    Read rather than hardcoded: a tenant may register a type, and a validator
    holding its own copy of the vocabulary would pass a pack the write path then
    refuses.
    """
    from sqlalchemy import text as sqltext  # noqa: PLC0415

    rows = scoped.session.execute(sqltext(
        "SELECT DISTINCT key, allowed_source_types, allowed_target_types "
        "FROM helix_edge_type_registry WHERE org_id = helix_current_org()"
    )).all()
    return {r.key: (list(r.allowed_source_types or []), list(r.allowed_target_types or []))
            for r in rows}


def validate(
    concepts: Iterable[dict],
    edges: Iterable[dict],
    constraints: dict[str, tuple[list[str], list[str]]] | None = None,
) -> Report:
    concepts = list(concepts)
    edges = list(edges)
    report = Report(concepts=len(concepts), edges=len(edges))
    paths = {c["path"] for c in concepts}
    node_type = {c["path"]: c.get("node_type", "Entity") for c in concepts}

    # ---- tier 1 · edges the write path will refuse -------------------------
    #
    # The registry constrains which NODE TYPES an edge may join: `measures` runs
    # Metric -> Entity, `serves` starts at a Skill, `governs` starts at a
    # Business Rule. A pack violating these installs looking clean and then
    # fails at accept, halfway through writing — which is the worst possible
    # moment to discover it, because some concepts have landed and none of the
    # relationships have.
    #
    # `constraints` is optional so the structural checks stay testable without a
    # database; when it is absent this check is SKIPPED rather than silently
    # passing, and callers with a session are expected to supply it.
    if constraints:
        bad: list[str] = []
        for e in edges:
            allowed = constraints.get(e["edge_type"])
            if allowed is None:
                bad.append(f"{e['edge_type']}: not a registered edge type")
                continue
            src_ok, tgt_ok = allowed
            st = node_type.get(e["from_path"])
            tt = node_type.get(e["to_path"])
            if src_ok and st and st not in src_ok:
                bad.append(f"{e['from_path']} ({st}) -{e['edge_type']}-> : "
                           f"source must be {', '.join(src_ok)}")
            elif tgt_ok and tt and tt not in tgt_ok:
                bad.append(f"-{e['edge_type']}-> {e['to_path']} ({tt}): "
                           f"target must be {', '.join(tgt_ok)}")
        if bad:
            report.findings.append(Finding(
                "type_constraints", Tier.BLOCKING, Severity.ERROR, "edge_type_violation",
                f"{len(bad)} edge(s) join node types the registry does not permit. The "
                f"write path refuses these, so the pack would fail part-way through "
                f"accept with concepts written and no relationships.",
                bad,
            ))

    # ---- tier 1 · dangling endpoints ---------------------------------------
    dangling = [e for e in edges if e["from_path"] not in paths or e["to_path"] not in paths]
    if dangling:
        report.findings.append(Finding(
            "endpoints", Tier.BLOCKING, Severity.ERROR, "dangling_edge",
            f"{len(dangling)} edge(s) reference a concept the pack does not define. "
            "Imported, they would be dropped and the pack would look complete.",
            [f"{e['from_path']} -{e['edge_type']}-> {e['to_path']}" for e in dangling],
        ))

    # ---- tier 1 · cycles in a transitive family ----------------------------
    for family in sorted(TRANSITIVE):
        cyc = _find_cycle([(e["from_path"], e["to_path"]) for e in edges
                           if e["edge_type"] == family])
        if cyc:
            report.findings.append(Finding(
                "taxonomy_cycle", Tier.BLOCKING, Severity.ERROR, f"cycle_in_{family}",
                f"`{family}` contains a cycle. A transitive relation that loops is not a "
                f"hierarchy, and it makes a blast-radius report reach everything.",
                cyc,
            ))

    # ---- connectivity · TWO findings, because they are two problems --------
    #
    # A single "disconnected" warning fired on all fifteen packs, which made it
    # a warning nobody reads. It was conflating:
    #
    #   · a concept with NO relationships — a leaf term, perfectly usable in a
    #     glossary, contributing nothing to traversal. Worth noting, not warning.
    #   · a pack that is genuinely several separate sub-ontologies bundled
    #     together — IT Operations was twelve. That is a packaging problem and
    #     the steward should be told before they accept it as one thing.
    components = _components(paths, [(e["from_path"], e["to_path"]) for e in edges])
    isolated = sorted(next(iter(c)) for c in components if len(c) == 1)
    islands = [c for c in components if len(c) > 1]

    if isolated:
        report.findings.append(Finding(
            "connectivity", Tier.REVIEW, Severity.INFO, "isolated_concepts",
            f"{len(isolated)} of {len(paths)} concept(s) carry no relationships. They are "
            f"usable as terms and will be found by search, but no graph traversal reaches "
            f"them — so they contribute nothing to an answer's citation path.",
            isolated,
        ))

    # More than one CLUSTER is the packaging signal. The threshold is on the
    # largest cluster's share: a pack whose main body holds most of the concepts
    # is coherent with some outliers; one where it holds a third is several
    # ontologies wearing one name.
    if len(islands) > 1:
        largest = max(len(c) for c in islands)
        share = largest / max(1, sum(len(c) for c in islands))
        severity = Severity.WARNING if share < 0.6 else Severity.INFO
        tier = Tier.SCORING if share < 0.6 else Tier.REVIEW
        report.findings.append(Finding(
            "connectivity", tier, severity, "fragmented",
            f"The connected concepts form {len(islands)} separate clusters; the largest "
            f"holds {largest} ({share:.0%} of connected concepts). "
            + ("This is several sub-ontologies bundled as one pack — a steward accepting "
               "it is accepting more than one thing."
               if share < 0.6 else
               "One main body with smaller satellites, which is usually fine."),
            [sorted(c)[0] for c in sorted(islands, key=len, reverse=True)[:8]],
        ))

    # ---- tier 3 · descriptions a human can read ----------------------------
    thin = [c["path"] for c in concepts
            if len((c.get("description") or "").strip()) < 25]
    if thin:
        report.findings.append(Finding(
            "label_completeness", Tier.REVIEW, Severity.INFO, "thin_description",
            f"{len(thin)} concept(s) have a description under 25 characters. An imported "
            f"ontology often carries the class name and nothing else, which a steward "
            f"cannot review and a reader cannot use.",
            thin,
        ))

    # ---- tier 3 · duplicate titles -----------------------------------------
    by_title: dict[str, list[str]] = defaultdict(list)
    for c in concepts:
        by_title[(c.get("title") or "").strip().lower()].append(c["path"])
    dupes = {t: ps for t, ps in by_title.items() if len(ps) > 1 and t}
    if dupes:
        report.findings.append(Finding(
            "ambiguous_match", Tier.REVIEW, Severity.INFO, "duplicate_title",
            f"{len(dupes)} title(s) appear on more than one concept. Merging across "
            f"source namespaces produces this, and a steward should decide whether they "
            f"are the same thing.",
            [f"{t}: {', '.join(ps)}" for t, ps in list(dupes.items())[:10]],
        ))

    return report


# ---------------------------------------------------------------------------
def _find_cycle(pairs: list[tuple[str, str]]) -> list[str]:
    """Return one cycle as an ordered path, or []. Iterative DFS.

    Iterative rather than recursive: a 278-concept pack with a long chain would
    otherwise risk the interpreter's recursion limit, and a validator that
    crashes on a large ontology is worse than one that reports nothing.
    """
    adj: dict[str, list[str]] = defaultdict(list)
    for a, b in pairs:
        adj[a].append(b)

    WHITE, GREY, BLACK = 0, 1, 2
    colour: dict[str, int] = defaultdict(int)

    for start in list(adj):
        if colour[start] != WHITE:
            continue
        stack: list[tuple[str, int]] = [(start, 0)]
        path: list[str] = [start]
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


def _components(nodes: set[str], pairs: list[tuple[str, str]]) -> list[set[str]]:
    """Weakly connected components — direction ignored deliberately.

    A concept reachable only by an incoming edge is still connected. Treating
    the graph as directed here would report every leaf as an island.
    """
    adj: dict[str, set[str]] = defaultdict(set)
    for a, b in pairs:
        if a in nodes and b in nodes:
            adj[a].add(b)
            adj[b].add(a)

    seen: set[str] = set()
    out: list[set[str]] = []
    for n in sorted(nodes):
        if n in seen:
            continue
        comp: set[str] = set()
        q = deque([n])
        seen.add(n)
        while q:
            cur = q.popleft()
            comp.add(cur)
            for nb in adj[cur]:
                if nb not in seen:
                    seen.add(nb)
                    q.append(nb)
        out.append(comp)
    return out
