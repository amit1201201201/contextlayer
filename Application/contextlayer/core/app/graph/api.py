"""Graph API v0 — **nobody touches helix_concepts or helix_edges directly.**

That discipline is what lets the storage engine be swapped later on measured
evidence rather than replaced in a panic. Four primitives, and **two of them are
bounded while two are not — the distinction is deliberate and must never blur:**

* ``neighborhood()`` — **BOUNDED at depth 3.** This is the *retrieval* primitive.
  The cap exists to keep the context window small, not because the graph cannot
  go further.
* ``paths()`` — returns the **walk**, so a citation reads
  *"Bonus → measures → Compensation Rule v2.1"* rather than four disconnected
  chips.
* ``impacted_by()`` — **DELIBERATELY UNBOUNDED.** A real blast radius runs
  column → metric → rule → product → dashboard → agent, which is five hops.
  Capping this at 3 reports a change as safe when it is not, so it is a
  recursive CTE with a visited-set cycle guard and a hard node ceiling instead.
* ``as_of()`` — resolves both clocks independently.

**Multi-hop is native, not bolted on.** A→B→C is ``neighborhood(A, depth=2)``;
*"is C reachable from A?"* is ``paths(A, C)``. Neither materialises anything.
Walking a path at query time is free; asserting a new direct A→C edge as fact is
*inference*, and inference is propose-only.

And the rule that outranks all of them: **the ``always_include`` block is
assembled before any similarity ranking, budget truncation or top-k cut, and
cannot be removed by any of them.**
"""
from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from typing import Any, Iterable, Sequence

from sqlalchemy import text as sqltext

from ..db.session import TenantSession
from ..errors import depth_cap_exceeded
from .asof import TemporalCoordinate, temporal_sql

#: The retrieval cap. Not a graph limit -- impacted_by() ignores it entirely.
MAX_RETRIEVAL_DEPTH = 3

#: Ceilings that turn a runaway traversal into a reported truncation rather than
#: a timeout. Exceeding one is never silent.
DEFAULT_MAX_NODES = 120
DEFAULT_MAX_FRONTIER = 400
IMPACT_NODE_CEILING = 5_000

#: Reaching a concept by these means it is ALWAYS in context.
MANDATORY_INBOUND = ("governs", "constrains")
MANDATORY_OUTBOUND = ("diagnoses", "applies_to")

#: The families blast radius walks. Grounding runs upstream to what a concept is
#: built from; consumption runs downstream to what reads it.
IMPACT_FAMILIES = ("grounding", "consumption")


@dataclass
class GraphNode:
    id: uuid.UUID
    path: str
    title: str | None
    node_type: str
    namespace: str | None
    product_id: uuid.UUID | None
    lifecycle: str
    sensitivity: str
    #: `None` marks a PINNED concept -- one that entered by attachment rather
    #: than ranking. The trimmer keys on this and structurally cannot reach it.
    rank: float | None = None
    inclusion_reason: str = "walk"
    depth: int = 0
    extra: dict[str, Any] = field(default_factory=dict)


@dataclass
class GraphEdge:
    from_id: uuid.UUID
    to_id: uuid.UUID
    edge_type: str
    family: str
    properties: dict[str, Any] = field(default_factory=dict)


@dataclass
class Neighborhood:
    nodes: list[GraphNode]
    edges: list[GraphEdge]
    #: ALWAYS reported. A silently partial subgraph is worse than a slow one,
    #: because nothing downstream can tell it was partial.
    truncated: bool = False
    truncation_reason: str | None = None
    resolved_at: dict[str, Any] = field(default_factory=dict)
    hop_ms: dict[str, float] = field(default_factory=dict)


def _layer_predicate(product_id: uuid.UUID | None, alias: str = "c") -> tuple[str, dict]:
    """The two-layer overlay, as a SQL fragment.

    A product sees **its own layer plus the lake-shared layer**. It never sees
    another product's — that is the containment rule the edge trigger enforces
    on writes, applied here on reads so the two cannot disagree.
    """
    if product_id is None:
        return f"{alias}.product_id IS NULL", {}
    return (
        f"({alias}.product_id = :product_id OR {alias}.product_id IS NULL)",
        {"product_id": product_id},
    )


def _row_to_node(r, *, depth: int = 0, reason: str = "walk", rank: float | None = None) -> GraphNode:
    return GraphNode(
        id=r.id, path=r.path, title=r.title, node_type=r.node_type,
        namespace=r.namespace, product_id=r.product_id, lifecycle=r.lifecycle,
        sensitivity=r.sensitivity,
        rank=rank, inclusion_reason=reason, depth=depth,
    )


_NODE_COLUMNS = """
    c.id, c.path, c.title, c.namespace, c.product_id, c.lifecycle,
    c.sensitivity, nt.key AS node_type
"""


def fetch_nodes(
    scoped: TenantSession,
    *,
    lake_id: uuid.UUID,
    concept_ids: Sequence[uuid.UUID],
    coord: TemporalCoordinate,
    product_id: uuid.UUID | None = None,
) -> list[GraphNode]:
    """Resolve ids to nodes at a temporal coordinate, honouring the overlay.

    Where the same ``(namespace, path)`` exists in both layers, the **product
    layer wins** — that is what makes overriding one concept possible without
    re-deriving the world around it.
    """
    if not concept_ids:
        return []

    temporal, tparams = temporal_sql("c", coord)
    layer, lparams = _layer_predicate(product_id)

    rows = scoped.session.execute(
        sqltext(
            f"""
            SELECT DISTINCT ON (c.namespace, c.path) {_NODE_COLUMNS}
            FROM helix_concepts c
            JOIN helix_node_type_registry nt
              ON nt.org_id = c.org_id AND nt.id = c.node_type_id
            WHERE c.lake_id = :lake
              AND c.id = ANY(:ids)
              AND {layer}
              AND {temporal}
            ORDER BY c.namespace, c.path,
                     (c.product_id IS NOT NULL) DESC,   -- product layer wins
                     c.recorded_from DESC
            """
        ),
        {"lake": lake_id, "ids": list(concept_ids), **tparams, **lparams},
    ).all()

    return [_row_to_node(r) for r in rows]


def neighborhood(
    scoped: TenantSession,
    *,
    lake_id: uuid.UUID,
    seeds: Sequence[uuid.UUID],
    depth: int = 2,
    edge_types: Sequence[str] | None = None,
    coord: TemporalCoordinate | None = None,
    product_id: uuid.UUID | None = None,
    direction: str = "out",
    max_nodes: int = DEFAULT_MAX_NODES,
    max_frontier: int = DEFAULT_MAX_FRONTIER,
) -> Neighborhood:
    """The retrieval primitive. **Exactly N indexed SELECTs for depth N.**

    One statement per hop over an ``ANY`` array — never a per-seed loop. A
    per-seed loop is the difference between two queries and two hundred, and it
    is invisible in a unit test with three seeds.

    ``direction`` decides which way the arrows may be followed.

    ``"out"`` — the default, and what this has always done — follows an edge
    only from its source. That is right for a walk that means "what does this
    lead to", and WRONG for one that means "what is connected to this": every
    edge pointing AT the seed is invisible. A metric that ``measures`` an
    entity, a rule that ``governs`` it and a dimension it is ``sliced_by`` are
    all inbound, so a concept drawer reporting six edges drew two of them and
    silently dropped the four that were about it rather than from it.

    ``"both"`` follows either end. Callers asking "what relates to this"
    want it; the retrieval pipeline deliberately does not change, because
    widening the walk widens every context package an agent is billed for, and
    that is a product decision rather than a bug fix. Retrieval already carries
    its own compensation for the gap in ``always_include``, which attaches
    governing rules unconditionally after the walk has missed them.
    """
    if direction not in ("out", "both"):
        raise ValueError(f"direction must be 'out' or 'both', not {direction!r}")
    import time

    if depth > MAX_RETRIEVAL_DEPTH:
        raise depth_cap_exceeded(
            details={"requested": depth, "cap": MAX_RETRIEVAL_DEPTH},
            message=(
                f"Traversal depth {depth} exceeds the retrieval cap of "
                f"{MAX_RETRIEVAL_DEPTH}. Use impacted_by() for blast radius."
            ),
        )

    coord = coord or TemporalCoordinate.live()
    temporal, tparams = temporal_sql("e", coord, kind="edge")
    layer, lparams = _layer_predicate(product_id, alias="e")

    visited: set[uuid.UUID] = set(seeds)
    frontier: list[uuid.UUID] = list(seeds)
    all_edges: list[GraphEdge] = []
    hop_ms: dict[str, float] = {}
    truncated = False
    reason: str | None = None

    for hop in range(1, depth + 1):
        if not frontier:
            break

        started = time.perf_counter()
        type_filter = "AND et.key = ANY(:types)" if edge_types else ""
        # Both ends in ONE statement, so "undirected" does not become two
        # queries per hop — the per-hop query budget is the whole point of this
        # function and a second SELECT would quietly double it.
        ends = (
            "e.from_concept_id = ANY(:frontier)"
            if direction == "out"
            else "(e.from_concept_id = ANY(:frontier)"
                 " OR e.to_concept_id = ANY(:frontier))"
        )

        rows = scoped.session.execute(
            sqltext(
                f"""
                SELECT e.from_concept_id, e.to_concept_id, e.properties,
                       et.key AS edge_type, e.family
                FROM helix_edges e
                JOIN helix_edge_type_registry et
                  ON et.org_id = e.org_id AND et.id = e.edge_type_id
                WHERE e.lake_id = :lake
                  AND {ends}
                  AND e.proposal_state = 'accepted'
                  AND {layer}
                  AND {temporal}
                  {type_filter}
                LIMIT :cap
                """
            ),
            {
                "lake": lake_id, "frontier": frontier, "cap": max_frontier,
                **({"types": list(edge_types)} if edge_types else {}),
                **tparams, **lparams,
            },
        ).all()
        hop_ms[f"hop{hop}"] = round((time.perf_counter() - started) * 1000, 2)

        if len(rows) >= max_frontier:
            truncated = True
            reason = f"frontier cap {max_frontier} reached at hop {hop}"

        next_frontier: list[uuid.UUID] = []
        for r in rows:
            all_edges.append(
                GraphEdge(r.from_concept_id, r.to_concept_id, r.edge_type,
                          r.family, r.properties or {})
            )
            # THE OTHER END, whichever it is. Walking to `to` unconditionally
            # would, under `both`, re-add the node we arrived from and leave
            # the node that actually extends the walk unvisited — the hop would
            # return edges and discover nothing.
            reached = (
                [r.to_concept_id]
                if direction == "out"
                else [r.from_concept_id, r.to_concept_id]
            )
            for nid in reached:
                if nid not in visited:
                    visited.add(nid)
                    next_frontier.append(nid)

        frontier = next_frontier
        if len(visited) >= max_nodes:
            truncated = True
            reason = reason or f"node cap {max_nodes} reached at hop {hop}"
            break

    started = time.perf_counter()
    nodes = fetch_nodes(
        scoped, lake_id=lake_id, concept_ids=list(visited), coord=coord,
        product_id=product_id,
    )
    hop_ms["resolve"] = round((time.perf_counter() - started) * 1000, 2)

    seed_set = set(seeds)
    for n in nodes:
        n.depth = 0 if n.id in seed_set else 1
        n.inclusion_reason = "seed" if n.id in seed_set else "walk"

    return Neighborhood(
        nodes=nodes, edges=all_edges, truncated=truncated,
        truncation_reason=reason, resolved_at=coord.echo(), hop_ms=hop_ms,
    )


def always_include(
    scoped: TenantSession,
    *,
    lake_id: uuid.UUID,
    node_ids: Sequence[uuid.UUID],
    coord: TemporalCoordinate | None = None,
    product_id: uuid.UUID | None = None,
    max_depth: int = 3,
) -> tuple[list[GraphNode], list[GraphEdge]]:
    """The constraint-completeness block. **The most important function here.**

    Any concept reachable from a node in play by ``governs``/``constrains``
    (inbound) or ``diagnoses``/``applies_to`` (outbound) is attached
    unconditionally — and so is any anti-definition on anything included.

    This is **attachment, not ranking**, and the distinction is the whole point.
    *"Never pause payroll runs without approval"* shares no vocabulary with
    *"can we hold this month's run while finance reconciles?"* — similarity
    search drops it every time, and the answer is then confidently wrong.

    Returned nodes carry ``rank=None``, which is the marker the trimmer keys on
    and structurally cannot remove.

    Runs transitively over the closure to ``max_depth``: a rule that is itself
    constrained by another rule brings that one too, because the second rule can
    override the first and an answer citing only the first would be wrong in
    exactly the cases that matter.
    """
    coord = coord or TemporalCoordinate.live()
    temporal, tparams = temporal_sql("e", coord, kind="edge")
    layer, lparams = _layer_predicate(product_id, alias="e")

    attached: dict[uuid.UUID, int] = {}
    edges: list[GraphEdge] = []
    frontier = list(node_ids)
    seen: set[uuid.UUID] = set(node_ids)

    for depth in range(1, max_depth + 1):
        if not frontier:
            break

        rows = scoped.session.execute(
            sqltext(
                f"""
                -- inbound: a rule that GOVERNS or CONSTRAINS something in play
                SELECT e.from_concept_id AS attached_id, e.to_concept_id AS anchor_id,
                       et.key AS edge_type, e.family, e.properties, 'inbound' AS dir
                FROM helix_edges e
                JOIN helix_edge_type_registry et
                  ON et.org_id = e.org_id AND et.id = e.edge_type_id
                WHERE e.lake_id = :lake
                  AND e.to_concept_id = ANY(:frontier)
                  AND et.key = ANY(:inbound)
                  AND e.proposal_state = 'accepted'
                  AND {layer} AND {temporal}

                UNION ALL

                -- outbound: a Skill that DIAGNOSES or APPLIES TO something in play
                SELECT e.from_concept_id AS attached_id, e.to_concept_id AS anchor_id,
                       et.key AS edge_type, e.family, e.properties, 'outbound' AS dir
                FROM helix_edges e
                JOIN helix_edge_type_registry et
                  ON et.org_id = e.org_id AND et.id = e.edge_type_id
                WHERE e.lake_id = :lake
                  AND e.to_concept_id = ANY(:frontier)
                  AND et.key = ANY(:outbound)
                  AND e.proposal_state = 'accepted'
                  AND {layer} AND {temporal}
                """
            ),
            {
                "lake": lake_id, "frontier": frontier,
                "inbound": list(MANDATORY_INBOUND),
                "outbound": list(MANDATORY_OUTBOUND),
                **tparams, **lparams,
            },
        ).all()

        next_frontier: list[uuid.UUID] = []
        for r in rows:
            edges.append(
                GraphEdge(r.attached_id, r.anchor_id, r.edge_type, r.family,
                          r.properties or {})
            )
            if r.attached_id not in seen:
                seen.add(r.attached_id)
                attached[r.attached_id] = depth
                next_frontier.append(r.attached_id)

        frontier = next_frontier

    nodes = fetch_nodes(
        scoped, lake_id=lake_id, concept_ids=list(attached), coord=coord,
        product_id=product_id,
    )
    for n in nodes:
        # rank=None is the pin. assemble.py partitions on it and its trimming
        # loop has no code path that reaches a pinned node.
        n.rank = None
        n.inclusion_reason = "constraint_completeness"
        n.depth = attached.get(n.id, 1)

    return nodes, edges


def paths(
    scoped: TenantSession,
    *,
    lake_id: uuid.UUID,
    from_id: uuid.UUID,
    to_id: uuid.UUID,
    max_depth: int = 4,
    coord: TemporalCoordinate | None = None,
    product_id: uuid.UUID | None = None,
) -> list[list[dict[str, Any]]]:
    """Return the **walk**, as typed triples.

    A citation that renders as *"Bonus → measures → Compensation Rule v2.1"* is
    a visibly better explanation than four disconnected chips, and it is the
    difference between an answer a reader can check and one they must trust.
    """
    coord = coord or TemporalCoordinate.live()
    temporal, tparams = temporal_sql("e", coord, kind="edge")
    layer, lparams = _layer_predicate(product_id, alias="e")

    rows = scoped.session.execute(
        sqltext(
            f"""
            WITH RECURSIVE walk AS (
                SELECT e.from_concept_id, e.to_concept_id, et.key AS edge_type,
                       1 AS depth,
                       ARRAY[e.from_concept_id, e.to_concept_id] AS visited,
                       ARRAY[jsonb_build_object(
                           'from', e.from_concept_id, 'edge_type', et.key,
                           'to', e.to_concept_id)] AS trail
                FROM helix_edges e
                JOIN helix_edge_type_registry et
                  ON et.org_id = e.org_id AND et.id = e.edge_type_id
                WHERE e.lake_id = :lake AND e.from_concept_id = :from_id
                  AND e.proposal_state = 'accepted'
                  AND {layer} AND {temporal}

                UNION ALL

                SELECT e.from_concept_id, e.to_concept_id, et.key,
                       w.depth + 1,
                       w.visited || e.to_concept_id,
                       w.trail || jsonb_build_object(
                           'from', e.from_concept_id, 'edge_type', et.key,
                           'to', e.to_concept_id)
                FROM walk w
                JOIN helix_edges e ON e.from_concept_id = w.to_concept_id
                JOIN helix_edge_type_registry et
                  ON et.org_id = e.org_id AND et.id = e.edge_type_id
                WHERE e.lake_id = :lake
                  AND w.depth < :max_depth
                  -- the cycle guard: without it a bidirectional pair of edges
                  -- recurses until the statement timeout
                  AND NOT (e.to_concept_id = ANY(w.visited))
                  AND e.proposal_state = 'accepted'
                  AND {layer} AND {temporal}
            )
            SELECT trail FROM walk WHERE to_concept_id = :to_id
            ORDER BY depth LIMIT 10
            """
        ),
        {
            "lake": lake_id, "from_id": from_id, "to_id": to_id,
            "max_depth": max_depth, **tparams, **lparams,
        },
    ).all()

    return [list(r.trail) for r in rows]


def impacted_by(
    scoped: TenantSession,
    *,
    lake_id: uuid.UUID,
    concept_ids: Sequence[uuid.UUID],
    coord: TemporalCoordinate | None = None,
    product_id: uuid.UUID | None = None,
    node_ceiling: int = IMPACT_NODE_CEILING,
) -> dict[str, Any]:
    """Blast radius. **UNBOUNDED transitive closure — deliberately.**

    *"What breaks if we drop ``hr_bonus.amount``?"* runs
    column → metric → rule → product → dashboard → agent. That is five hops. A
    depth cap of 3 would answer *"nothing downstream"* and be wrong in the
    direction that matters: **stopping early reports a change as safe when it is
    not.**

    Bounded instead by a visited-set cycle guard and a hard node ceiling, both
    of which report truncation rather than silently trimming the answer.
    """
    coord = coord or TemporalCoordinate.live()
    temporal, tparams = temporal_sql("e", coord, kind="edge")
    layer, lparams = _layer_predicate(product_id, alias="e")

    rows = scoped.session.execute(
        sqltext(
            f"""
            WITH RECURSIVE impact AS (
                SELECT e.to_concept_id AS id, 1 AS depth,
                       ARRAY[e.from_concept_id, e.to_concept_id] AS visited,
                       et.key AS via
                FROM helix_edges e
                JOIN helix_edge_type_registry et
                  ON et.org_id = e.org_id AND et.id = e.edge_type_id
                WHERE e.lake_id = :lake
                  AND e.from_concept_id = ANY(:roots)
                  AND e.family = ANY(:families)
                  AND e.proposal_state = 'accepted'
                  AND {layer} AND {temporal}

                UNION ALL

                SELECT e.to_concept_id, i.depth + 1,
                       i.visited || e.to_concept_id, et.key
                FROM impact i
                JOIN helix_edges e ON e.from_concept_id = i.id
                JOIN helix_edge_type_registry et
                  ON et.org_id = e.org_id AND et.id = e.edge_type_id
                WHERE e.lake_id = :lake
                  AND e.family = ANY(:families)
                  AND NOT (e.to_concept_id = ANY(i.visited))
                  AND e.proposal_state = 'accepted'
                  AND {layer} AND {temporal}
            )
            SELECT DISTINCT id, MIN(depth) AS depth, MIN(via) AS via
            FROM impact GROUP BY id LIMIT :ceiling
            """
        ),
        {
            "lake": lake_id, "roots": list(concept_ids),
            "families": list(IMPACT_FAMILIES), "ceiling": node_ceiling,
            **tparams, **lparams,
        },
    ).all()

    truncated = len(rows) >= node_ceiling
    nodes = fetch_nodes(
        scoped, lake_id=lake_id, concept_ids=[r.id for r in rows], coord=coord,
        product_id=product_id,
    )
    depth_by_id = {r.id: r.depth for r in rows}

    # Grouped BY CONSEQUENCE CLASS with a named owner on each, because
    # "affects 3 metrics" without names is not actionable.
    by_class: dict[str, list[dict[str, Any]]] = {}
    for n in nodes:
        cls = {
            "Metric": "metrics", "Business Rule": "rules",
            "Entity": "entities", "Source Table": "sources",
            "Document": "documents", "Skill": "skills",
        }.get(n.node_type, "other")
        by_class.setdefault(cls, []).append(
            {
                "id": str(n.id), "path": n.path, "title": n.title,
                "type": n.node_type, "depth": depth_by_id.get(n.id),
                "severity": _severity(n, depth_by_id.get(n.id, 1)),
            }
        )

    return {
        "roots": [str(c) for c in concept_ids],
        "by_class": by_class,
        "total": len(nodes),
        "max_depth_reached": max(depth_by_id.values(), default=0),
        "truncated": truncated,
        "truncation_reason": (
            f"node ceiling {node_ceiling} reached" if truncated else None
        ),
        "resolved_at": coord.echo(),
    }


def _severity(node: GraphNode, depth: int) -> str:
    """Severity from a **stated rule, not a model**.

    A heuristic anyone can read and argue with beats a score nobody can explain,
    particularly on a screen an approver uses to decide.
    """
    if node.node_type in ("Business Rule", "Metric") and depth <= 2:
        return "high"
    if depth <= 2:
        return "medium"
    return "low"
