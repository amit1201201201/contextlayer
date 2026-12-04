"""Column-level lineage — which pipe carries the water.

Table-level lineage answers "are these related?". This answers the question
the blast-radius philosophy actually promises: *what exactly breaks if this
column changes?* — by tracing individual columns from the source schemas into
the meaning objects that read them.

The recipe is DataHub's, adapted to Helix's shape: parse every piece of
governed SQL with **sqlglot**, resolve column references against the schemas
Connect already discovered, and emit column-to-column and column-to-concept
edges. Helix has an advantage the catalogue world lacks here: its SQL is not
scraped from a warehouse's query log — it is the *governed* SQL of sweep
bindings and metric recipes, every line authored or approved by a person. So
the provenance ladder stays honest:

* **declared** — the source schema itself says so (a foreign key).
* **settled** — a human wrote it into a governed binding: the joins inside a
  sweep source's SQL, the cross-source join keys, the input mappings. This
  includes the join SQL *cannot* make — `prescriptions.drug_code =
  drugs.agent_code` across two databases — which is precisely the edge worth
  drawing most prominently.
* **inferred** — parsed by the platform and confirmed by nobody: a metric
  formula's bare column resolved to the only table that has it. Drawn dashed;
  a resolution that is ambiguous is NOT drawn — it lands in `unresolved`,
  because a lineage diagram that guesses is worse than one that says it
  cannot tell.

Derived on read, stored nowhere — same law as the rest of lineage.
"""

from __future__ import annotations

import re
import uuid
from typing import TYPE_CHECKING, Any

from sqlalchemy import text as sqltext

if TYPE_CHECKING:  # pragma: no cover
    from ..db.session import TenantSession

MAX_NODES = 220

#: The shape `_parse_source` returns when there is nothing to parse with.
_NOTHING_PARSED: dict[str, Any] = {"tables": {}, "projections": {}, "joins": []}


def available() -> tuple[bool, str | None]:
    """Whether governed SQL can be parsed here, and why not if it cannot.

    Same contract as `compile.rdf_store.InProcessStore.available()`, because a
    caller should not have to learn a second way of asking.

    This matters more than the usual optional-dependency check. `columns_graph`
    already wrapped `_parse_source` in `except Exception`, so a missing sqlglot
    did not crash — it appended *"SQL did not parse: No module named
    'sqlglot'"* once per sweep source. That reads as **the operator's SQL being
    wrong**, on a screen whose entire job is to say what feeds what. Blaming
    an author for a dependency the deployment never installed is worse than
    the crash, because nobody goes looking for a missing package after being
    told their query is malformed.

    Note what does NOT depend on this: declared foreign keys come from the
    discovered schemas and are drawn either way, and table-level lineage
    (`mode=lineage`) never touches sqlglot at all.
    """
    try:
        import sqlglot  # noqa: F401,PLC0415

        return True, None
    except ImportError:  # pragma: no cover - optional dependency
        return False, (
            "sqlglot is not installed, so nothing here is parsed from SQL: "
            "declared foreign keys are still drawn, but the joins and reads "
            "inside governed sweep bindings and the columns behind metric "
            'recipes are not. Install the "graph" extra to enable them.'
        )


# --------------------------------------------------------------------------- #
#  SQL parsing — sqlglot, qualified against the discovered schemas
# --------------------------------------------------------------------------- #
def _parse_source(sql: str) -> dict[str, Any]:
    """One sweep source's SQL → tables, projection map, and its own joins.

    Returns:
      tables:      {alias_or_name: table_name}
      projections: {output_name: [(table, column), …]} — every base column a
                   projection reads; one entry for a plain column, several for
                   a derived expression (LEAST(a.x, b.x) reads both).
      joins:       [((table, col), (table, col))] equality pairs from ON
                   clauses.
    """
    import sqlglot
    from sqlglot import exp

    ast = sqlglot.parse_one(sql, read="postgres")

    tables: dict[str, str] = {}
    for t in ast.find_all(exp.Table):
        tables[t.alias_or_name] = t.name

    def base(col: exp.Column) -> tuple[str, str] | None:
        table = tables.get(col.table or "", None)
        if table is None and len(set(tables.values())) == 1:
            # Unqualified column in a single-table query is unambiguous.
            table = next(iter(tables.values()))
        return (table, col.name) if table else None

    projections: dict[str, list[tuple[str, str]]] = {}
    for sel in ast.selects:
        out = sel.alias_or_name
        cols = [b for c in sel.find_all(exp.Column) if (b := base(c))]
        if out and cols:
            projections[out] = cols

    joins: list[tuple[tuple[str, str], tuple[str, str]]] = []
    for j in ast.find_all(exp.Join):
        on = j.args.get("on")
        if on is None:
            continue
        for eq in on.find_all(exp.EQ):
            left, right = eq.left, eq.right
            if isinstance(left, exp.Column) and isinstance(right, exp.Column):
                lb, rb = base(left), base(right)
                if lb and rb:
                    joins.append((lb, rb))

    return {"tables": tables, "projections": projections, "joins": joins}


#: Bare column references in a metric formula: AVG(lactate_mmol) → lactate_mmol.
#: Parsed with sqlglot too — a formula is an expression, not a statement.
def _formula_columns(formula: str) -> list[str]:
    # Guarded, unlike the try below it: that one catches a formula that is
    # prose rather than SQL, which is expected. A missing sqlglot is a
    # different fact and was escaping past it, because the import sat outside.
    try:
        import sqlglot  # noqa: PLC0415
        from sqlglot import exp  # noqa: PLC0415
    except ImportError:  # pragma: no cover - optional dependency
        return []

    try:
        ast = sqlglot.parse_one(f"SELECT {formula}", read="postgres")
    except Exception:  # noqa: BLE001 — prose formulas ("COUNT of breaches") parse as nothing
        return []
    return sorted({c.name for c in ast.find_all(exp.Column)})


# --------------------------------------------------------------------------- #
#  The graph
# --------------------------------------------------------------------------- #
def columns_graph(
    scoped: "TenantSession",
    *,
    lake_id: uuid.UUID,
    product_id: uuid.UUID | None,
) -> dict[str, Any]:
    from .lineage import LineageEdge, LineageNode

    # ---- the discovered schemas in scope ---------------------------------- #
    objects = scoped.session.execute(
        sqltext(
            """
            SELECT o.id, o.object_name, o.columns, o.declared_foreign_keys,
                   cn.id AS connection_id, cn.name AS connection_name,
                   cn.connector_kind
              FROM helix_discovered_objects o
              JOIN helix_connections cn ON cn.id = o.connection_id
             WHERE o.disappeared_at IS NULL AND o.columns IS NOT NULL
               AND cn.connector_kind IN ('postgres', 'mysql')
            """
        ),
    ).all()

    #: table name → (connection_id, connection_name, columns). Also per
    #: connection for qualification of a single source's SQL.
    by_conn: dict[str, dict[str, Any]] = {}
    by_name: dict[str, list[Any]] = {}
    for o in objects:
        by_conn.setdefault(str(o.connection_id), {})[o.object_name] = o
        by_name.setdefault(o.object_name, []).append(o)

    nodes: dict[str, LineageNode] = {}
    edges: list[LineageEdge] = []
    unresolved: list[dict[str, str]] = []
    used_tables: set[str] = set()

    # Asked ONCE, before any parsing is attempted. Asking per source is what
    # produced one "your SQL is broken" entry per binding for a fact that is
    # about the deployment, not about any of them.
    sql_parsing, no_sql_parsing_because = available()

    def table_id(o: Any) -> str:
        return f"table:{o.connection_id}:{o.object_name}"

    def ensure_table(o: Any) -> str:
        nid = table_id(o)
        if nid not in nodes:
            nodes[nid] = LineageNode(
                id=nid, path=f"{o.connection_name}/{o.object_name}",
                title=o.object_name, node_type="Source Table",
                namespace=o.connection_name, depth=0,
                columns=list(o.columns or []),
            )
        used_tables.add(nid)
        return nid

    def resolve_table(name: str, connection_id: str | None = None) -> Any | None:
        if connection_id and name in by_conn.get(connection_id, {}):
            return by_conn[connection_id][name]
        hits = by_name.get(name, [])
        return hits[0] if len(hits) == 1 else None

    # ---- 1 · declared foreign keys (the schema's own testimony) ----------- #
    seen_fk: set[str] = set()
    for o in objects:
        for fk in o.declared_foreign_keys or []:
            target = resolve_table(fk.get("referred_table", ""), str(o.connection_id))
            if target is None:
                continue
            pairs = list(zip(fk.get("constrained_columns") or [],
                             fk.get("referred_columns") or []))
            key = fk.get("constraint_name") or f"{o.object_name}->{target.object_name}"
            if key in seen_fk:
                continue
            seen_fk.add(key)
            edges.append(LineageEdge(
                id=f"fk:{key}",
                from_id=ensure_table(o), to_id=ensure_table(target),
                edge_type="foreign_key", provenance="declared",
                label=", ".join(f"{a} → {b}" for a, b in pairs) or None,
                columns=[{"from": a, "to": b} for a, b in pairs],
            ))

    # ---- 2 · governed sweep bindings (a human wrote these) ---------------- #
    rules = scoped.session.execute(
        sqltext(
            """
            SELECT r.id, r.key, r.title, r.sweep, r.state,
                   (SELECT count(*) FROM helix_rule_violations v
                     WHERE v.org_id = r.org_id AND v.rule_id = r.id
                       AND v.cleared_at IS NULL
                       AND v.status IN ('open','real_issue')) AS open_violations
              FROM helix_decision_rules r
             WHERE r.org_id = :org AND r.lake_id = :lake AND r.sweep IS NOT NULL
               AND (r.product_id IS NULL OR r.product_id = :pid)
            """
        ),
        {"org": scoped.org_id, "lake": lake_id, "pid": product_id},
    ).all()

    for r in rules:
        rule_node = f"rule:{r.id}"
        nodes[rule_node] = LineageNode(
            id=rule_node, path=f"rules/{r.key}", title=r.title,
            node_type="Business Rule",
            namespace=(f"{r.open_violations} open breach(es)"
                       if r.open_violations else "patrolling rule"),
            depth=1,
        )

        spec = r.sweep or {}
        parsed: dict[str, dict[str, Any]] = {}
        conn_of_alias: dict[str, str | None] = {}
        for source in spec.get("sources", []):
            alias = source.get("alias", "")
            ref = str(source.get("connection", ""))
            conn_row = scoped.session.execute(
                sqltext("SELECT id FROM helix_connections "
                        " WHERE CAST(id AS text) = :r OR key = :r OR name = :r"),
                {"r": ref},
            ).first()
            conn_id = str(conn_row.id) if conn_row else None
            conn_of_alias[alias] = conn_id
            if not sql_parsing:
                # Reported once at the top level as `degraded`, not here: this
                # is not a fact about this binding's SQL.
                parsed[alias] = dict(_NOTHING_PARSED)
            else:
                try:
                    parsed[alias] = _parse_source(str(source.get("sql", "")))
                except Exception as exc:  # noqa: BLE001
                    unresolved.append({
                        "what": f"sweep source {alias!r} of rule {r.key!r}",
                        "why": f"SQL did not parse: {exc}",
                    })
                    parsed[alias] = dict(_NOTHING_PARSED)

            # Joins INSIDE one source's SQL — written by the rule's author.
            for (lt, lc), (rt, rc) in parsed[alias]["joins"]:
                lo, ro = resolve_table(lt, conn_id), resolve_table(rt, conn_id)
                if lo is None or ro is None:
                    continue
                edges.append(LineageEdge(
                    id=f"sweepjoin:{r.id}:{alias}:{lt}.{lc}={rt}.{rc}",
                    from_id=ensure_table(lo), to_id=ensure_table(ro),
                    edge_type="binding_join", provenance="settled",
                    label=f"{lc} = {rc}",
                    columns=[{"from": lc, "to": rc}],
                ))

        def base_cols(alias_ref: str) -> list[tuple[Any, str]]:
            """'alias.output' → [(discovered object, base column), …]."""
            alias, _, out = alias_ref.partition(".")
            src = parsed.get(alias)
            if src is None:
                return []
            resolved: list[tuple[Any, str]] = []
            for t, col in src["projections"].get(out, []):
                o = resolve_table(t, conn_of_alias.get(alias))
                if o is not None:
                    resolved.append((o, col))
            return resolved

        # Cross-source join keys — the join SQL cannot make. The reason this
        # view exists; drawn settled and labelled with the column pair.
        for j in spec.get("joins", []):
            for left_ref, right_ref in j.get("on", []):
                lefts, rights = base_cols(str(left_ref)), base_cols(str(right_ref))
                if not lefts or not rights:
                    unresolved.append({
                        "what": f"join {left_ref} = {right_ref} on rule {r.key!r}",
                        "why": "could not resolve one side to a discovered column",
                    })
                    continue
                for lo, lc in lefts:
                    for ro, rc in rights:
                        edges.append(LineageEdge(
                            id=f"xjoin:{r.id}:{lo.object_name}.{lc}={ro.object_name}.{rc}",
                            from_id=ensure_table(lo), to_id=ensure_table(ro),
                            edge_type="cross_source_join", provenance="settled",
                            label=f"{lc} = {rc} (cross-source)"
                            if lo.connection_id != ro.connection_id
                            else f"{lc} = {rc}",
                            columns=[{"from": lc, "to": rc}],
                        ))

        # Column → rule reads, through the input mapping.
        read_pairs: dict[str, set[str]] = {}
        for input_name, how in (spec.get("inputs") or {}).items():
            refs: list[str] = []
            if isinstance(how, str):
                refs = [how]
            elif isinstance(how, dict) and how.get("kind") == "map":
                refs = [str(how.get("from", ""))]
            elif isinstance(how, dict) and how.get("kind") == "product":
                refs = [str(x) for x in how.get("of", []) if not str(x).startswith("@")]
            for ref in refs:
                if ref.startswith("@"):
                    continue
                for o, col in base_cols(ref):
                    read_pairs.setdefault(table_id(o), set()).add(f"{col} → {input_name}")
                    ensure_table(o)
        for tid, pairs in read_pairs.items():
            edges.append(LineageEdge(
                id=f"reads:{r.id}:{tid}",
                from_id=tid, to_id=rule_node,
                edge_type="reads", provenance="settled",
                label=" · ".join(sorted(pairs)),
                columns=[{"from": p.split(" → ")[0], "to": p.split(" → ")[1]}
                         for p in sorted(pairs)],
            ))

    # ---- 3 · metric recipes (parsed; nobody confirmed — drawn dashed) ----- #
    metrics = scoped.session.execute(
        sqltext(
            """
            SELECT DISTINCT ON (c.path) c.id, c.path, c.title,
                   c.frontmatter->>'formula' AS formula,
                   c.frontmatter->>'unit' AS unit
              FROM helix_concepts c
              JOIN helix_node_type_registry nt ON nt.id = c.node_type_id
             WHERE c.lake_id = :lake AND c.recorded_to IS NULL
               AND nt.key = 'Metric'
               AND (c.product_id IS NULL OR c.product_id = :pid)
             ORDER BY c.path, c.product_id NULLS LAST
            """
        ),
        {"lake": lake_id, "pid": product_id},
    ).all()

    for m in metrics:
        if not m.formula:
            continue
        cols = _formula_columns(m.formula)
        hits: list[tuple[Any, str]] = []
        for col in cols:
            owners = [o for o in objects
                      if any(c.get("name") == col for c in (o.columns or []))]
            if len(owners) == 1:
                hits.append((owners[0], col))
            elif len(owners) > 1:
                unresolved.append({
                    "what": f"metric {m.title!r} column {col!r}",
                    "why": f"ambiguous — {len(owners)} tables carry it; "
                           f"ground the metric to settle it",
                })
        if not hits:
            continue
        metric_node = f"metric:{m.id}"
        nodes[metric_node] = LineageNode(
            id=metric_node, path=m.path, title=m.title, node_type="Metric",
            namespace=m.unit, depth=2,
        )
        for o, col in hits:
            edges.append(LineageEdge(
                id=f"feeds:{m.id}:{o.object_name}.{col}",
                from_id=ensure_table(o), to_id=metric_node,
                edge_type="feeds_metric", provenance="inferred",
                label=f"{col} (parsed from the recipe)",
                columns=[{"from": col, "to": m.title}],
            ))

    # Three rules declaring the same cross-source join is one fact, not three
    # arrows. Deduplicate on what the reader sees; reads-edges survive because
    # their to_id is the rule itself.
    unique: dict[tuple, LineageEdge] = {}
    for e in edges:
        unique.setdefault((e.from_id, e.to_id, e.edge_type, e.label), e)
    edges = list(unique.values())

    return {
        "nodes": [n.as_dict() for n in nodes.values()][:MAX_NODES],
        "edges": [e.as_dict() for e in edges],
        "truncated": len(nodes) > MAX_NODES,
        "cap": MAX_NODES,
        "unresolved": unresolved,
        # Present and non-null ONLY when a capability is off. A view that is
        # missing two of its three provenance tiers has to say so on the view,
        # not in a log — otherwise a sparse diagram reads as a simple estate.
        "degraded": no_sql_parsing_because,
        "note": (
            "Derived on read: foreign keys from the discovered schemas, joins "
            "and reads parsed from governed sweep bindings, metric feeds "
            "parsed from recipes. Ambiguous resolutions are listed, not drawn."
        ),
        "legend": {
            "declared": "The source schema itself says so — a foreign key.",
            "settled": "A human wrote it into a governed binding — including "
                       "the cross-source join keys SQL cannot express.",
            "inferred": "Parsed from a recipe and confirmed by nobody. Dashed.",
        },
    }
