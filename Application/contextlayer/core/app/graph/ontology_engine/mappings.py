"""Source-to-meaning mappings, as rows.

A mapping — *this business attribute reads that physical column* — has lived as
a `maps_to` STRING inside a JSONB array inside `helix_concepts.frontmatter`.
Two consequences, both verified rather than assumed:

* **Nothing read it.** One writer, zero readers. So *"which concepts read
  column X"* was not a slow query here; it had no implementation at all.
* **The key was a display name.** `_bind_columns` normalises to
  `f"{t.qualified}.{column}"`, and `Table.qualified` is
  `f"{self.source}.{self.name}"` where `source` is the CONNECTION'S NAME — so
  the stored key looks like `"HR Payroll (Neon).absence_records.staff_ref"`.
  Renaming a connection silently orphaned every mapping in the lake, with no
  foreign key and no error.

This module writes the row version, keyed on `object_id` — a real
`helix_discovered_objects` id the profile already resolved and then discarded.

**The frontmatter copy stays, and stays authoritative for rendering.** It is
what a reviewer reads on the concept and what the OKF bundle carries, so
removing it would change the artefact. The row is the queryable index over the
same fact, written in the same transaction — one writer, so the two cannot
drift apart the way two independent producers would.
"""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING, Any

from sqlalchemy import text as sqltext

if TYPE_CHECKING:  # pragma: no cover
    from ...db.session import TenantSession


def write_for_concept(
    scoped: "TenantSession",
    *,
    lake_id: uuid.UUID,
    product_id: uuid.UUID | None,
    concept_id: uuid.UUID,
    attributes: list[dict[str, Any]],
    job_id: uuid.UUID | None = None,
    created_by: uuid.UUID | None = None,
) -> int:
    """Replace this concept's mappings with the ones it now declares.

    Delete-then-insert rather than upsert: the attribute set is authored as a
    whole by each synthesis, so an attribute the engine stopped proposing must
    stop being a mapping. An upsert would leave the dropped one behind, and a
    stale mapping is worse than a missing one — it puts a concept in a blast
    radius it no longer belongs to.
    """
    scoped.session.execute(
        sqltext(
            "DELETE FROM helix_semantic_mappings "
            " WHERE org_id = :org AND concept_id = :cid"
        ),
        {"org": scoped.org_id, "cid": concept_id},
    )

    written = 0
    for a in attributes or []:
        phys = (a or {}).get("physical") or {}
        object_id, column = phys.get("object_id"), phys.get("column_name")
        if not object_id or not column:
            # An attribute the profile could not resolve to a real discovered
            # object. It stays in frontmatter as a stated claim; it does not
            # become an indexed mapping, because there is nothing to index it
            # against and a fabricated FK is worse than an absent row.
            continue

        # connection_id / schema / object name come from the discovered object
        # itself rather than from the string, which is the entire point of
        # keying on the id.
        obj = scoped.session.execute(
            sqltext(
                "SELECT connection_id, schema_name, object_name "
                "  FROM helix_discovered_objects "
                " WHERE org_id = :org AND id = :oid"
            ),
            {"org": scoped.org_id, "oid": object_id},
        ).first()
        if obj is None:
            continue

        scoped.session.execute(
            sqltext(
                """
                INSERT INTO helix_semantic_mappings
                    (org_id, lake_id, product_id, concept_id, attribute_name,
                     connection_id, object_id, schema_name, object_name,
                     column_name, semantic_role, role_coerced, proposed_role,
                     filter, is_derived, source, state, job_id, created_by,
                     data_class)
                VALUES (:org, :lake, :pid, :cid, :attr, :conn, :oid, :schema,
                        :oname, :col, :role, :coerced, :proposed, :filter,
                        :derived, 'ontology-engine', 'active', :job, :by,
                        'operational_metadata')
                """
            ),
            {
                "org": scoped.org_id, "lake": lake_id, "pid": product_id,
                "cid": concept_id, "attr": a.get("name"),
                "conn": obj.connection_id, "oid": object_id,
                "schema": obj.schema_name, "oname": obj.object_name,
                "col": column,
                "role": a.get("semantic_role") or "text",
                # Carried so an overruled judgement is reviewable. A money
                # column the model called `currency_amount` lands as `text`,
                # and without this there was no trace that it had been
                # downgraded — only the downgraded answer.
                "coerced": bool(a.get("role_coerced")),
                "proposed": a.get("proposed_role"),
                "filter": a.get("filter"),
                "derived": bool(a.get("is_derived")),
                "job": job_id, "by": created_by,
            },
        )
        written += 1
    return written


def backfill(
    scoped: "TenantSession",
    *,
    lake_id: uuid.UUID,
    product_id: uuid.UUID | None,
    created_by: uuid.UUID | None = None,
) -> dict[str, Any]:
    """Index the concepts that were synthesised before this module existed.

    Their frontmatter carries `maps_to` and no `physical` block, so the only
    key available is the string — `"HR Payroll (Neon).payslips.gross_amount"` —
    which embeds the connection's DISPLAY NAME. That is the defect the row
    format exists to fix, and a backfill cannot un-break it retroactively: if
    the connection has since been renamed, the string names a connection that no
    longer exists and there is nothing to resolve it against.

    So unresolved attributes are **counted and returned**, never guessed at and
    never silently dropped. `unresolved > 0` means those concepts still have no
    column-level evidence, and `_affected_concepts` will correctly decline to
    narrow them.

    Parsed from the RIGHT — column, then object, then whatever remains is the
    connection name — because connection names may contain anything a human
    types, while object and column names are identifiers.
    """
    rows = scoped.session.execute(
        sqltext(
            """
            SELECT c.id, c.frontmatter->'attributes' AS attrs
              FROM helix_concepts c
             WHERE c.org_id = :org AND c.lake_id = :lake
               AND c.product_id IS NOT DISTINCT FROM :pid
               AND c.recorded_to IS NULL
               AND jsonb_typeof(c.frontmatter->'attributes') = 'array'
               AND NOT EXISTS (
                     SELECT 1 FROM helix_semantic_mappings m
                      WHERE m.org_id = c.org_id AND m.concept_id = c.id
                        AND m.state = 'active')
            """
        ),
        {"org": scoped.org_id, "lake": lake_id, "pid": product_id},
    ).all()

    # (connection name, object name) -> (connection_id, object_id). Built once:
    # a per-attribute lookup would be one query per column of every concept.
    index: dict[tuple[str, str], tuple[uuid.UUID, uuid.UUID]] = {}
    ambiguous_names: set[str] = set()
    for o in scoped.session.execute(
        sqltext(
            """
            SELECT o.id AS object_id, o.connection_id, o.object_name, n.name AS conn_name
              FROM helix_discovered_objects o
              JOIN helix_connections n ON n.id = o.connection_id
             WHERE o.org_id = :org AND o.disappeared_at IS NULL
            """
        ),
        {"org": scoped.org_id},
    ).all():
        key = (o.conn_name, o.object_name)
        if key in index and index[key] != (o.connection_id, o.object_id):
            # Two connections with one name pointing at the same object name.
            # Picking either would attribute a concept to the wrong source.
            ambiguous_names.add(o.conn_name)
        index[key] = (o.connection_id, o.object_id)

    out = {"concepts": 0, "written": 0, "unresolved": 0, "unresolved_examples": []}
    for row in rows:
        wrote = 0
        for a in (row.attrs or []):
            if not isinstance(a, dict):
                continue
            maps_to = a.get("maps_to")
            phys = a.get("physical") or {}
            object_id, column = phys.get("object_id"), phys.get("column_name")
            conn_id = None

            if not (object_id and column) and isinstance(maps_to, str):
                parts = maps_to.rsplit(".", 2)
                if len(parts) == 3:
                    conn_name, obj_name, column = parts
                    resolved = index.get((conn_name, obj_name))
                    if resolved and conn_name not in ambiguous_names:
                        conn_id, object_id = resolved

            if not (object_id and column):
                out["unresolved"] += 1
                if len(out["unresolved_examples"]) < 8 and maps_to:
                    out["unresolved_examples"].append(str(maps_to))
                continue

            obj = scoped.session.execute(
                sqltext(
                    "SELECT connection_id, schema_name, object_name "
                    "  FROM helix_discovered_objects "
                    " WHERE org_id = :org AND id = :oid"
                ),
                {"org": scoped.org_id, "oid": object_id},
            ).first()
            if obj is None:
                out["unresolved"] += 1
                continue

            scoped.session.execute(
                sqltext(
                    """
                    INSERT INTO helix_semantic_mappings
                        (org_id, lake_id, product_id, concept_id, attribute_name,
                         connection_id, object_id, schema_name, object_name,
                         column_name, semantic_role, role_coerced, proposed_role,
                         filter, is_derived, source, state, created_by, data_class)
                    VALUES (:org, :lake, :pid, :cid, :attr, :conn, :oid, :schema,
                            :oname, :col, :role, :coerced, :proposed, :filter,
                            :derived, 'backfill', 'active', :by,
                            'operational_metadata')
                    ON CONFLICT (org_id, concept_id, attribute_name) DO NOTHING
                    """
                ),
                {
                    "org": scoped.org_id, "lake": lake_id, "pid": product_id,
                    "cid": row.id, "attr": a.get("name"),
                    "conn": conn_id or obj.connection_id, "oid": object_id,
                    "schema": obj.schema_name, "oname": obj.object_name,
                    "col": column,
                    "role": a.get("semantic_role") or "text",
                    "coerced": bool(a.get("role_coerced")),
                    "proposed": a.get("proposed_role"),
                    "filter": a.get("filter"),
                    "derived": bool(a.get("is_derived")),
                    "by": created_by,
                },
            )
            wrote += 1

        if wrote:
            out["concepts"] += 1
            out["written"] += wrote

    if ambiguous_names:
        out["ambiguous_connection_names"] = sorted(ambiguous_names)
    return out


def concepts_reading_column(
    scoped: "TenantSession",
    *,
    lake_id: uuid.UUID,
    product_id: uuid.UUID | None,
    object_name: str,
    column_name: str | None = None,
) -> list[uuid.UUID]:
    """Which concepts read this column — the question that had no answer.

    An indexed equality lookup, against a seed that was
    `title = :entity OR path LIKE '%' || :entity`: a leading-wildcard scan
    matching a *business title* against a *table name*, which by construction
    cannot see the rename the ontology engine exists to make (`rx_hdr` →
    `Prescription`).

    `column_name` is optional because a schema change may name the table only —
    but when the change event DOES carry the columns, passing them narrows the
    blast radius from "everything reading this table" to "everything reading
    what actually changed".
    """
    return list(
        scoped.session.execute(
            sqltext(
                """
                SELECT DISTINCT concept_id
                  FROM helix_semantic_mappings
                 WHERE org_id = :org AND lake_id = :lake
                   AND product_id IS NOT DISTINCT FROM :pid
                   AND object_name = :oname
                   AND (CAST(:col AS text) IS NULL OR column_name = CAST(:col AS text))
                   AND state = 'active'
                """
            ),
            {"org": scoped.org_id, "lake": lake_id, "pid": product_id,
             "oname": object_name, "col": column_name},
        ).scalars().all()
    )
