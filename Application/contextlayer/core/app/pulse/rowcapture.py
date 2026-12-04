"""Row-level capture: propose a cursor, let a steward declare it, then poll.

`poll_watermark()` (T4) and `snapshot_diff()` (T5) have been complete since Pulse
was written and neither ever had a caller. The scheduler said why, correctly:
polling "needs a declared cursor column per entity, nothing models one, and
inferring it from a temporal column is a guess whose failure mode is silence."

This module is the missing middle. It does three things and keeps them apart,
because they carry different authority:

* **propose** — discovery ranks the columns that *could* serve as a cursor or a
  key. A guess, labelled as one, written to `cursor_candidates`.
* **declare** — a steward chooses. Nothing polls until they do. The failure mode
  of a wrong cursor is silence: rows change forever, the poll returns nothing,
  and the freshness tab reports the source as current. A guess that fails loudly
  could be automatic; this one cannot.
* **poll** — the scheduler runs the declared mode and nothing else.

**What each mode can and cannot see**, stated here because it is the property
people get wrong:

| mode | inserts | updates | deletes | cost |
|---|---|---|---|---|
| `watermark` | yes | yes, if the column moves | **no** | one indexed range read |
| `snapshot` | yes | only via the key set | **yes** | a full key enumeration |
| `log` | yes | yes | yes | reserved — no connector implements one |

A watermark poll structurally cannot see a deletion: the row is gone, so no
cursor value moves. An entity that must detect deletes needs `snapshot`, and
`snapshot` only suits entities small enough to enumerate. Neither is a default.
"""

from __future__ import annotations

import logging
import uuid
from typing import TYPE_CHECKING, Any

from sqlalchemy import text as sqltext

if TYPE_CHECKING:  # pragma: no cover
    from ..db.session import TenantSession

log = logging.getLogger("helix.pulse.rowcapture")

MODES = ("none", "watermark", "snapshot", "log")

#: Column-name fragments that suggest a monotonic update marker, best first.
#: Ranked rather than matched as a set, because `updated_at` and `created_at`
#: are both temporal and only one of them moves when a row is edited — polling
#: `created_at` would see inserts and silently miss every update.
_CURSOR_HINTS: tuple[tuple[str, str], ...] = (
    ("updated_at", "moves on every update"),
    ("modified_at", "moves on every update"),
    ("last_modified", "moves on every update"),
    ("changed_at", "moves on every update"),
    ("_version", "monotonic version counter"),
    ("row_version", "monotonic version counter"),
    ("xmin", "PostgreSQL system column"),
    ("created_at", "INSERTS ONLY — updates will be missed"),
    ("inserted_at", "INSERTS ONLY — updates will be missed"),
)

#: Types a cursor may have. A cursor is compared with `>`, so it must order.
_ORDERABLE = ("timestamp", "date", "bigint", "integer", "numeric", "serial",
              "int", "smallint", "xid")

#: How often each mode is polled, in seconds. Distinct from the STRUCTURAL
#: re-read interval in `schedule.py`: a shape changes when somebody deploys, and
#: rows change continuously, so the two cadences answer different questions.
MODE_INTERVAL_SECONDS = {"watermark": 900, "snapshot": 21600, "log": 60}


def infer_candidates(
    columns: list[dict[str, Any]], declared_keys: list[dict[str, Any]] | None = None
) -> dict[str, Any]:
    """Rank cursor and key candidates for one entity. **A proposal, not a choice.**

    Returns the shape stored in `cursor_candidates`, including a `caveat` on any
    candidate that would only see inserts — so the steward choosing it is told
    what it will miss rather than discovering it from a silent Pulse tab.
    """
    names = {str((c or {}).get("name") or "").lower(): (c or {}) for c in columns}

    cursors: list[dict[str, Any]] = []
    for hint, why in _CURSOR_HINTS:
        for name, col in names.items():
            if hint not in name:
                continue
            typ = str(col.get("type") or "").lower()
            if not any(t in typ for t in _ORDERABLE):
                continue
            if any(c["column"] == col.get("name") for c in cursors):
                continue
            cursors.append({
                "column": col.get("name"),
                "type": col.get("type"),
                "why": why,
                # The one thing a steward must not have to infer.
                "sees_updates": "INSERTS ONLY" not in why,
            })

    keys: list[dict[str, Any]] = []
    for fk in (declared_keys or []):
        for c in (fk.get("columns") or []):
            if c and not any(k["column"] == c for k in keys):
                keys.append({"column": c, "why": "part of a declared key"})
    for name, col in names.items():
        if name in ("id", "uuid", "pk") or name.endswith("_id"):
            if not any(k["column"] == col.get("name") for k in keys):
                keys.append({"column": col.get("name"),
                             "why": "name suggests an identifier"})

    return {
        "cursors": cursors[:5],
        "keys": keys[:5],
        "note": (
            "Candidates only. Nothing is polled until a steward declares a "
            "capture mode: a wrong cursor fails silently — rows change, the "
            "poll returns nothing, and freshness still reads as current."
        ),
    }


def declare(
    scoped: "TenantSession",
    *,
    object_id: uuid.UUID,
    mode: str,
    cursor_column: str | None = None,
    key_column: str | None = None,
    declared_by: uuid.UUID | None = None,
) -> dict[str, Any]:
    """Record a steward's capture decision for one entity.

    The database enforces that a mode needing a column has one, so a half-made
    declaration cannot be stored and then poll nothing.
    """
    from ..errors import invalid_action  # noqa: PLC0415

    if mode not in MODES:
        raise invalid_action(
            message=f"{mode!r} is not a capture mode.",
            remediation=f"Use one of: {', '.join(MODES)}.",
        )
    if mode == "log":
        raise invalid_action(
            message="No connector implements a change feed yet.",
            remediation=(
                "Use 'watermark' for inserts and updates, or 'snapshot' when "
                "deletions must be detected."
            ),
        )

    row = scoped.session.execute(
        sqltext(
            """
            UPDATE helix_discovered_objects
               SET capture_mode = :mode,
                   cursor_column = :cursor,
                   key_column = :key,
                   capture_declared_by = :by,
                   capture_declared_at = now(),
                   updated_at = now()
             WHERE org_id = helix_current_org() AND id = :id
         RETURNING object_name, capture_mode, cursor_column, key_column
            """
        ),
        {"mode": mode, "cursor": cursor_column, "key": key_column,
         "by": declared_by, "id": object_id},
    ).first()
    if row is None:
        from ..errors import not_found  # noqa: PLC0415

        raise not_found(message="No such discovered object.")

    return {
        "object": row.object_name,
        "capture_mode": row.capture_mode,
        "cursor_column": row.cursor_column,
        "key_column": row.key_column,
        # Said on every declaration, because it is the property people assume
        # rather than read.
        "detects_deletes": row.capture_mode == "snapshot",
        "note": (
            "A watermark poll cannot see a deleted row — the row is gone, so no "
            "cursor value moves. Use 'snapshot' where deletion matters."
            if row.capture_mode == "watermark" else
            "Snapshot enumerates the key set on every pass, so it detects "
            "deletions and costs a full read."
            if row.capture_mode == "snapshot" else
            "Rows are not captured for this entity."
        ),
    }


def declared(
    scoped: "TenantSession", *, connection_id: uuid.UUID
) -> list[dict[str, Any]]:
    """Entities on this connection whose rows are actually captured."""
    return [
        dict(r._mapping)
        for r in scoped.session.execute(
            sqltext(
                """
                SELECT id, object_name, schema_name, capture_mode,
                       cursor_column, key_column
                  FROM helix_discovered_objects
                 WHERE org_id = helix_current_org()
                   AND connection_id = :c
                   AND disappeared_at IS NULL
                   AND capture_mode <> 'none'
                 ORDER BY object_name
                """
            ),
            {"c": connection_id},
        ).all()
    ]


def poll(
    scoped: "TenantSession",
    *,
    connection_id: uuid.UUID,
    lake_id: uuid.UUID | None = None,
) -> dict[str, Any]:
    """Run every declared row capture on one connection.

    Per entity isolation: a table whose cursor column was dropped must not stop
    the others being polled, and the failure is counted with its reason rather
    than logged and forgotten.
    """
    from ..connect import get_connector, vault  # noqa: PLC0415
    from ..db.session import keep_going  # noqa: PLC0415
    from . import events as ev  # noqa: PLC0415

    out: dict[str, Any] = {"entities": 0, "events": 0, "failed": 0, "reasons": []}
    entities = declared(scoped, connection_id=connection_id)
    if not entities:
        return out

    conn = scoped.session.execute(
        sqltext("SELECT connector_kind, config, credential_ref, auth_method "
                "FROM helix_connections "
                " WHERE org_id = helix_current_org() AND id = :c"),
        {"c": connection_id},
    ).first()
    if conn is None:
        return out

    # Exactly the shape `build_routes` uses — the column is `credential_ref` and
    # the material lives in the vault, never on the row. A second spelling here
    # would be a poll that works in a test double and raises against the real
    # table, which is how a capture runtime comes to report zero events forever.
    connector = get_connector(conn.connector_kind)
    if connector is None:
        out["failed"] = len(entities)
        out["reasons"].append(f"no connector for kind {conn.connector_kind!r}")
        return out

    config = dict(conn.config or {})
    if conn.auth_method:
        config.setdefault("auth_method", conn.auth_method)
    if conn.credential_ref:
        config |= vault.get(scoped, conn.credential_ref)

    for e in entities:
        before = out["entities"]
        with keep_going(scoped, what=f"row capture for {e['object_name']}"):
            if e["capture_mode"] == "watermark":
                raised = ev.poll_watermark(
                    scoped, connection_id=connection_id, connector=connector,
                    config=config, entity=e["object_name"],
                    schema_name=e.get("schema_name"),
                    cursor_column=e["cursor_column"], lake_id=lake_id,
                    # The steward declared this alongside the cursor. It is what
                    # makes a poll a delta rather than a count.
                    key_column=e.get("key_column"),
                )
            elif e["capture_mode"] == "snapshot":
                raised = ev.snapshot_diff(
                    scoped, connection_id=connection_id, connector=connector,
                    config=config, entity=e["object_name"],
                    schema_name=e.get("schema_name"),
                    key_column=e["key_column"], lake_id=lake_id,
                )
            else:
                continue

            written = ev.emit(scoped, raised) if raised else 0
            out["events"] += written
            out["entities"] += 1
        if out["entities"] == before:
            out["failed"] += 1
            out["reasons"].append(e["object_name"])

    if out["entities"] or out["failed"]:
        log.info("row capture on %s: %s", connection_id, out)
    return out
