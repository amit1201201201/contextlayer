"""Lineage and the ER view — what feeds what, and how tables join.

Two questions that look the same on a screen and are not the same underneath:

* **Lineage** — *where did this come from, and what breaks if I change it?*
  Answered by walking the grounding and derivation families, in both directions
  from a chosen asset.
* **ER** — *how do these tables relate?* Answered from declared foreign keys and
  from join rules a human settled during mediation.

Both are **derived on read and stored nowhere**. A stored lineage graph is a
second copy of the truth that goes stale the first time somebody re-runs
EXTRACT, and it goes stale silently, which is the worst way for a lineage
diagram to be wrong.

**Provenance is on every edge.** An arrow drawn from a declared foreign key and
an arrow drawn from a model's guess must not look identical, so each edge says
which it is and the canvas renders inferred ones dashed. A lineage diagram that
presents a hypothesis as a fact is worse than no diagram, because people plan
migrations off it.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Literal

from sqlalchemy import text as sqltext

if TYPE_CHECKING:  # pragma: no cover
    from ..db.session import TenantSession

#: The families that mean "data moved". Everything else is meaning, not flow —
#: a `governs` edge is real and important and belongs on the Business Graph, not
#: on a lineage diagram, because nothing flows along it.
FLOW_EDGES = ("grounded_in", "derived_from", "feeds", "part_of", "surfaced_by")

#: The families that mean "these two tables relate", for the ER view.
RELATION_EDGES = ("joins_via", "maps_via", "same_as", "part_of")

MAX_NODES = 220


@dataclass
class LineageNode:
    id: str
    path: str
    title: str
    node_type: str
    namespace: str | None
    #: How many hops from the asset the user asked about. Negative is upstream.
    depth: int
    sensitivity: str | None = None
    columns: list[dict[str, Any]] = field(default_factory=list)
    #: Upstream/downstream counts NOT drawn, so the canvas can offer a `+`
    #: rather than silently truncating.
    more_upstream: int = 0
    more_downstream: int = 0

    def as_dict(self) -> dict[str, Any]:
        return {
            "id": self.id, "path": self.path, "title": self.title,
            "node_type": self.node_type, "namespace": self.namespace,
            "depth": self.depth, "sensitivity": self.sensitivity,
            "columns": self.columns,
            "more_upstream": self.more_upstream,
            "more_downstream": self.more_downstream,
        }


@dataclass
class LineageEdge:
    id: str
    from_id: str
    to_id: str
    edge_type: str
    #: `declared` (the source itself says so) · `settled` (a human decided) ·
    #: `inferred` (the platform proposed it and nobody has confirmed).
    provenance: Literal["declared", "settled", "inferred"]
    label: str | None = None
    columns: list[dict[str, str]] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return {
            "id": self.id, "from": self.from_id, "to": self.to_id,
            "edge_type": self.edge_type, "provenance": self.provenance,
            "label": self.label, "columns": self.columns,
        }


def _columns_for(scoped: "TenantSession", concept_ids: list[uuid.UUID]) -> dict[str, list[dict]]:
    """Column lists, read from the discovered object behind each concept.

    Read from the SOURCE rather than from the concept body: the body is prose a
    human may have edited, and a column list parsed back out of prose is a
    column list that disagrees with the database the first time somebody
    reformats a sentence.
    """
    if not concept_ids:
        return {}
    rows = scoped.session.execute(
        sqltext(
            """
            SELECT c.id, o.columns
              FROM helix_concepts c
              LEFT JOIN helix_connections conn
                ON conn.org_id = c.org_id
               AND btrim(regexp_replace(lower(conn.name), '[^a-z0-9]+', '_', 'g'),
                         '_') = split_part(c.path, '/', 1)
              LEFT JOIN helix_discovered_objects o
                ON o.org_id = c.org_id
               AND (
                    (c.frontmatter->'physical_source'->>'connection_id' = o.connection_id::text
                     AND c.frontmatter->'physical_source'->>'object' = o.object_name
                     AND COALESCE(c.frontmatter->'physical_source'->>'schema', '')
                         = COALESCE(o.schema_name, ''))
                    OR
                    (c.frontmatter->'physical_source' IS NULL
                     AND o.connection_id = conn.id
                     AND lower(o.object_name) = lower(split_part(c.path, '/', 3)))
               )
               AND o.disappeared_at IS NULL
             WHERE c.org_id = :org AND c.id = ANY(:ids)
            """
        ),
        {"org": scoped.org_id, "ids": concept_ids},
    ).mappings().all()

    out: dict[str, list[dict]] = {}
    for r in rows:
        cols = r["columns"] or []
        out[str(r["id"])] = [
            {
                "name": c.get("name"),
                "type": c.get("type"),
                "nullable": c.get("nullable", True),
                "primary_key": bool(c.get("primary_key") or c.get("is_primary_key")),
            }
            for c in cols
            if isinstance(c, dict) and c.get("name")
        ]
    return out


def _normalise_fk(fk: dict) -> dict | None:
    """One shape out of the two the connectors produce.

    A hand-written connector emits ``{column, references_table,
    references_column}``; SQLAlchemy reflection emits ``{constrained_columns,
    referred_table, referred_columns}``. Both are legitimate and both are in the
    catalogue today, so the reader normalises rather than the writers being made
    to agree retroactively — the second form carries composite keys, which the
    first cannot express, so neither is simply better.
    """
    table = fk.get("references_table") or fk.get("referred_table")
    if not table:
        return None
    from_cols = fk.get("constrained_columns") or (
        [fk["column"]] if fk.get("column") else []
    )
    to_cols = fk.get("referred_columns") or (
        [fk["references_column"]] if fk.get("references_column") else []
    )
    if not from_cols:
        return None
    return {
        "table": str(table),
        "columns": [
            {"from": str(a), "to": str(b)}
            for a, b in zip(from_cols, to_cols or from_cols)
        ],
        "name": fk.get("constraint_name"),
    }


def _fk_edges(
    scoped: "TenantSession", nodes: dict[str, "LineageNode"]
) -> list["LineageEdge"]:
    """ER edges from the sources' own declared foreign keys.

    **This is where an ER diagram actually comes from.** The edge table holds
    MEANING — what governs what, what measures what — and a foreign key is not
    meaning, it is the database's own statement about referential integrity. It
    never becomes an edge, so an ER view built only from the graph draws nothing
    and looks broken on a perfectly well-modelled estate.

    Matched within a namespace only. A foreign key names a table, not a system,
    and two source systems that both have a `customers` table do not reference
    each other's — joining them here would fabricate a relationship across a
    boundary the whole platform exists to keep honest.
    """
    ids = [uuid.UUID(n.id) for n in nodes.values()]
    if not ids:
        return []

    rows = scoped.session.execute(
        sqltext(
            """
            SELECT c.id, c.path, o.schema_name, o.object_name,
                   o.declared_foreign_keys
              FROM helix_concepts c
              LEFT JOIN helix_connections conn
                ON conn.org_id = c.org_id
               AND btrim(regexp_replace(lower(conn.name), '[^a-z0-9]+', '_', 'g'),
                         '_') = split_part(c.path, '/', 1)
              LEFT JOIN helix_discovered_objects o
                ON o.org_id = c.org_id
               AND (
                    (c.frontmatter->'physical_source'->>'connection_id' = o.connection_id::text
                     AND c.frontmatter->'physical_source'->>'object' = o.object_name
                     AND COALESCE(c.frontmatter->'physical_source'->>'schema', '')
                         = COALESCE(o.schema_name, ''))
                    OR
                    (c.frontmatter->'physical_source' IS NULL
                     AND o.connection_id = conn.id
                     AND lower(o.object_name) = lower(split_part(c.path, '/', 3)))
               )
               AND o.disappeared_at IS NULL
             WHERE c.org_id = :org AND c.id = ANY(:ids)
               AND o.declared_foreign_keys IS NOT NULL
            """
        ),
        {"org": scoped.org_id, "ids": ids},
    ).mappings().all()

    by_ns_name: dict[tuple[str, str, str], "LineageNode"] = {}
    for row in rows:
        node = nodes.get(str(row["id"]))
        if node is not None and row["object_name"]:
            ns = str(row["path"]).split("/")[0]
            by_ns_name[(ns, str(row["schema_name"] or "").lower(),
                        str(row["object_name"]).lower())] = node

    out: list["LineageEdge"] = []
    seen: set[tuple[str, str, str]] = set()
    for r in rows:
        ns = str(r["path"]).split("/")[0]
        for raw in (r["declared_foreign_keys"] or []):
            if not isinstance(raw, dict):
                continue
            fk = _normalise_fk(raw)
            if not fk:
                continue
            target_schema = str(
                raw.get("referred_schema") or raw.get("references_schema")
                or r["schema_name"] or ""
            ).lower()
            target = by_ns_name.get((ns, target_schema, fk["table"].lower()))
            if target is None or str(target.id) == str(r["id"]):
                continue
            key = (str(r["id"]), target.id, fk["columns"][0]["from"])
            if key in seen:
                continue
            seen.add(key)
            out.append(
                LineageEdge(
                    id=f"fk:{r['id']}:{target.id}:{fk['columns'][0]['from']}",
                    # The CHILD references the parent, so the arrow points from
                    # the table holding the key to the table that owns it.
                    from_id=str(r["id"]),
                    to_id=target.id,
                    edge_type="references",
                    provenance="declared",
                    label=" · ".join(f"{c['from']} → {c['to']}" for c in fk["columns"]),
                    columns=fk["columns"],
                )
            )
    return out


def _provenance_of(state: str | None, edge_type: str, inferred: bool) -> str:
    if state == "proposed" or inferred:
        return "inferred"
    if edge_type in ("joins_via", "maps_via", "same_as"):
        # A join that survived mediation was decided by a person. That is a
        # stronger claim than the source's own DDL, and it should not be
        # flattened into the same word.
        return "settled"
    return "declared"


def graph_for(
    scoped: "TenantSession",
    *,
    lake_id: uuid.UUID,
    root_id: uuid.UUID | None = None,
    product_id: uuid.UUID | None = None,
    depth: int = 2,
    mode: Literal["lineage", "er"] = "lineage",
    include_columns: bool = True,
) -> dict[str, Any]:
    """Build the drawing.

    ``root_id`` absent means *the whole lake* — capped, and the cap is reported
    rather than applied silently, because a diagram that quietly dropped half
    the estate is one somebody will plan a migration from.
    """
    families = FLOW_EDGES if mode == "lineage" else RELATION_EDGES
    layer = (
        "AND (c.product_id = :pid OR c.product_id IS NULL)"
        if product_id else "AND c.product_id IS NULL"
    )
    params: dict[str, Any] = {"org": scoped.org_id, "lake": lake_id}
    if product_id:
        params["pid"] = product_id

    # ---- the node set ----------------------------------------------------
    if root_id is None:
        rows = scoped.session.execute(
            sqltext(
                f"""
                SELECT c.id, c.path, c.title, c.namespace, c.sensitivity,
                       nt.key AS node_type
                  FROM helix_concepts c
                  JOIN helix_node_type_registry nt
                    ON nt.org_id = c.org_id AND nt.id = c.node_type_id
                 WHERE c.org_id = :org AND c.lake_id = :lake
                   AND c.recorded_to IS NULL AND c.lifecycle <> 'retired'
                   {layer}
                   AND nt.key IN ('Source Table', 'Entity', 'Metric', 'Document')
                 ORDER BY c.path
                 LIMIT :cap
                """
            ),
            {**params, "cap": MAX_NODES},
        ).mappings().all()
        ids = [r["id"] for r in rows]
        depths = {str(r["id"]): 0 for r in rows}
    else:
        # Walk out from the root in BOTH directions, recording the signed hop
        # so the canvas can lay upstream to the left and downstream to the
        # right without guessing which way an edge points.
        ids = [root_id]
        depths = {str(root_id): 0}
        frontier = [root_id]
        for hop in range(1, max(1, min(depth, 4)) + 1):
            if not frontier or len(ids) >= MAX_NODES:
                break
            nxt = scoped.session.execute(
                sqltext(
                    """
                    SELECT e.from_concept_id AS a, e.to_concept_id AS b
                      FROM helix_edges e
                      JOIN helix_edge_type_registry r
                        ON r.org_id = e.org_id AND r.id = e.edge_type_id
                     WHERE e.org_id = :org AND e.lake_id = :lake
                       AND r.key = ANY(:fams)
                       AND e.recorded_to IS NULL
                       AND (e.from_concept_id = ANY(:front)
                            OR e.to_concept_id = ANY(:front))
                    """
                ),
                {"org": scoped.org_id, "lake": lake_id,
                 "fams": list(families), "front": frontier},
            ).all()

            new: list[uuid.UUID] = []
            for a, b in nxt:
                for near, far, sign in ((a, b, 1), (b, a, -1)):
                    if near in frontier and str(far) not in depths:
                        depths[str(far)] = depths[str(near)] + sign * 1
                        new.append(far)
            new = list(dict.fromkeys(new))[: MAX_NODES - len(ids)]
            ids.extend(new)
            frontier = new

        rows = scoped.session.execute(
            sqltext(
                f"""
                SELECT c.id, c.path, c.title, c.namespace, c.sensitivity,
                       nt.key AS node_type
                  FROM helix_concepts c
                  JOIN helix_node_type_registry nt
                    ON nt.org_id = c.org_id AND nt.id = c.node_type_id
                 WHERE c.org_id = :org AND c.id = ANY(:ids)
                   AND c.recorded_to IS NULL
                   {layer}
                """
            ),
            {**params, "ids": ids},
        ).mappings().all()

    node_ids = [r["id"] for r in rows]
    cols = _columns_for(scoped, node_ids) if include_columns else {}

    nodes = {
        str(r["id"]): LineageNode(
            id=str(r["id"]), path=r["path"], title=r["title"] or r["path"],
            node_type=r["node_type"], namespace=r["namespace"],
            depth=depths.get(str(r["id"]), 0),
            sensitivity=r["sensitivity"], certification=r["certification"],
            columns=cols.get(str(r["id"]), []),
        )
        for r in rows
    }

    # ---- the edges between them -----------------------------------------
    edge_rows = scoped.session.execute(
        sqltext(
            """
            SELECT e.id, e.from_concept_id AS a, e.to_concept_id AS b,
                   e.proposal_state, e.provenance, e.properties, e.confidence,
                   e.inferred_by_rule, r.key AS edge_type, r.label
              FROM helix_edges e
              JOIN helix_edge_type_registry r
                ON r.org_id = e.org_id AND r.id = e.edge_type_id
             WHERE e.org_id = :org AND e.lake_id = :lake
               AND r.key = ANY(:fams)
               AND e.recorded_to IS NULL
               AND e.from_concept_id = ANY(:ids)
               AND e.to_concept_id = ANY(:ids)
            """
        ),
        {"org": scoped.org_id, "lake": lake_id,
         "fams": list(families), "ids": node_ids},
    ).mappings().all()

    edges: list[LineageEdge] = []
    for e in edge_rows:
        ev = e["properties"] or {}
        edges.append(
            LineageEdge(
                id=str(e["id"]), from_id=str(e["a"]), to_id=str(e["b"]),
                edge_type=e["edge_type"],
                provenance=_provenance_of(e["proposal_state"], e["edge_type"],
                                          bool(e["inferred_by_rule"])),
                label=e["label"],
                # Column-level detail where the edge carries it. A join rule
                # settled at MEDIATE knows exactly which columns matched, and
                # throwing that away leaves the ER view saying two tables
                # relate without saying how.
                columns=[
                    {"from": str(c.get("from") or c.get("left") or ""),
                     "to": str(c.get("to") or c.get("right") or "")}
                    for c in (ev.get("columns") or ev.get("join_columns") or [])
                    if isinstance(c, dict)
                ],
            )
        )

    # In ER mode the sources' own foreign keys are the point, and they are not
    # in the edge table at all.
    if mode == "er":
        edges.extend(_fk_edges(scoped, nodes))

    # ---- what we did NOT draw -------------------------------------------
    drawn = set(node_ids)
    if drawn:
        outside = scoped.session.execute(
            sqltext(
                """
                SELECT e.from_concept_id AS a, e.to_concept_id AS b
                  FROM helix_edges e
                  JOIN helix_edge_type_registry r
                    ON r.org_id = e.org_id AND r.id = e.edge_type_id
                 WHERE e.org_id = :org AND e.lake_id = :lake
                   AND r.key = ANY(:fams)
                   AND e.recorded_to IS NULL
                   AND (e.from_concept_id = ANY(:ids)) <> (e.to_concept_id = ANY(:ids))
                """
            ),
            {"org": scoped.org_id, "lake": lake_id,
             "fams": list(families), "ids": node_ids},
        ).all()
        for a, b in outside:
            if str(a) in nodes:
                nodes[str(a)].more_downstream += 1
            if str(b) in nodes:
                nodes[str(b)].more_upstream += 1

    truncated = len(node_ids) >= MAX_NODES
    return {
        "mode": mode,
        "root_id": str(root_id) if root_id else None,
        "nodes": [n.as_dict() for n in nodes.values()],
        "edges": [e.as_dict() for e in edges],
        "truncated": truncated,
        "cap": MAX_NODES,
        "note": (
            f"Showing {len(nodes)} of at most {MAX_NODES}. Expand a node to pull "
            f"in its neighbours."
            if truncated else
            "Derived on read from the graph — nothing here is a stored copy, so "
            "it cannot go stale."
        ),
        "legend": {
            "declared": "The source itself says so — a foreign key or a schema relationship.",
            "settled": "A human decided this during mediation.",
            "inferred": "The platform proposed it and nobody has confirmed it. Drawn dashed.",
        },
    }
