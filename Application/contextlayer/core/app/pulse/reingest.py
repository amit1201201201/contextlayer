"""Apply document discovery changes to the evidence layer incrementally.

``processed_at`` means a change was classified and a derivation was planned;
it does not mean new bytes reached a Document concept. ``evidence_applied_at``
is that independent checkpoint. New files enter as draft evidence; modified
files preserve their lifecycle. Both reuse the build's document ingester.
"""
from __future__ import annotations

import logging
import uuid
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

from sqlalchemy import text as sqltext

if TYPE_CHECKING:  # pragma: no cover
    from ..db.session import TenantSession

log = logging.getLogger("helix.pulse.reingest")

CONTENT_OPS = ("content_changed", "doc_modified", "object_added", "doc_added")
DOCUMENT_KINDS = ("document", "spreadsheet", "text")
MAX_DOCUMENTS_PER_SWEEP = 25


def pending(
    scoped: "TenantSession", *, lake_id: uuid.UUID,
    connection_id: uuid.UUID | None = None,
    event_ids: list[uuid.UUID] | None = None,
) -> list[dict[str, Any]]:
    """Unapplied file events joined to the exact discovered object."""
    rows = scoped.session.execute(
        sqltext(
            """
            SELECT DISTINCT ON (
                       e.connection_id,
                       COALESCE(e.detail->>'schema_name', o.schema_name, ''),
                       e.entity
                   )
                   e.id AS event_id, e.entity, e.op, e.kind,
                   e.connection_id, e.detail,
                   o.id AS object_id, o.schema_name, o.object_name,
                   o.object_kind, o.columns, o.declared_foreign_keys,
                   o.content_hash, o.suggested_sensitivity,
                   c.name AS connection_name, c.connector_kind,
                   c.connector_version
              FROM helix_change_events e
              JOIN helix_discovered_objects o
                ON o.org_id = e.org_id
               AND o.connection_id = e.connection_id
               AND o.object_name = e.entity
               AND (
                    (e.detail ? 'schema_name'
                     AND o.schema_name IS NOT DISTINCT FROM
                         NULLIF(e.detail->>'schema_name', ''))
                    OR
                    (NOT (e.detail ? 'schema_name')
                     AND 1 = (SELECT count(*)
                                FROM helix_discovered_objects only_o
                               WHERE only_o.org_id = e.org_id
                                 AND only_o.connection_id = e.connection_id
                                 AND only_o.object_name = e.entity
                                 AND only_o.disappeared_at IS NULL))
               )
               AND o.disappeared_at IS NULL
              JOIN helix_connections c
                ON c.org_id = e.org_id AND c.id = e.connection_id
             WHERE e.org_id = :org AND e.lake_id = :lake
               AND e.evidence_applied_at IS NULL
               AND e.dead_lettered_at IS NULL
               AND (e.op = ANY(:ops) OR e.kind = ANY(:ops))
               AND o.object_kind = ANY(:kinds)
               -- Files discovery exposes one row per physical document.
               -- Object-store discovery currently exposes prefixes, so it
               -- cannot yet honestly use this per-document application path.
               AND c.connector_kind = 'files'
               AND (CAST(:conn AS uuid) IS NULL
                    OR e.connection_id = CAST(:conn AS uuid))
               AND (CAST(:events AS uuid[]) IS NULL
                    OR e.id = ANY(CAST(:events AS uuid[])))
             ORDER BY e.connection_id,
                      COALESCE(e.detail->>'schema_name', o.schema_name, ''),
                      e.entity, e.captured_at DESC
             LIMIT :lim
            """
        ),
        {
            "org": scoped.org_id, "lake": lake_id, "conn": connection_id,
            # None means an operator explicitly asked to scan every pending
            # document event. An empty list means this derivation names no
            # document events and therefore must read none; conflating the two
            # let a safe row-change job apply a separate gated document edit.
            "events": event_ids,
            "ops": list(CONTENT_OPS), "kinds": list(DOCUMENT_KINDS),
            "lim": MAX_DOCUMENTS_PER_SWEEP,
        },
    ).all()
    return [dict(row._mapping) for row in rows]


def refresh(
    scoped: "TenantSession", *, lake_id: uuid.UUID,
    connection_id: uuid.UUID | None = None,
    event_ids: list[uuid.UUID] | None = None,
) -> dict[str, Any]:
    """Create or refresh each changed Document concept, one event at a time."""
    from .. import ledger  # noqa: PLC0415
    from ..db.session import keep_going  # noqa: PLC0415
    from ..graph.compile_stages import (  # noqa: PLC0415
        CompileScope,
        _ingest_document,
        _namespace_for,
    )

    out: dict[str, Any] = {
        "documents": 0, "new_documents": 0, "passages": 0,
        "failed": 0, "events_applied": 0, "reasons": [],
        "concept_ids": [], "product_ids": [],
    }
    touched_products: set[uuid.UUID | None] = set()

    for item in pending(
        scoped, lake_id=lake_id, connection_id=connection_id,
        event_ids=event_ids,
    ):
        scopes = _scopes(scoped, lake_id=lake_id, item=item)
        if not scopes:
            out["failed"] += 1
            out["reasons"].append(
                f"{item['entity']}: its connection is not bound to this lake or a product."
            )
            continue

        connection = SimpleNamespace(
            id=item["connection_id"], name=item["connection_name"],
            connector_kind=item["connector_kind"],
            connector_version=item["connector_version"],
        )
        obj = SimpleNamespace(
            id=item["object_id"], object_name=item["object_name"],
            schema_name=item["schema_name"], object_kind=item["object_kind"],
            columns=item.get("columns") or [],
            declared_foreign_keys=item.get("declared_foreign_keys") or [],
            content_hash=item.get("content_hash"),
            suggested_sensitivity=item.get("suggested_sensitivity"),
        )
        event_ok = True
        for product_id, existing in scopes.items():
            concept_id = None
            with keep_going(scoped, what=f"Pulse document {item['entity']}"):
                concept_id = _ingest_document(
                    scoped,
                    CompileScope(
                        lake_id=lake_id, product_id=product_id,
                        connection_ids=[item["connection_id"]],
                    ),
                    conn=connection, obj=obj,
                    namespace=_namespace_for(item["connection_name"]),
                    actor=ledger.Actor.process("pulse.document_ingest"),
                    emit=lambda _: None,
                    # New evidence can inform synthesis candidates but cannot
                    # enter a released answer until a steward activates it.
                    lifecycle=(existing["lifecycle"] if existing else "draft"),
                    concept_path=(existing["path"] if existing else None),
                )
            if concept_id is None:
                event_ok = False
                out["failed"] += 1
                out["reasons"].append(
                    f"{item['entity']}: evidence could not be stored for "
                    f"product {product_id or 'shared lake layer'}."
                )
                continue
            out["documents"] += 1
            out["new_documents"] += 0 if existing else 1
            out["concept_ids"].append(str(concept_id))
            touched_products.add(product_id)

            passages = scoped.session.execute(
                sqltext(
                    "SELECT count(*) FROM helix_passages "
                    " WHERE org_id = :o AND document_concept_id = :c"
                ),
                {"o": scoped.org_id, "c": concept_id},
            ).scalar() or 0
            out["passages"] += int(passages)

        if event_ok:
            scoped.session.execute(
                sqltext(
                    "UPDATE helix_change_events SET evidence_applied_at = now() "
                    " WHERE org_id = :o AND id = :e"
                ),
                {"o": scoped.org_id, "e": item["event_id"]},
            )
            out["events_applied"] += 1

    out["product_ids"] = [str(value) if value else None
                          for value in sorted(touched_products, key=str)]
    if out["documents"] or out["failed"]:
        log.info("pulse document ingest: %s", out)
    return out


def _scopes(
    scoped: "TenantSession", *, lake_id: uuid.UUID, item: dict[str, Any]
) -> dict[uuid.UUID | None, dict[str, Any] | None]:
    """Live binding scopes, enriched with a current matching document."""
    bound = scoped.session.execute(
        sqltext(
            "SELECT DISTINCT product_id FROM helix_source_bindings "
            " WHERE org_id = :o AND lake_id = :l AND connection_id = :c "
            "   AND unbound_at IS NULL"
        ),
        {"o": scoped.org_id, "l": lake_id, "c": item["connection_id"]},
    ).scalars().all()
    # No explicit binding means the legacy/inherited lake selection.
    scopes: dict[uuid.UUID | None, dict[str, Any] | None] = {
        value: None for value in (bound or [None])
    }

    current = scoped.session.execute(
        sqltext(
            """
            SELECT c.product_id, c.path, c.lifecycle,
                   CASE WHEN c.frontmatter->'physical_source'->>'connection_id' = :conn
                          AND c.frontmatter->'physical_source'->>'object' = :name
                          AND COALESCE(c.frontmatter->'physical_source'->>'schema', '') = :schema
                        THEN 1 ELSE 0 END AS exact_source
              FROM helix_concepts c
              JOIN helix_node_type_registry nt
                ON nt.id = c.node_type_id AND nt.org_id = c.org_id
             WHERE c.org_id = :org AND c.lake_id = :lake
               AND c.recorded_to IS NULL AND nt.key = 'Document'
               AND (
                    (c.frontmatter->'physical_source'->>'connection_id' = :conn
                     AND c.frontmatter->'physical_source'->>'object' = :name
                     AND COALESCE(c.frontmatter->'physical_source'->>'schema', '') = :schema)
                    OR (NOT (c.frontmatter ? 'physical_source') AND c.title = :name)
               )
             ORDER BY exact_source DESC
            """
        ),
        {
            "org": scoped.org_id, "lake": lake_id,
            "conn": str(item["connection_id"]), "name": item["object_name"],
            "schema": item.get("schema_name") or "",
        },
    ).all()
    for row in current:
        candidate = {
            "path": row.path, "lifecycle": row.lifecycle,
            "exact_source": bool(row.exact_source),
        }
        existing = scopes.get(row.product_id)
        if existing is None or (row.exact_source and not existing.get("exact_source")):
            scopes[row.product_id] = candidate
    return scopes
