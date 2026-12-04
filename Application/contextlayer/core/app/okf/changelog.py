"""The ledger, read as OKF §9 ``log.md`` events.

``writer.generate_log`` has existed since the OKF writer was written and has
been called by exactly one function, which itself has no callers — so every
Helix bundle ever produced has shipped without a history. This module is the
missing half: it turns `helix_ledger_entries` into the event shape
`generate_log` already expects.

**Why the ledger and not `helix_concept_revisions`.** Revisions record what a
concept looked like; the ledger records *who did what and why*, hash-chained
(`ledger.py:185` computes `entry_hash` over `prev_hash`), which is the property
that makes a history worth publishing rather than merely available. `reason` —
the one field a reader actually wants — lives in the ledger payload and nowhere
else.

**Attribution is dual, because an Autopilot act carries a human.** `Actor` is a
type rather than two strings for exactly that reason (`ledger.py:100-105`), and
flattening `autopilot` to a model name in the published log would drop the
person accountable for it. `trust.human_actor` / `process_actor` build the
strings; they had zero callers before this.
"""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING, Any

from sqlalchemy import text as sqltext

from . import trust

if TYPE_CHECKING:  # pragma: no cover
    from ..db.session import TenantSession

#: Ledger event type → the verb §9 uses. Anything not named here is not history
#: a bundle reader needs: `model.slot_bound` and `lake.plan.drafted` are how the
#: platform ran, not how the meaning changed.
_KINDS: dict[str, str] = {
    "concept.created": "created",
    "concept.updated": "updated",
    "concept.deprecated": "deprecated",
    "concept.retired": "deprecated",
    "concept.verified": "verified",
    "concept.certified": "verified",
}

#: A bundle history is a summary, not an audit trail — the ledger is the audit
#: trail and stays queryable. Bounded so one bulk EXTRACT cannot produce a
#: log.md larger than the concepts it describes.
DEFAULT_LIMIT = 400


def _actor(row) -> str:
    """Who acted, in OKF's actor vocabulary.

    An `autopilot` row renders as *the human, via Autopilot* rather than as the
    model: the human is who a reader of the published history needs, and the
    model snapshot is already on the concept's own `generated` entry.
    """
    kind = str(row.actor_type or "")
    if kind == "user":
        return trust.human_actor(str(row.actor_id))
    if kind == "autopilot":
        behalf = row.on_behalf_of_user_id
        return (
            f"{trust.human_actor(str(behalf))} (via Autopilot)"
            if behalf else "helix_autopilot"
        )
    if kind == "service_account":
        behalf = row.on_behalf_of_user_id
        return (
            f"{trust.human_actor(str(behalf))} (via service account)"
            if behalf else trust.process_actor("service_account")
        )
    # `Actor.process` already stores the `process:` prefix (`ledger.py:134`), so
    # re-prefixing here would produce `process:process:compile`.
    raw = str(row.actor_id or "")
    return raw if raw.startswith("process:") else trust.process_actor(raw or "system")


def log_events(
    scoped: "TenantSession",
    *,
    lake_id: uuid.UUID,
    product_id: uuid.UUID | None = None,
    limit: int = DEFAULT_LIMIT,
) -> list[dict[str, Any]]:
    """The bundle's history, newest first, in `generate_log`'s event shape.

    Scoped through the ledger PAYLOAD rather than a column, because
    `helix_ledger_entries` has no `product_id` — deliberately: one ledger per
    lake is what makes the hash chain a single chain. The writers put
    `product_id` in the payload (verified on the reference lake), so the overlay
    is expressed there: this product's entries plus the lake-shared ones, which
    is the same two-layer rule the concepts themselves resolve by.
    """
    layer = (
        "AND (payload->>'product_id' IS NULL OR payload->>'product_id' = :pid)"
        if product_id is not None
        # No product means the shared layer, matching `_layer_predicate(None)`
        # and the bundle it is describing. A lake-scope log listing every
        # product's private edits would leak exactly what the bundle does not
        # contain.
        else "AND payload->>'product_id' IS NULL"
    )

    rows = scoped.session.execute(
        sqltext(
            f"""
            SELECT event_type, subject_id, actor_type, actor_id,
                   on_behalf_of_user_id, payload, created_at
              FROM helix_ledger_entries
             WHERE org_id = :org AND lake_id = :lake
               AND event_type = ANY(:kinds)
               {layer}
             -- `seq` and not `created_at`: seq is the chain order, and a bulk
             -- compile writes many entries inside one transaction timestamp.
             ORDER BY seq DESC
             LIMIT :lim
            """
        ),
        {
            "org": scoped.org_id, "lake": lake_id, "kinds": list(_KINDS),
            "lim": limit, **({"pid": str(product_id)} if product_id is not None else {}),
        },
    ).all()

    events: list[dict[str, Any]] = []
    for r in rows:
        payload = r.payload or {}
        events.append({
            "kind": _KINDS.get(str(r.event_type), "updated"),
            # A bundle-level event (`concept.verified` is written once per
            # certification batch, `steward_routes.py:171-179`) carries no path,
            # and that is correct — the reference log's own "Verified the full
            # bundle" entry is bundle-level too. `generate_log` renders it
            # without a link.
            "subject": payload.get("path") or "",
            "actor": _actor(r),
            # A raw datetime: `writer.py:158` has an `isinstance(at, datetime)`
            # branch precisely so a DB row can be passed through unformatted.
            "at": r.created_at,
            "note": payload.get("reason") or payload.get("note") or "",
        })
    return events
