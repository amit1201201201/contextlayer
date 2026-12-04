"""The bell: what I have been told, and putting it away.

Four endpoints, matching what AgentCore's dropdown needs and no more — list,
dismiss one, dismiss all, and a count for the dot. The write side is
`notify.py`; nothing here creates a notification, because a notification is a
consequence of an act and never an act of its own.

NO CAPABILITY GUARD, DELIBERATELY. Every route here is scoped to
`recipient_user_id = the caller`, so the authorisation IS the filter: there is
no argument by which one person reaches another's. Adding `requires(...)` would
gate a personal inbox behind a role and answer 403 to somebody reading their
own bell.

DISMISS MEANS READ, NOT DELETED. `read_at` is set and the row stays. "What was
this person told, and when did they see it" is a question an access review
asks, and a DELETE answers it with silence. The trash icon clears the panel by
marking everything read.
"""

from __future__ import annotations

import logging
import uuid
from typing import Any

from fastapi import APIRouter, Depends, Query
from sqlalchemy import text as sqltext

from ..db.session import TenantSession
from .deps import get_scoped

log = logging.getLogger("helix.api.notifications")

router = APIRouter(prefix="/helix/api/v1", tags=["notifications"])

#: How many the panel holds before it stops. AgentCore shows six and offers
#: "N more"; the extra are fetched in the same response rather than by a second
#: request, because the count is small and a second round trip to expand a
#: dropdown is felt.
_CAP = 50


@router.get("/notifications")
def list_notifications(
    unread_only: bool = Query(default=True),
    scoped: TenantSession = Depends(get_scoped),
) -> dict[str, Any]:
    """Mine, newest first."""
    rows = scoped.session.execute(
        sqltext(
            "SELECT id, kind, subject_type, subject_id, title, link, "
            "       created_at, read_at "
            "  FROM helix_notifications "
            " WHERE recipient_user_id = :me "
            + ("   AND read_at IS NULL " if unread_only else "")
            + " ORDER BY created_at DESC "
            " LIMIT :cap"
        ),
        {"me": str(scoped.principal.user_id), "cap": _CAP},
    ).all()

    unread = scoped.session.execute(
        sqltext(
            "SELECT count(*) FROM helix_notifications "
            " WHERE recipient_user_id = :me AND read_at IS NULL"
        ),
        {"me": str(scoped.principal.user_id)},
    ).scalar() or 0

    return {
        "notifications": [
            {
                "id": str(r.id),
                "kind": r.kind,
                "subject_type": r.subject_type,
                "subject_id": r.subject_id,
                "title": r.title,
                "link": r.link,
                "created_at": r.created_at.isoformat() if r.created_at else None,
                "read_at": r.read_at.isoformat() if r.read_at else None,
            }
            for r in rows
        ],
        # THE DOT READS THIS, not the length of the list above. The list is
        # capped; the count is not, so "50" in the panel and 50 on the badge
        # would be a coincidence rather than agreement.
        "unread": unread,
    }


@router.post("/notifications/{notification_id}:dismiss", status_code=204)
def dismiss(
    notification_id: uuid.UUID,
    scoped: TenantSession = Depends(get_scoped),
) -> None:
    """Put one away.

    The `recipient_user_id` predicate is the authorisation. It is in the WHERE
    rather than in a check above it on purpose: a guard that reads the row,
    compares, then updates is three statements where one will do, and the gap
    between the read and the write is a gap.

    Silent on a row that is not yours or does not exist — 404 would confirm
    that somebody else's notification is real.
    """
    scoped.session.execute(
        sqltext(
            "UPDATE helix_notifications SET read_at = now() "
            " WHERE id = :id AND recipient_user_id = :me AND read_at IS NULL"
        ),
        {"id": str(notification_id), "me": str(scoped.principal.user_id)},
    )
    scoped.session.commit()


@router.post("/notifications:dismiss-all", status_code=204)
def dismiss_all(scoped: TenantSession = Depends(get_scoped)) -> None:
    """Clear the panel. The rows stay; only `read_at` moves."""
    scoped.session.execute(
        sqltext(
            "UPDATE helix_notifications SET read_at = now() "
            " WHERE recipient_user_id = :me AND read_at IS NULL"
        ),
        {"me": str(scoped.principal.user_id)},
    )
    scoped.session.commit()
