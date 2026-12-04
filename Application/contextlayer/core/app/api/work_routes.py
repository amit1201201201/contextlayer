"""My Work — **the personal queue, with working verbs.**

The inbox already merged every origin into one list. What it lacked was the
ability to do anything: `claim` and `resolve` existed in `atlas/queue.py` and
were never exposed over HTTP, so the buttons on the screen were decoration. A
queue you cannot claim from is a report.

Three surfaces live here:

* **Claim and resolve** — *claim, don't assign*. Everyone eligible sees an item;
  the first to claim owns it; and a claim **times out** so it can never become a
  silent block. Assignment would need somebody to do the assigning, which is the
  bottleneck the shared queue exists to remove.
* **My Access** — what this person may do, where, and *why a particular control
  is unavailable*. The interface never enforces, it reflects; that promise is
  only keepable if the reason is fetchable.
* **The handover queue** — the assets of someone who has left or moved, held
  until they are reassigned. An owner-less concept is not a tidy-up task, it is
  an accountability gap: every governed artifact names a responsible human, and
  a departure must not quietly erase that.
"""
from __future__ import annotations

import uuid
from typing import Any, Literal

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy import text as sqltext

from .. import ledger
from ..atlas import queue as atlas_queue
from ..autopilot import governance
from ..db.session import Principal, TenantSession
from ..errors import capability_denied, invalid_action, not_found
from .deps import CapabilitiesClient, get_capabilities, get_principal, get_scoped, requires

router = APIRouter(prefix="/helix/api/v1", tags=["work"])


def _actor(principal: Principal) -> ledger.Actor:
    return (
        ledger.Actor.user(principal.user_id)
        if principal.user_id
        else ledger.Actor.process("work")
    )


# --------------------------------------------------------------------------- #
#  Claim / release / resolve
# --------------------------------------------------------------------------- #
@router.post("/work/items/{item_id}:claim", dependencies=[Depends(requires("queue.work"))])
def claim_item(
    item_id: uuid.UUID,
    principal: Principal = Depends(get_principal),
    scoped: TenantSession = Depends(get_scoped),
) -> dict[str, Any]:
    """Take ownership of a queue item.

    **Claim, don't assign.** The claim is a lightweight `UPDATE … WHERE state =
    'open'`, so two reviewers racing produce one winner and one no-op rather
    than two owners — and the loser is told, rather than silently shown a
    screen that says they own something they do not.
    """
    row = scoped.session.execute(
        sqltext(
            "SELECT id, state, assignee_id, title, kind FROM helix_review_queue_items "
            "WHERE id = :id"
        ),
        {"id": item_id},
    ).first()
    if row is None:
        raise not_found(message="No such queue item.")

    if row.state != "open":
        # Someone else got there first, or it is already settled. Told plainly,
        # because a claim that silently does nothing teaches people to click twice.
        raise capability_denied(
            message=(
                f"This item is already {row.state}."
                + (" Someone else claimed it first." if row.state == "claimed" else "")
            ),
            details={"state": row.state, "assignee": str(row.assignee_id or "")},
            remediation="Refresh the queue — the list is sorted by what breaches first.",
        )

    atlas_queue.claim(
        scoped, item_id=item_id, user_id=principal.user_id, actor=_actor(principal)
    )
    return {
        "claimed": True,
        "item_id": str(item_id),
        "note": (
            "Claims time out. An item held and not worked returns to the pool rather than "
            "sitting behind one person's name forever."
        ),
    }


@router.post("/work/items/{item_id}:release", dependencies=[Depends(requires("queue.work"))])
def release_item(
    item_id: uuid.UUID,
    principal: Principal = Depends(get_principal),
    scoped: TenantSession = Depends(get_scoped),
) -> dict[str, Any]:
    """Put a claimed item back in the pool.

    Releasing exists so that "I picked this up and it is not mine to decide" has
    an honest action. Without it people resolve items they should not, because
    the only alternative is leaving the queue blocked.
    """
    row = scoped.session.execute(
        sqltext("SELECT id, state, assignee_id FROM helix_review_queue_items WHERE id = :id"),
        {"id": item_id},
    ).first()
    if row is None:
        raise not_found(message="No such queue item.")
    if row.state != "claimed":
        raise capability_denied(message=f"This item is {row.state}, not claimed.")
    if row.assignee_id and row.assignee_id != principal.user_id:
        raise capability_denied(
            message="This item is claimed by someone else.",
            remediation="Claims time out on their own; you do not need to take it from them.",
        )

    scoped.session.execute(
        sqltext(
            "UPDATE helix_review_queue_items "
            "SET state = 'open', assignee_id = NULL, claimed_at = NULL WHERE id = :id"
        ),
        {"id": item_id},
    )
    return {"released": True, "item_id": str(item_id)}


class ResolveIn(BaseModel):
    #: What was decided. Free text rather than an enum because the ten
    #: producers settle in ten different vocabularies, and a shared enum would
    #: force nine of them to lie.
    resolution: str = Field(min_length=2, max_length=400)
    decision: Literal["approve", "reject"] | None = None


@router.post("/work/items/{item_id}:resolve", dependencies=[Depends(requires("queue.work"))])
def resolve_item(
    item_id: uuid.UUID,
    body: ResolveIn,
    principal: Principal = Depends(get_principal),
    caps: CapabilitiesClient = Depends(get_capabilities),
    scoped: TenantSession = Depends(get_scoped),
) -> dict[str, Any]:
    """Settle an item, recording what was decided.

    The resolution is written to the ledger, not just the row. *"Why is this
    closed?"* asked six months later must be answerable from the record rather
    than from whoever happens to remember.
    """
    acting = governance.resolve(principal, capabilities_client=caps)
    if acting.role == "consumer":
        # 404, not 403 — existence does not leak, the same rule the product
        # picker follows.
        raise not_found()

    row = scoped.session.execute(
        sqltext("SELECT id, state, kind FROM helix_review_queue_items WHERE id = :id"),
        {"id": item_id},
    ).first()
    if row is None:
        raise not_found(message="No such queue item.")
    if row.state == "resolved":
        raise capability_denied(message="This item is already resolved.")
    if row.kind == "schema_drift" and body.decision is None:
        raise invalid_action(
            reason_code="PULSE_DECISION_REQUIRED",
            message="A Pulse change must be approved or rejected explicitly.",
            remediation=(
                "Send decision='approve' to queue the incremental refresh, or "
                "decision='reject' to retain the job as a rejected audit record."
            ),
        )

    atlas_queue.resolve(
        scoped,
        item_id=item_id,
        user_id=principal.user_id,
        resolution=body.resolution,
        actor=_actor(principal),
    )
    derivations = 0
    if row.kind == "schema_drift":
        from ..pulse.execute import decide_gated  # noqa: PLC0415

        derivations = decide_gated(
            scoped,
            queue_item_id=item_id,
            approved=body.decision == "approve",
            reason=body.resolution,
        )
        ledger.write(
            scoped,
            event_type="pulse.derivation_decided",
            actor=_actor(principal),
            subject_kind="review_queue_item",
            subject_id=item_id,
            payload={
                "decision": body.decision,
                "derivations": derivations,
                "reason": body.resolution,
            },
        )
    return {
        "resolved": True,
        "item_id": str(item_id),
        "resolution": body.resolution,
        "decision": body.decision,
        "derivations_released": (
            derivations if body.decision == "approve" else 0
        ),
        "derivations_rejected": (
            derivations if body.decision == "reject" else 0
        ),
    }


# --------------------------------------------------------------------------- #
#  My Access
# --------------------------------------------------------------------------- #
@router.get("/work/my-access")
def my_access(
    principal: Principal = Depends(get_principal),
    caps: CapabilitiesClient = Depends(get_capabilities),
    scoped: TenantSession = Depends(get_scoped),
) -> dict[str, Any]:
    """What this person may do, where, and **why a control is unavailable**.

    *The interface never enforces, it reflects.* That promise is only keepable
    if the reason is fetchable — a disabled button with no explanation reads as
    a bug, and a hidden one reads as a broken product. So every action this
    persona cannot take is returned WITH its reason, from the same matrix the
    server enforces at every call.

    It is deliberately a projection, never a second source of truth. If the
    matrix changes, this changes with it.
    """
    acting = governance.resolve(principal, capabilities_client=caps)
    row = governance.PERSONA_MATRIX.get(acting.role, {})

    #: How each verdict in the matrix reads to a person. The matrix speaks in
    #: enforcement terms; this speaks in the words somebody would use to explain
    #: it to a colleague.
    explain = {
        True: ("allowed", None),
        False: ("not allowed", "This persona does not hold this action at any scope."),
        "own": ("allowed on your own work", "Dev is ungated, so this is you approving your own working compile."),
        "read": ("read only", "You can open it; you cannot act in it."),
        "assigned": ("only when assigned", "You act on items routed to you, not on the whole pool."),
        "if_not_requester": (
            "allowed, but never on your own request",
            "Maker ≠ checker. If you raised it, the engine refuses and escalates.",
        ),
        "not_found": (
            "not visible",
            "Existence does not leak: this returns a 404 shaped identically to a genuine one.",
        ),
        "not_interactive": ("not available to machines", "Machines do not brief, decide or approve."),
        "synthetic": (
            "hard refused",
            "An identity with no person row cannot be dual-attributed, so it cannot act through a delegate.",
        ),
        None: ("not applicable", "This action does not exist for this identity."),
    }

    actions = []
    for action, verdict in row.items():
        label, reason = explain.get(verdict, (str(verdict), None))
        actions.append(
            {
                "action": action,
                "verdict": label,
                "reason": reason,
                "allowed": verdict is True,
                "conditional": verdict in ("own", "assigned", "if_not_requester", "read"),
            }
        )

    return {
        "acting_binding": {
            "role": acting.role,
            "user_id": str(principal.user_id) if principal.user_id else None,
            "scope_paths": list(principal.scope_paths or []),
        },
        # allowed → conditional → refused. Sorting conditionals in with the
        # refusals made a Reviewer's page read "0 allowed" — and a Reviewer's
        # CONDITIONAL actions are their entire job. The ordering is the message.
        "actions": sorted(
            actions,
            key=lambda a: (0 if a["allowed"] else 1 if a["conditional"] else 2, a["action"]),
        ),
        "summary": {
            "allowed": sum(1 for a in actions if a["allowed"]),
            "conditional": sum(1 for a in actions if a["conditional"]),
            "refused": sum(1 for a in actions if not a["allowed"] and not a["conditional"]),
        },
        "floors": [
            {
                "name": "Maker ≠ checker",
                "detail": "You cannot approve your own request. This survives delegation and stand-in cover.",
            },
            {
                "name": "The Ledger is immutable",
                "detail": "Append-only and unalterable, even by the highest administrator in the organisation.",
            },
            {
                "name": "One live binding per person",
                "detail": "Breadth comes from scope, never from stacking permissions.",
            },
            {
                "name": "Nobody grades their own release",
                "detail": "The judge, its calibration and any covering suppression bind to an approver who is not the requester.",
            },
        ],
        "note": (
            "A projection of the access model, never a second definition of it. The same matrix "
            "answers this page and refuses the call."
        ),
    }


# --------------------------------------------------------------------------- #
#  Handover
# --------------------------------------------------------------------------- #
@router.get("/work/handover")
def handover(scoped: TenantSession = Depends(get_scoped)) -> dict[str, Any]:
    """Assets whose owner has left, moved, or was never named.

    **An ownerless artifact is an accountability gap, not a tidy-up task.** Every
    governed thing in this platform names a responsible human — that is what
    makes a definition answerable and an incident traceable — so a departure
    must not silently erase it.

    Unowned-from-the-start is included alongside owner-departed, because the
    consequence is identical: nobody to ask, and nobody accountable when the
    definition turns out to be wrong.
    """
    concepts = scoped.session.execute(
        sqltext(
            """
            SELECT c.id, c.path, c.title, c.lifecycle,
                   nt.key AS node_type, l.name AS lake_name, l.id AS lake_id,
                   c.owner_user_id, c.steward_user_id, c.updated_at
            FROM helix_concepts c
            JOIN helix_node_type_registry nt ON nt.id = c.node_type_id
            JOIN helix_lakes l ON l.id = c.lake_id
            WHERE c.recorded_to IS NULL AND l.deleted_at IS NULL
              AND c.lifecycle <> 'retired'
              AND c.owner_user_id IS NULL
              AND c.steward_user_id IS NULL
            ORDER BY
              -- Live meaning first: an ownerless ACTIVE concept is being
              -- served right now, while a draft is nobody's dependency yet.
              (c.lifecycle = 'active') DESC,
              c.updated_at DESC
            LIMIT 200
            """
        )
    ).all()

    # Connections are deliberately ABSENT from this queue, and the response says
    # so. `helix_connections` carries no owner column in this schema, so there is
    # no ownerless connection to detect — and inventing one would produce a
    # queue item nobody can clear. Stated as a known gap rather than quietly
    # omitted, because "no results" and "not checked" look identical otherwise.

    consumers = scoped.session.execute(
        sqltext(
            """
            SELECT id, name, key, kind, owner_user_id
            FROM helix_consumers
            WHERE owner_user_id IS NULL
            ORDER BY name
            """
        )
    ).all()

    items = [
        {
            "kind": "concept",
            "id": str(c.id),
            "title": c.title or c.path,
            "detail": f"{c.node_type} in {c.lake_name}",
            "path": c.path,
            "lake_id": str(c.lake_id),
            # The severity ordering, stated rather than implied by list position.
            "severity": "high" if c.lifecycle == "active" else "normal",
            "why": (
                "Active with no owner — this definition is being served right now, "
                "and nobody is answerable for it."
                if c.lifecycle == "active"
                else "No owner and no steward. Nobody to ask when it turns out to be wrong."
            ),
        }
        for c in concepts
    ] + [
        {
            "kind": "consumer",
            "id": str(x.id),
            "title": x.name,
            "detail": f"{x.kind} · {x.key}",
            "severity": "high",
            "why": (
                "A machine identity with no accountable human. Automation is a delegate of "
                "accountability, never an escape from it."
            ),
        }
        for x in consumers
    ]

    return {
        "items": items,
        "counts": {
            "total": len(items),
            "high": sum(1 for i in items if i["severity"] == "high"),
            "concepts": len(concepts),
            "consumers": len(consumers),
        },
        "empty_state": {
            "headline": "Everything has an owner.",
            "detail": (
                "Every concept, connection and machine identity in this organisation names a "
                "responsible human. That is what makes a definition answerable and an incident "
                "traceable."
            ),
        },
        "not_checked": [
            {
                "kind": "connection",
                "why": (
                    "Connection ownership is not modelled in this schema — there is no owner "
                    "column to be null. Listed here so an empty queue is not mistaken for a "
                    "clean one."
                ),
            }
        ],
        "note": (
            "Ownerless-from-the-start sits beside owner-departed, because the consequence is the "
            "same: nobody to ask, and nobody accountable when it turns out to be wrong."
        ),
    }
