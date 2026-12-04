"""What a person is told, written in one place.

The bell in the top bar had a hardcoded dot and no handler, because Helix had
nowhere to record that something happened. AgentCore has had
`agentcore_approval_notification` since its approval flow shipped and reads it
from a dropdown; this is the same idea in Helix's vocabulary, against
`helix_notifications` (migration 0071).

ONE WRITER, AND THAT IS THE POINT. Seven surfaces raise notifications — a lake
is created, a product is created, a candidate is submitted, approved,
rejected, promoted, a model is requested or decided. Seven near-identical
INSERTs is seven places to forget the org, the upsert, or the best-effort
wrapper, and this repository has paid for that shape twice already: seven
copies of `_resolve_super_admin_user_id` and ten of `_get_scope_memberships`.

BEST EFFORT, ALWAYS, and the asymmetry matters. The thing being announced has
already happened by the time this is called — the lake exists, the version is
in Prod. Failing the caller because a notification could not be written would
lose the act to protect the announcement of it. Same judgement as
`record_decision`, for the same reason.

NOT A SECOND LEDGER. The ledger records what the SYSTEM did, permanently, in
the system's words. This records what a PERSON was told, in theirs, and they
can put it away. The two answer different questions and nothing here is the
audit trail.
"""

from __future__ import annotations

import json
import logging
import uuid
from typing import Any

from sqlalchemy import text as sqltext

log = logging.getLogger("helix.api.notify")

#: Every event that reaches the bell. Listed so a typo fails here, by name,
#: rather than becoming a `kind` nobody can filter on later — the same bargain
#: `SUBJECT_TYPES` makes in `approval_record`.
KINDS = frozenset({
    "lake.created",
    "product.created",
    "product.submitted",       # sent for approval into UAT
    "product.approved",        # a release decision went your way
    "product.rejected",
    "product.promoted",        # it is in Prod
    "product.stopped",
    "product.started",
    "product.deletion_requested",   # an owner asked to delete what is in Prod
    "product.deletion_decided",
    "lake.deletion_requested",      # an owner asked to delete a lake with products in Prod
    "lake.deletion_decided",
    "ownership.received",           # somebody was deleted and their work is yours now (plan U1)
    "model.requested",
    "model.approved",
    "model.rejected",
    # NO `share.*` KINDS. Sharing is decided by the person doing it —
    # `grant.manage` is the whole gate — so there is nobody waiting to be
    # told and nobody to tell afterwards. A kind nothing writes is a
    # promise the bell cannot keep. The ledger records every issue and
    # revoke; see `share_routes`.
})


def notify(
    scoped: Any,
    *,
    recipient: uuid.UUID | str | None,
    kind: str,
    subject_type: str,
    subject_id: uuid.UUID | str,
    title: str,
    link: str | None = None,
) -> None:
    """Tell one person one thing. Never raises.

    `recipient` may be None — a workspace mid-handover has no admin, and
    `resolve_approver` says so by returning None. There is then nobody to tell,
    which is a fact rather than an error: the request is still recorded and
    still appears in the approvals queue for whoever can see it.
    """
    if recipient is None:
        return
    if kind not in KINDS:
        # Raised, not logged. A caller passing an unknown kind is a bug in this
        # repository, not a runtime condition, and it is cheap to catch here
        # while it is expensive to notice as a row nothing matches.
        raise ValueError(f"{kind!r} is not a known notification kind; add it to KINDS")

    try:
        scoped.session.execute(
            sqltext(
                "INSERT INTO helix_notifications "
                "       (org_id, recipient_user_id, kind, subject_type, "
                "        subject_id, title, link) "
                "VALUES (:org, :who, :kind, :stype, :sid, :title, :link) "
                # THE SAME THING TWICE IS ONE LINE. A candidate submitted,
                # withdrawn and submitted again is one entry in the bell, moved
                # back to the top and marked unread — not three identical
                # sentences, which is how a panel becomes something people stop
                # reading.
                "ON CONFLICT (org_id, recipient_user_id, kind, subject_type, subject_id) "
                "DO UPDATE SET title = EXCLUDED.title, "
                "              link = EXCLUDED.link, "
                "              created_at = now(), "
                "              read_at = NULL"
            ),
            {
                "org": scoped.principal.org_id,
                "who": str(recipient),
                "kind": kind,
                "stype": subject_type,
                "sid": str(subject_id),
                "title": title,
                "link": link,
            },
        )
    except Exception as exc:  # noqa: BLE001 — see the module docstring
        log.warning(
            "notification %s for %s was not written: %s: %s. The act it "
            "describes has already happened.",
            kind, recipient, type(exc).__name__, str(exc)[:160])


def notify_many(scoped: Any, recipients, **kw: Any) -> None:
    """The same thing to several people — a submission reaching two admins."""
    seen: set[str] = set()
    for r in recipients or ():
        if r is None or str(r) in seen:
            continue
        seen.add(str(r))
        notify(scoped, recipient=r, **kw)


__all__ = ["KINDS", "notify", "notify_many"]
