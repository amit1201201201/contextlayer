"""The approvals inbox. What awaits my decision, and what I asked for.

HELIX-RBAC-PLAN.md PART 6.7, PHASE E. Phases A-D built the record and routed
every live surface onto it; this is the question the record was created to be
able to answer.

BEFORE THIS, HELIX COULD ONLY ASK "WHAT DID I APPROVE?" Approval state lived on
nine different tables, each recording `approved_by` after the event, so the
question a person actually has -- *is anything waiting for me?* -- had no
query. `helix_approval_request.request_to` is the column that changes that, and
this is the route that reads it.

TWO LISTS, NOT ONE, and the distinction is the point. `inbox` is what this
person must decide; `raised` is what they asked somebody else to. A single
"approvals" list mixes the two and buries the actionable half -- which is what
AgentCore's Approvals screen learned to separate.

SCOPE IS THE TENANT'S, NOT THE CALLER'S. `helix_approval_request` carries FORCE
row-level security keyed on `helix_current_org()`, so every query here is
already confined to one organisation by the database. The filtering below is
about WHOSE desk, not which tenant; getting that wrong shows somebody else's
queue, not another customer's.
"""

from __future__ import annotations

import logging
from typing import Any

from fastapi import APIRouter, Depends, Query
from sqlalchemy import text as sqltext

from ..db.session import Principal, TenantSession
from .deps import get_principal, get_scoped, requires

log = logging.getLogger("helix.api.approvals")

router = APIRouter(prefix="/helix/api/v1", tags=["approvals"])

#: The shape every row is returned in, whichever list it came from.
_SELECT = """
    SELECT r.id,
           r.subject_type,
           r.subject_id,
           r.scope_path,
           r.requested_by,
           r.request_to,
           r.reviewed_by,
           r.requested_at,
           r.reviewed_at,
           r.decision,
           r.self_approved,
           r.justification
      FROM helix_approval_request r
"""


def _rows(scoped: TenantSession, where: str, **params: Any) -> list[dict[str, Any]]:
    rows = scoped.session.execute(sqltext(_SELECT + where), params).mappings().all()
    return [
        {
            "id": str(r["id"]),
            "subject_type": r["subject_type"],
            "subject_id": str(r["subject_id"]),
            "scope_path": r["scope_path"],
            "requested_by": str(r["requested_by"]) if r["requested_by"] else None,
            "request_to": str(r["request_to"]) if r["request_to"] else None,
            "reviewed_by": str(r["reviewed_by"]) if r["reviewed_by"] else None,
            "requested_at": r["requested_at"].isoformat() if r["requested_at"] else None,
            "reviewed_at": r["reviewed_at"].isoformat() if r["reviewed_at"] else None,
            "decision": r["decision"],
            "self_approved": bool(r["self_approved"]),
            "justification": r["justification"],
        }
        for r in rows
    ]


@router.get("/approvals/inbox", dependencies=[Depends(requires("lake.read"))])
def approvals_inbox(
    scoped: TenantSession = Depends(get_scoped),
    principal: Principal = Depends(get_principal),
    limit: int = Query(default=50, ge=1, le=200),
) -> dict[str, Any]:
    """What awaits THIS caller's decision, oldest first.

    `lake.read` rather than an approver capability, deliberately. Every role
    that can reach Helix can have raised something, and `raised` is served from
    the same call; gating the pair on an approver action would hide a person's
    own requests from them. WHOSE desk is decided by `request_to = :me` below,
    which is an identity comparison and not a capability question at all.

    OLDEST FIRST. A queue sorted newest-first hides the thing that has been
    waiting longest behind everything raised since, which is the opposite of
    what a queue is for.

    UNASSIGNED REQUESTS ARE SHOWN TO EVERY APPROVER-TIER CALLER. A workspace
    mid-handover has no admin, so `resolve_approver` returns None and the row
    is recorded with `request_to` NULL. Hiding those makes the work invisible
    exactly when nobody owns it; the alternative -- refusing to record the
    request at all -- loses it.
    """
    mine = _rows(
        scoped,
        " WHERE r.decision = 'pending' AND r.request_to = :me"
        " ORDER BY r.requested_at ASC LIMIT :n",
        me=principal.user_id, n=limit,
    )
    unassigned = _rows(
        scoped,
        " WHERE r.decision = 'pending' AND r.request_to IS NULL"
        " ORDER BY r.requested_at ASC LIMIT :n",
        n=limit,
    )
    raised = _rows(
        scoped,
        " WHERE r.requested_by = :me"
        " ORDER BY r.requested_at DESC LIMIT :n",
        me=principal.user_id, n=limit,
    )
    return {
        "inbox": mine,
        "unassigned": unassigned,
        "raised": raised,
        "counts": {
            "inbox": len(mine),
            "unassigned": len(unassigned),
            "raised": len(raised),
        },
    }


@router.get("/approvals/self-approved",
            dependencies=[Depends(requires("grant.manage"))])
def self_approved_review(
    scoped: TenantSession = Depends(get_scoped),
    limit: int = Query(default=100, ge=1, le=500),
) -> dict[str, Any]:
    """Everything that skipped review. The access-review query.

    THE WHOLE REASON `self_approved` IS A COLUMN rather than an inference.
    Migration 0043's own note says it: the fact lives on the row so
    `WHERE self_approved` answers "which decisions skipped review" without
    replaying an event log. Before the one record, that answer needed a query
    per surface and only two surfaces could answer it at all.

    Guarded on `grant.manage` -- reviewer, workspace_admin, super_admin. This
    is a review surface: it lists, by name, every time somebody blessed their
    own work. That is the approver tier's business and nobody else's.
    """
    rows = _rows(
        scoped,
        " WHERE r.self_approved ORDER BY r.requested_at DESC LIMIT :n",
        n=limit,
    )
    by_surface: dict[str, int] = {}
    for row in rows:
        by_surface[row["subject_type"]] = by_surface.get(row["subject_type"], 0) + 1
    return {"items": rows, "total": len(rows), "by_surface": by_surface}
