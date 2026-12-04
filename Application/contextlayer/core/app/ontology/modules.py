"""Layered modules, and what a change to one actually reaches.

An ontology is not one flat set. It is layers that inherit: a shared core, an
industry vocabulary adopted from a standard, a tenant's own canonical terms, a
product's extensions, and finally the physical mappings. The layering is what
makes a rebuild proportionate — a change to a product's own extension cannot
affect anything above it, and a change to the core reaches everything.

**Layers are derived, not declared.** `helix_concepts.namespace` already
partitions a lake, and every concept already carries a layer through
`product_id`. Asking a customer to also draw a layer diagram would be asking
them to restate what the data says — and the two would drift.

**A digest per module is what makes "affected" answerable.** Recomputing the
whole graph to find out whether anything changed is the nightly rebuild this
exists to avoid; comparing a digest is one query. The digest is over the
concepts' own content hashes, so it moves when meaning moves and not when a
timestamp does.
"""

from __future__ import annotations

import hashlib
import uuid
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from sqlalchemy import text as sqltext

if TYPE_CHECKING:  # pragma: no cover
    from ..db.session import TenantSession


@dataclass
class Module:
    """One namespace within one layer, and what it currently contains."""

    namespace: str
    #: 0 = the lake's shared layer, 1 = a product's own. Numeric so "above" and
    #: "below" are comparable without a lookup table.
    layer: int
    concepts: int = 0
    digest: str = ""
    #: Namespaces this one's concepts point INTO. A module depends on what its
    #: concepts are grounded in or governed by — read from edges rather than
    #: declared, so it cannot be stale.
    depends_on: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return {
            "namespace": self.namespace, "layer": self.layer,
            "concepts": self.concepts, "digest": self.digest,
            "depends_on": self.depends_on,
        }


def inventory(
    scoped: "TenantSession", *, lake_id: uuid.UUID, product_id: uuid.UUID | None
) -> list[Module]:
    """Every module visible to this scope, with its content digest.

    The overlay applies: a product sees its own modules plus the lake's shared
    ones. The layer number comes from `product_id` rather than from a column
    somebody maintains, so it is always what the rows actually say.
    """
    rows = scoped.session.execute(
        sqltext(
            """
            SELECT COALESCE(c.namespace, '') AS namespace,
                   (c.product_id IS NOT NULL)::int AS layer,
                   count(*) AS concepts,
                   -- Over CONTENT hashes, ordered by path so the digest is a
                   -- function of the meaning rather than of row order or of
                   -- when anything was written.
                   string_agg(c.path || ':' || COALESCE(c.content_hash, ''),
                              E'\\n' ORDER BY c.path) AS material
              FROM helix_concepts c
             WHERE c.org_id = :org AND c.lake_id = :lake
               AND c.recorded_to IS NULL AND c.lifecycle <> 'retired'
               AND (c.product_id IS NULL OR c.product_id = :pid)
             GROUP BY 1, 2
             ORDER BY 2, 1
            """
        ),
        {"org": scoped.org_id, "lake": lake_id, "pid": product_id},
    ).all()

    modules = [
        Module(
            namespace=r.namespace, layer=r.layer, concepts=r.concepts,
            digest=hashlib.sha256((r.material or "").encode()).hexdigest(),
        )
        for r in rows
    ]

    deps = _dependencies(scoped, lake_id=lake_id, product_id=product_id)
    for m in modules:
        m.depends_on = sorted(deps.get((m.namespace, m.layer), set()) - {m.namespace})
    return modules


def _dependencies(
    scoped: "TenantSession", *, lake_id: uuid.UUID, product_id: uuid.UUID | None
) -> dict[tuple[str, int], set[str]]:
    """Which namespaces each module points into, from accepted edges.

    Only `grounding` and `governance` families. A `quality` edge — a synonym, a
    duplicate proposal — says two concepts are related, not that one depends on
    the other, and counting it would make every module depend on every module
    it shares a word with.
    """
    rows = scoped.session.execute(
        sqltext(
            """
            SELECT COALESCE(a.namespace, '') AS from_ns,
                   (a.product_id IS NOT NULL)::int AS from_layer,
                   COALESCE(b.namespace, '') AS to_ns
              FROM helix_edges e
              JOIN helix_edge_type_registry r
                ON r.id = e.edge_type_id AND r.org_id = e.org_id
              JOIN helix_concepts a ON a.id = e.from_concept_id AND a.recorded_to IS NULL
              JOIN helix_concepts b ON b.id = e.to_concept_id AND b.recorded_to IS NULL
             WHERE e.org_id = :org AND e.lake_id = :lake
               AND e.recorded_to IS NULL AND e.proposal_state = 'accepted'
               AND r.family IN ('grounding', 'governance')
               AND (e.product_id IS NULL OR e.product_id = :pid)
            """
        ),
        {"org": scoped.org_id, "lake": lake_id, "pid": product_id},
    ).all()

    out: dict[tuple[str, int], set[str]] = {}
    for r in rows:
        out.setdefault((r.from_ns, r.from_layer), set()).add(r.to_ns)
    return out


def dirty_set(before: list[Module], after: list[Module]) -> dict[str, Any]:
    """Which modules changed, and which are affected because they depend on one.

    The closure runs over `depends_on` and is bounded by the module count, so a
    dependency cycle — which a hand-authored graph can absolutely contain —
    terminates instead of hanging. A cycle in an ontology is a real thing to
    report, not a reason for the planner to stop responding.

    **Affected is not the same as changed**, and the two are returned
    separately. A module whose own digest is identical but whose dependency
    moved may still need re-evaluating; conflating them would tell a reviewer
    that something they did not touch was edited.
    """
    old = {(m.namespace, m.layer): m.digest for m in before}
    new = {(m.namespace, m.layer): m.digest for m in after}

    changed = {
        k for k in set(old) | set(new)
        if old.get(k) != new.get(k)
    }
    changed_ns = {ns for ns, _ in changed}

    # Reverse index: who depends on this namespace.
    dependents: dict[str, set[str]] = {}
    for m in after:
        for dep in m.depends_on:
            dependents.setdefault(dep, set()).add(m.namespace)

    affected: set[str] = set()
    frontier = set(changed_ns)
    for _ in range(len(after) + 1):
        nxt = {d for ns in frontier for d in dependents.get(ns, set())} - affected - changed_ns
        if not nxt:
            break
        affected |= nxt
        frontier = nxt

    return {
        "changed": sorted(changed_ns),
        "affected": sorted(affected),
        "unchanged": sorted(
            {ns for ns, _ in new} - changed_ns - affected
        ),
        # Stated because a proportionate rebuild is the whole claim, and a
        # number nobody can check is not evidence.
        "rebuild_fraction": (
            round(len(changed_ns | affected) / len(new), 3) if new else 0.0
        ),
    }
