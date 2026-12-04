"""The governed data query — the operation `data:query` was granted for.

Three symptoms of one gap, all confirmed against the code:

* `pep.sql_predicate` — a row-filter SQL builder with **zero production
  callers**, while `authorise` records a `PolicyAction` saying the filter is
  "applied to governed SQL before execution".
* `data:query` — a scope in the frozen `identity.SCOPES` set, advertised to the
  grant UI as "Run governed SQL", passing grant validation, approved by a human
  — and checked by **no door**.
* `query_data` — advertised in the MCP primitives surface as a tool that does
  not exist.

So an approver could grant an authority that nothing honoured, and a product
owner could set row filters that nothing applied. Both are worse than a missing
feature: a permission that maps to nothing makes an access review meaningless.

**The consumer never supplies SQL, and that is the whole design.** They name a
CONCEPT already in the product and, optionally, columns. Helix resolves the
table, builds the statement and injects the row filters. Accepting raw SQL would
make every row filter defeatable by a subquery or a UNION — the filters would
become advisory, which is exactly what they must never be.

**Order matters and is the argument.** Row filters go into the WHERE clause
*before* execution; field masking is applied to the rows *after*. Filtering after
the fact means the rows were already read, and masking before means masking a
value the predicate still needs.
"""

from __future__ import annotations

import logging
import re
import uuid
from typing import Any
from urllib.parse import unquote

from sqlalchemy import text as sqltext

from .. import ledger
from ..db.session import TenantSession
from ..errors import invalid_action, not_found
from ..graph import api as graph_api
from .pep import Grant, MaskingPolicy, apply_masking, sql_predicate

log = logging.getLogger("helix.gateway.dataquery")

#: The most rows one call returns. A consumer-facing query with no ceiling is a
#: way to pull a customer's whole table over the wire one request at a time.
MAX_ROWS = 500
DEFAULT_ROWS = 100

#: A SQL identifier this module is willing to emit. Every name that reaches a
#: statement is ALSO checked against the discovered column list — this is the
#: second gate, not the only one.
_IDENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,62}")

#: `connection://{uuid}/{object_name}` — what EXTRACT writes into a Source Table
#: concept's `sources[].resource`.
_RESOURCE = re.compile(r"^connection://([0-9a-fA-F-]{36})/(.*)$")


def run(
    scoped: TenantSession,
    *,
    grant: Grant,
    row_filters: list[dict[str, Any]],
    actor: ledger.Actor,
    concept_path: str,
    columns: list[str] | None = None,
    limit: int | None = None,
    request_id: str | None = None,
) -> dict[str, Any]:
    """Read rows from the table a concept describes, under this grant's policy."""
    masking = MaskingPolicy(grant.masking_policy)
    rows_wanted = max(1, min(int(limit or DEFAULT_ROWS), MAX_ROWS))

    concept = _concept(scoped, grant=grant, path=concept_path)

    # SENSITIVITY FIRST. A grant that may not READ a concept must not be able to
    # query the table behind it — otherwise the cheapest way past a masking
    # policy is to ask for the rows instead of the description.
    if not masking.may_read(concept):
        raise not_found(
            reason_code="CONSUMPTION_NOT_READABLE",
            message="No such queryable concept in this product.",
            remediation="A grant that cannot read a concept cannot query its "
                        "source either.",
        )

    connection_id, schema_name, object_name = _resource(concept)
    known = _columns(
        scoped, connection_id=connection_id, schema_name=schema_name,
        object_name=object_name,
    )
    if not known:
        raise not_found(
            reason_code="CONSUMPTION_NO_SHAPE",
            message="The source object behind this concept is no longer catalogued.",
            remediation="Re-run discovery on the connection.",
        )

    selected = _select_list(columns, known)

    # ROW FILTERS, INTO THE STATEMENT. `sql_predicate` raises rather than
    # returning an empty predicate for a filter it cannot express — a row filter
    # that quietly disappears is the failure that discloses everything — so this
    # is deliberately not wrapped.
    predicate, params = sql_predicate(row_filters)

    # Every identifier here has already been matched against `_IDENT` AND found
    # in the discovered column list, so the quoting is the second control, not
    # the only one.
    projection = ", ".join('"' + c + '"' for c in selected)
    relation = (
        f'"{schema_name}"."{object_name}"' if schema_name
        else f'"{object_name}"'
    )
    statement = 'SELECT ' + projection + ' FROM ' + relation
    if predicate:
        statement += f" WHERE {predicate}"

    rows = _execute(
        scoped, connection_id=connection_id, statement=statement,
        params=params, limit=rows_wanted,
    )

    # FIELD MASKING, AFTER. The predicate needed the real values; the consumer
    # does not.
    actions: list[Any] = []
    masked = [apply_masking(r, grant.masking_policy or {}, actions=actions) for r in rows]

    entry_id = ledger.write(
        scoped,
        event_type="gateway.queried",
        actor=actor,
        subject_kind="product",
        subject_id=grant.product_id,
        lake_id=grant.lake_id,
        product_version_id=grant.product_version_id,
        payload={
            "mode": "data_query",
            "grant_id": str(grant.id),
            "concept": concept_path,
            "object": f"{schema_name}.{object_name}" if schema_name else object_name,
            "columns": selected,
            "row_filters": len(row_filters),
            "rows": len(masked),
        },
        correlation_id=request_id,
    )

    return {
        "concept": concept_path,
        "columns": selected,
        "rows": masked,
        "row_count": len(masked),
        # SAID, not implied. A consumer that received 12 rows must be able to
        # tell "there are 12" from "your grant filters the rest away".
        "policy": {
            "row_filters_applied": len(row_filters),
            "predicate_applied": bool(predicate),
            "field_actions": [a.as_dict() for a in actions],
            "truncated": len(masked) >= rows_wanted,
        },
        "ledger_id": str(entry_id),
        "authority": {
            "read_only": True,
            "note": (
                "Rows are read under a read-only transaction with a statement "
                "timeout. A grant never implies authority to write."
            ),
        },
    }


def _concept(scoped: TenantSession, *, grant: Grant, path: str):
    """The Source Table concept, inside this grant's layer.

    `_layer_predicate`, not `lake_id` alone: a consumer holding a grant for one
    product must not be able to name a path belonging to another product in the
    same lake and read its rows.
    """
    layer_sql, layer_params = graph_api._layer_predicate(grant.product_id)
    row = scoped.session.execute(
        sqltext(
            "SELECT c.id, c.path, c.title, c.sensitivity, c.frontmatter, "
            "       nt.key AS node_type "
            "  FROM helix_concepts c "
            "  JOIN helix_node_type_registry nt ON nt.id = c.node_type_id "
            " WHERE c.lake_id = :l AND c.path = :p AND c.recorded_to IS NULL "
            f"   AND {layer_sql}"
        ),
        {"l": grant.lake_id, "p": path, **layer_params},
    ).first()

    if row is None or row.node_type != "Source Table":
        # One refusal for "no such concept" and "that concept is not a table":
        # distinguishing them would let a consumer enumerate what exists.
        raise not_found(
            reason_code="CONSUMPTION_NOT_QUERYABLE",
            message="No such queryable concept in this product.",
            remediation="Only a Source Table concept has rows behind it. Use "
                        "`index` to list what this product exposes.",
        )
    return row


def _resource(concept) -> tuple[uuid.UUID, str | None, str]:
    """`(connection_id, schema_name, object_name)` from provenance.

    Read off the CONCEPT rather than taken from the request, so a consumer
    cannot name a table the product does not model.
    """
    frontmatter = concept.frontmatter or {}
    physical = frontmatter.get("physical_source") or {}
    try:
        connection_id = uuid.UUID(str(physical.get("connection_id")))
    except (TypeError, ValueError, AttributeError):
        connection_id = None
    if connection_id:
        schema = str(physical.get("schema") or "") or None
        name = str(physical.get("object") or "")
        if ((schema is None or _IDENT.fullmatch(schema))
                and _IDENT.fullmatch(name)):
            return connection_id, schema, name

    sources = frontmatter.get("sources") or []
    for s in sources:
        m = _RESOURCE.match(str((s or {}).get("resource") or ""))
        if m:
            parts = m.group(2).split("/", 1)
            if len(parts) == 2:
                schema = unquote(parts[0]) or None
                name = unquote(parts[1])
            else:
                schema, name = None, unquote(parts[0])
            if ((schema is not None and not _IDENT.fullmatch(schema))
                    or not _IDENT.fullmatch(name)):
                break
            return uuid.UUID(m.group(1)), schema, name
    raise not_found(
        reason_code="CONSUMPTION_NO_SOURCE",
        message="This concept does not record a source table it came from.",
        remediation="Re-run the build so the concept carries its provenance.",
    )


def _columns(
    scoped: TenantSession, *, connection_id: uuid.UUID,
    schema_name: str | None, object_name: str
) -> list[str]:
    """The columns discovery actually found. The allow-list for a SELECT."""
    row = scoped.session.execute(
        sqltext(
            "SELECT columns FROM helix_discovered_objects "
            " WHERE org_id = helix_current_org() AND connection_id = :c "
            "   AND object_name = :o "
            "   AND schema_name IS NOT DISTINCT FROM :s "
            "   AND disappeared_at IS NULL LIMIT 1"
        ),
        {"c": connection_id, "s": schema_name, "o": object_name},
    ).first()
    if row is None:
        return []
    out = []
    for col in (row.columns or []):
        name = str((col or {}).get("name") or (col or {}).get("column_name") or "")
        if _IDENT.fullmatch(name):
            out.append(name)
    return out


def _select_list(requested: list[str] | None, known: list[str]) -> list[str]:
    """The columns to read — always a subset of what discovery catalogued.

    `SELECT *` is never emitted. A column added to the source between builds
    would otherwise be served to a consumer before anybody classified its
    sensitivity, which is how a new PII column leaks on the day it ships.
    """
    if not requested:
        return known
    lookup = {c.lower(): c for c in known}
    chosen, unknown = [], []
    for name in requested:
        actual = lookup.get(str(name).strip().lower())
        (chosen.append(actual) if actual else unknown.append(name))
    if unknown:
        raise invalid_action(
            reason_code="CONSUMPTION_UNKNOWN_COLUMN",
            message=f"Unknown column(s): {', '.join(sorted(map(str, unknown)))}.",
            remediation="Use `get_concept` to see what this table exposes.",
            details={"available": known},
        )
    return chosen


def _execute(
    scoped: TenantSession,
    *,
    connection_id: uuid.UUID,
    statement: str,
    params: dict[str, Any],
    limit: int,
) -> list[dict[str, Any]]:
    """Run the built statement against the bound source, read-only and bounded."""
    from ..connect import get_connector, vault  # noqa: PLC0415

    conn = scoped.session.execute(
        sqltext(
            "SELECT connector_kind, config, credential_ref, auth_method "
            "FROM helix_connections "
            " WHERE org_id = helix_current_org() AND id = :c"
        ),
        {"c": connection_id},
    ).first()
    if conn is None:
        raise not_found(message="The source this concept came from is gone.")

    connector = get_connector(conn.connector_kind)
    if connector is None or not hasattr(connector, "fetch_rows"):
        raise invalid_action(
            reason_code="CONSUMPTION_NOT_QUERYABLE_SOURCE",
            message=f"A {conn.connector_kind!r} source does not support governed "
                    f"row queries.",
            remediation="Use `ask` or `search`, which work over every source "
                        "kind.",
        )

    config = dict(conn.config or {})
    if conn.auth_method:
        config.setdefault("auth_method", conn.auth_method)
    if conn.credential_ref:
        config |= vault.get(scoped, conn.credential_ref)

    # `fetch_rows` is the existing bounded reader: `SET TRANSACTION READ ONLY`,
    # a statement timeout, and a hard row cap. Reused rather than reimplemented
    # so a consumer query cannot be less constrained than an internal sweep.
    #
    # It RAISES on overflow rather than truncating. Here that is the wrong
    # contract — a consumer asking for 100 rows of a million-row table is
    # ordinary — so the ceiling is expressed in the statement and the reader's
    # own cap is left as the backstop.
    # Do not append a LIMIT token to the statement.  The hybrid path has
    # already attached one through the SQL AST, and ``... LIMIT 200 LIMIT 200``
    # is invalid SQL.  A derived table is valid for both the deterministic
    # single-table query and an already-bounded generated query, and preserves
    # the hard cap independently of either caller.
    bounded = (
        f"SELECT * FROM ({statement}) AS helix_consumer_rows "
        f"LIMIT {int(limit)}"
    )
    return connector.fetch_rows(
        config, bounded, limit=limit + 1, params=params,
    )
