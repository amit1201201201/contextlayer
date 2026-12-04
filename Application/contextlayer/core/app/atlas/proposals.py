"""Change proposals — **the axis is dependency, not environment**.

A Context Lake has no environments and there is no "Dev Atlas". Direct edit is
the norm; a proposal is required only where the concept is **load-bearing for a
live Prod version**, which the platform resolves from that version's pinned
tree.

This is counterintuitive enough to say on the screen itself:

> *The edit does not change what Prod serves — the next promotion does.*

A frozen version keeps reading its pinned tree no matter what happens in the
Lake. So the gate is **anticipatory**, and that is exactly the point: reviewing
a load-bearing change now, while the diff is one concept, beats discovering it
at release inside a diff of three hundred.
"""
from __future__ import annotations

import json
import uuid
from dataclasses import dataclass
from typing import Any, Sequence

from sqlalchemy import text as sqltext

from .. import ledger
from ..db.session import TenantSession
from ..errors import (
    four_eyes_immutable,
    not_found,
    requires_proposal,
    self_approval_refused,
)


def is_load_bearing(
    scoped: TenantSession, *, lake_id: uuid.UUID, concept_path: str
) -> list[dict[str, Any]]:
    """Which live Prod versions depend on this concept.

    Resolved from each version's **pinned record-time coordinate**: a concept is
    load-bearing if it was visible in the graph as the version froze it. A cache
    here would be tempting and is dangerous — a stale answer means an ungoverned
    edit, so it is recomputed and invalidated on promotion instead.
    """
    rows = scoped.session.execute(
        sqltext(
            """
            SELECT pv.id, pv.version, pv.pinned_recorded_at, p.name AS product_name
            FROM helix_product_versions pv
            JOIN helix_context_products p
              ON p.org_id = pv.org_id AND p.id = pv.product_id
            WHERE pv.lake_id = :lake
              AND pv.stage = 'prod'
              AND pv.promoted_at IS NOT NULL
              AND p.current_prod_version_id = pv.id
            """
        ),
        {"lake": lake_id},
    ).all()

    depending: list[dict[str, Any]] = []
    for pv in rows:
        visible = scoped.session.execute(
            sqltext(
                """
                SELECT 1 FROM helix_concepts
                WHERE lake_id = :lake AND path = :path
                  AND recorded_from <= :pin
                  AND (recorded_to IS NULL OR recorded_to > :pin)
                  AND lifecycle = 'active'
                LIMIT 1
                """
            ),
            {"lake": lake_id, "path": concept_path, "pin": pv.pinned_recorded_at},
        ).first()
        if visible:
            depending.append(
                {"product_version_id": str(pv.id), "version": pv.version,
                 "product": pv.product_name}
            )
    return depending


def guard_direct_edit(
    scoped: TenantSession, *, lake_id: uuid.UUID, concept_path: str
) -> None:
    """Refuse a direct edit to a load-bearing concept. ``409``, with the reason.

    The message explains the anticipatory gate rather than just refusing —
    otherwise it reads as bureaucracy and people look for a way around it.
    """
    depending = is_load_bearing(scoped, lake_id=lake_id, concept_path=concept_path)
    if depending:
        raise requires_proposal(
            details={"concept": concept_path, "depended_on_by": depending},
            message=(
                f"'{concept_path}' is load-bearing for "
                f"{len(depending)} live Prod version(s), so this edit rides a "
                "proposal."
            ),
        )


def open_proposal(
    scoped: TenantSession,
    *,
    lake_id: uuid.UUID,
    title: str,
    author_id: uuid.UUID,
    changes: Sequence[dict[str, Any]],
    actor: ledger.Actor,
    description: str | None = None,
    authored_via_autopilot: bool = False,
    is_sensitivity_downgrade: bool = False,
    bulk_operation_id: uuid.UUID | None = None,
    product_id: uuid.UUID | None = None,
) -> dict[str, Any]:
    """One reviewable change-set.

    A bulk operation touching a Prod tree produces **one** proposal containing N
    changes — never N proposals, which is the difference between one review and
    an inbox nobody opens.
    """
    load_bearing: list[dict[str, Any]] = []
    for c in changes:
        load_bearing.extend(
            is_load_bearing(scoped, lake_id=lake_id, concept_path=c["concept_path"])
        )

    # Set at CREATION and immutable afterwards. A four-eyes flag an author can
    # clear is not four eyes.
    requires_four_eyes = bool(load_bearing) or is_sensitivity_downgrade

    proposal_id = uuid.uuid4()
    scoped.session.execute(
        sqltext(
            """
            INSERT INTO helix_proposals
              (id, org_id, lake_id, product_id, title, description, state,
               author_id, authored_via_autopilot, requires_four_eyes,
               load_bearing_versions, is_sensitivity_downgrade,
               bulk_operation_id, data_class)
            VALUES (:id, :org, :lake, :pid, :title, :descr, 'open', :author,
                    :via, :four, CAST(:lb AS jsonb), :down, :bulk, 'content')
            """
        ),
        {
            "id": proposal_id, "org": scoped.org_id, "lake": lake_id, "pid": product_id,
            "title": title, "descr": description, "author": author_id,
            "via": authored_via_autopilot, "four": requires_four_eyes,
            "lb": json.dumps(load_bearing), "down": is_sensitivity_downgrade,
            "bulk": bulk_operation_id,
        },
    )

    for c in changes:
        scoped.session.execute(
            sqltext(
                """
                INSERT INTO helix_proposal_changes
                  (id, org_id, proposal_id, concept_id, concept_path, change_kind,
                   before, after, data_class)
                VALUES (:id, :org, :p, :cid, :path, :kind, CAST(:before AS jsonb),
                        CAST(:after AS jsonb), 'content')
                """
            ),
            {
                "id": uuid.uuid4(), "org": scoped.org_id, "p": proposal_id,
                "cid": c.get("concept_id"), "path": c["concept_path"],
                "kind": c.get("change_kind", "edit"),
                "before": json.dumps(c.get("before") or {}, default=str),
                "after": json.dumps(c.get("after") or {}, default=str),
            },
        )

    ledger.write(
        scoped, event_type="proposal.opened", actor=actor,
        subject_kind="proposal", subject_id=proposal_id, lake_id=lake_id,
        payload={"title": title, "changes": len(changes),
                 "requires_four_eyes": requires_four_eyes,
                 "load_bearing": load_bearing},
    )

    return {
        "id": str(proposal_id),
        "requires_four_eyes": requires_four_eyes,
        "load_bearing_versions": load_bearing,
        "banner": (
            f"This change touches {len(load_bearing)} live Prod version(s). "
            "The edit does not change what Prod serves — the next promotion "
            "does. Reviewing it now, while the diff is one concept, beats "
            "discovering it at release."
        ) if load_bearing else None,
    }


def approve(
    scoped: TenantSession,
    *,
    proposal_id: uuid.UUID,
    approver_id: uuid.UUID,
    actor: ledger.Actor,
) -> dict[str, Any]:
    """Approve — **and refuse the author, in the database as well as here**.

    The CHECK on the table would refuse it anyway; raising here produces a
    message a person can act on rather than a constraint-violation stack trace.
    """
    from ..autopilot.governance import refuse_approval_from_autopilot

    # The Autopilot may author and populate a proposal and may never approve
    # one. Checked before the body is read.
    refuse_approval_from_autopilot(actor.actor_type)

    row = scoped.session.execute(
        sqltext(
            "SELECT id, lake_id, author_id, state, requires_four_eyes "
            "FROM helix_proposals WHERE id = :id"
        ),
        {"id": proposal_id},
    ).first()
    if row is None:
        raise not_found(message="No such proposal.")

    if row.author_id == approver_id:
        raise self_approval_refused(
            details={"proposal_id": str(proposal_id)},
            message=(
                "You cannot approve your own proposal. A second reviewer must "
                "agree — maker is never checker."
            ),
        )

    scoped.session.execute(
        sqltext(
            """
            UPDATE helix_proposals
            SET state = 'approved', approver_id = :by, approved_at = now()
            WHERE id = :id AND state IN ('open','changes_requested')
            """
        ),
        {"by": approver_id, "id": proposal_id},
    )

    ledger.write(
        scoped, event_type="proposal.approved", actor=actor,
        subject_kind="proposal", subject_id=proposal_id, lake_id=row.lake_id,
        payload={"approver": str(approver_id), "author": str(row.author_id)},
    )
    return {"id": str(proposal_id), "state": "approved"}


def guard_four_eyes_immutable(
    scoped: TenantSession, *, proposal_id: uuid.UUID, requested: bool
) -> None:
    """``requires_four_eyes`` cannot be changed after creation, by anyone."""
    current = scoped.session.execute(
        sqltext("SELECT requires_four_eyes FROM helix_proposals WHERE id = :id"),
        {"id": proposal_id},
    ).scalar_one_or_none()
    if current is None:
        raise not_found(message="No such proposal.")
    if bool(current) != bool(requested):
        raise four_eyes_immutable(
            details={"proposal_id": str(proposal_id), "current": bool(current)}
        )


def approval_bar(proposal: dict[str, Any], viewer_id: uuid.UUID) -> dict[str, Any]:
    """What the approval bar renders for this viewer.

    For the author it is **static text explaining why**, not a disabled button
    with no explanation. A disabled control with no reason reads as a bug.
    """
    if str(proposal.get("author_id")) == str(viewer_id):
        return {
            "can_approve": False,
            "as_text": "You cannot approve your own proposal.",
            "explain": (
                "A second reviewer must agree. This is enforced in the database, "
                "not only in this screen."
            ),
        }
    if proposal.get("state") not in ("open", "changes_requested"):
        return {
            "can_approve": False,
            "as_text": f"This proposal is {proposal.get('state')}.",
        }
    return {"can_approve": True, "as_text": None}
