"""The review queue — **one inbox, ten origins**.

This is the screen a steward opens at 9:30, and the reason stewardship becomes a
habit rather than a chore. Everything else in Atlas feeds it, and **nothing is
allowed to invent a second inbox** — a second queue is how the first one stops
being trusted as complete.

Three details decide whether it stays usable:

* **Dedupe.** Re-enqueueing the same key while an item is open bumps evidence
  and confidence rather than creating a duplicate. Without it a nightly producer
  turns one real problem into thirty identical rows.
* **SLA in business days**, against the workspace calendar. A Friday-afternoon
  item with a two-business-day SLA is due Tuesday, not Sunday — get that wrong
  and every weekend looks like a breach, and stewards learn to ignore the
  colour.
* **A positive empty state.** "Queue clear" with the week's throughput, not a
  shrug.

**AI drafts every item and approves none.**
"""
from __future__ import annotations

import json
import uuid
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from typing import Any, Protocol, Sequence

from sqlalchemy import text as sqltext

from .. import ledger
from ..db.session import TenantSession
from ..errors import capability_denied, not_found


class QueueProducer(Protocol):
    """One protocol, ten implementations. The contract is deliberately small."""

    kind: str

    def dedupe_key(self, payload: dict[str, Any]) -> str: ...
    def build(self, payload: dict[str, Any]) -> dict[str, Any]: ...


def business_days_from(
    start: datetime, days: int, *, holidays: Sequence[str] = ()
) -> datetime:
    """Add N **business days**, skipping weekends and workspace holidays.

    Wall-clock hours would make a Friday item due on Sunday, which reads as a
    breach nobody could have prevented. The calendar is the tenant's, not ours —
    an Indian workspace and a German one do not share holidays, and hardcoding
    either is worse than hardcoding neither.
    """
    holiday_set = {date.fromisoformat(h) for h in holidays}
    current = start
    remaining = days
    while remaining > 0:
        current += timedelta(days=1)
        if current.weekday() >= 5:  # Saturday, Sunday
            continue
        if current.date() in holiday_set:
            continue
        remaining -= 1
    return current


def enqueue(
    scoped: TenantSession,
    *,
    lake_id: uuid.UUID,
    kind: str,
    dedupe_key: str,
    title: str,
    summary: str | None = None,
    subject_kind: str | None = None,
    subject_id: uuid.UUID | None = None,
    origin_signal: str | None = None,
    channel: str | None = None,
    evidence_refs: dict[str, Any] | None = None,
    confidence: float | None = None,
    domain: str | None = None,
    workspace_id: uuid.UUID | None = None,
    product_id: uuid.UUID | None = None,
) -> uuid.UUID:
    """Add or **bump**. Never duplicate an open item.

    Bumping rather than inserting is what lets a producer run every night
    without teaching stewards that the queue is mostly noise.
    """
    existing = scoped.session.execute(
        sqltext(
            """
            SELECT id, confidence, evidence_refs FROM helix_review_queue_items
            WHERE lake_id = :lake
              AND product_id IS NOT DISTINCT FROM :pid
              AND dedupe_key = :k AND state IN ('open','claimed')
            """
        ),
        {"lake": lake_id, "pid": product_id, "k": dedupe_key},
    ).first()

    if existing is not None:
        merged = {**(existing.evidence_refs or {}), **(evidence_refs or {})}
        merged["occurrences"] = int(merged.get("occurrences", 1)) + 1
        scoped.session.execute(
            sqltext(
                """
                UPDATE helix_review_queue_items
                SET evidence_refs = CAST(:ev AS jsonb),
                    confidence = GREATEST(COALESCE(confidence, 0), COALESCE(:conf, 0))
                WHERE id = :id
                """
            ),
            {"ev": json.dumps(merged, default=str), "conf": confidence, "id": existing.id},
        )
        return existing.id

    sla_due = _sla_due(scoped, workspace_id=workspace_id, kind=kind)
    item_id = uuid.uuid4()

    scoped.session.execute(
        sqltext(
            """
            INSERT INTO helix_review_queue_items
              (id, org_id, lake_id, product_id, kind, dedupe_key, subject_kind,
               subject_id, title, summary, origin_signal, channel, evidence_refs,
               confidence, domain, state, sla_due_at, data_class)
            VALUES (:id, :org, :lake, :pid, :kind, :k, :sk, :si, :title, :summary,
                    :origin, :channel, CAST(:ev AS jsonb), :conf, :domain, 'open',
                    :due, 'operational_metadata')
            """
        ),
        {
            "id": item_id, "org": scoped.org_id, "lake": lake_id, "pid": product_id,
            "kind": kind, "k": dedupe_key, "sk": subject_kind, "si": subject_id,
            "title": title, "summary": summary, "origin": origin_signal,
            "channel": channel,
            "ev": json.dumps({**(evidence_refs or {}), "occurrences": 1}, default=str),
            "conf": confidence, "domain": domain, "due": sla_due,
        },
    )
    return item_id


def _sla_due(scoped, *, workspace_id, kind: str) -> datetime | None:
    if workspace_id is None:
        return None
    row = scoped.session.execute(
        sqltext(
            "SELECT business_days, holidays FROM helix_sla_policies "
            "WHERE workspace_id = :ws AND kind = :k"
        ),
        {"ws": workspace_id, "k": kind},
    ).first()
    if row is None:
        return None
    return business_days_from(
        datetime.now(timezone.utc), row.business_days, holidays=row.holidays or []
    )


def claim(
    scoped: TenantSession, *, item_id: uuid.UUID, user_id: uuid.UUID, actor: ledger.Actor
) -> None:
    """Claim an item. **The Autopilot may enqueue and may not claim.**"""
    if actor.actor_type == "autopilot":
        raise capability_denied(
            message="The Autopilot may raise queue items and may not work them.",
            remediation="A human claims, decides and resolves. The Autopilot drafts.",
        )
    scoped.session.execute(
        sqltext(
            "UPDATE helix_review_queue_items "
            "SET state = 'claimed', assignee_id = :u, claimed_at = now() "
            "WHERE id = :id AND state = 'open'"
        ),
        {"u": user_id, "id": item_id},
    )


def resolve(
    scoped: TenantSession,
    *,
    item_id: uuid.UUID,
    user_id: uuid.UUID,
    resolution: str,
    actor: ledger.Actor,
) -> None:
    if actor.actor_type == "autopilot":
        raise capability_denied(
            message="The Autopilot may not resolve a queue item.",
        )
    scoped.session.execute(
        sqltext(
            """
            UPDATE helix_review_queue_items
            SET state = 'resolved', resolution = :r, resolved_at = now(),
                assignee_id = COALESCE(assignee_id, :u)
            WHERE id = :id
            """
        ),
        {"r": resolution, "u": user_id, "id": item_id},
    )
    ledger.write(
        scoped, event_type="proposal.queue_resolved", actor=actor,
        subject_kind="review_queue_item", subject_id=item_id,
        payload={"resolution": resolution, "resolved_by": str(user_id)},
    )


def sweep_slas(scoped: TenantSession, *, workspace_id: uuid.UUID | None = None) -> dict[str, int]:
    """Mark breaches and escalate. Breaches are recorded **permanently**.

    Governance gets measured, which is what makes it credible in an audit — a
    breach that quietly disappears once resolved leaves no evidence the SLA ever
    meant anything.
    """
    breached = scoped.session.execute(
        sqltext(
            """
            UPDATE helix_review_queue_items
            SET breached_at = now()
            WHERE state IN ('open','claimed')
              AND sla_due_at IS NOT NULL AND sla_due_at < now()
              AND breached_at IS NULL
            RETURNING id
            """
        )
    ).scalars().all()

    escalated = scoped.session.execute(
        sqltext(
            """
            UPDATE helix_review_queue_items
            SET escalated_at = now()
            WHERE breached_at IS NOT NULL AND escalated_at IS NULL
              AND breached_at < now() - interval '1 hour'
            RETURNING id
            """
        )
    ).scalars().all()

    return {"breached": len(breached), "escalated": len(escalated)}


def inbox(
    scoped: TenantSession,
    *,
    lake_id: uuid.UUID | None = None,
    assignee_id: uuid.UUID | None = None,
    kinds: Sequence[str] | None = None,
    state: str = "open",
    limit: int = 100,
) -> dict[str, Any]:
    """One list, sorted by **what breaches first**."""
    clauses = ["1=1"]
    params: dict[str, Any] = {"lim": limit}

    if lake_id:
        clauses.append("lake_id = :lake")
        params["lake"] = lake_id
    if assignee_id:
        clauses.append("assignee_id = :a")
        params["a"] = assignee_id
    if kinds:
        clauses.append("kind = ANY(:kinds)")
        params["kinds"] = list(kinds)
    if state:
        clauses.append("state = :state")
        params["state"] = state

    rows = scoped.session.execute(
        sqltext(
            f"""
            SELECT id, kind, title, summary, origin_signal, confidence, domain,
                   state, assignee_id, sla_due_at, breached_at, created_at
            FROM helix_review_queue_items
            WHERE {' AND '.join(clauses)}
            ORDER BY sla_due_at NULLS LAST, created_at
            LIMIT :lim
            """
        ),
        params,
    ).all()

    items = [
        {
            "id": str(r.id), "kind": r.kind, "title": r.title, "summary": r.summary,
            "origin_signal": r.origin_signal, "confidence": float(r.confidence or 0),
            "domain": r.domain, "state": r.state,
            "assignee_id": str(r.assignee_id) if r.assignee_id else None,
            "sla": _sla_chip(r.sla_due_at, r.breached_at),
            "created_at": r.created_at.isoformat() if r.created_at else None,
        }
        for r in rows
    ]

    if items:
        return {"items": items, "empty_state": None}

    # A POSITIVE empty state, not a shrug. The throughput figure is what turns
    # "nothing here" into "you cleared it".
    throughput = scoped.session.execute(
        sqltext(
            """
            SELECT count(*) FROM helix_review_queue_items
            WHERE state = 'resolved' AND resolved_at > now() - interval '7 days'
            """
        )
    ).scalar_one()

    return {
        "items": [],
        "empty_state": {
            "headline": "Queue clear.",
            "detail": f"{throughput} item(s) resolved in the last seven days.",
        },
    }


def _sla_chip(due: datetime | None, breached: datetime | None) -> dict[str, Any]:
    """Green over a day, amber under, red breached — with the policy on hover."""
    if breached:
        return {"state": "breached", "colour": "red",
                "hover": "Past its SLA. This breach is recorded permanently."}
    if due is None:
        return {"state": "none", "colour": "grey", "hover": "No SLA policy for this kind."}

    remaining = due - datetime.now(timezone.utc)
    if remaining > timedelta(days=1):
        return {"state": "ok", "colour": "green",
                "hover": f"Due {due.date().isoformat()}."}
    return {"state": "due_soon", "colour": "amber",
            "hover": f"Due {due.date().isoformat()} — under a day remaining."}


def route(
    scoped: TenantSession, *, item_id: uuid.UUID, workspace_id: uuid.UUID
) -> uuid.UUID | None:
    """Assign by domain, then by strategy.

    Out-of-office candidates are excluded, because round-robin into a void looks
    exactly like an assigned item and is the reason SLAs breach silently.
    """
    item = scoped.session.execute(
        sqltext("SELECT domain FROM helix_review_queue_items WHERE id = :id"),
        {"id": item_id},
    ).first()
    if item is None:
        raise not_found(message="No such queue item.")

    rule = scoped.session.execute(
        sqltext(
            """
            SELECT strategy, candidate_user_ids, out_of_office_user_ids
            FROM helix_queue_assignment_rules
            WHERE workspace_id = :ws
              AND (domain = :domain OR domain IS NULL)
            ORDER BY (domain IS NOT NULL) DESC LIMIT 1
            """
        ),
        {"ws": workspace_id, "domain": item.domain},
    ).first()

    if rule is None or not rule.candidate_user_ids:
        return None

    away = set(rule.out_of_office_user_ids or [])
    candidates = [c for c in rule.candidate_user_ids if c not in away]
    if not candidates:
        return None

    if rule.strategy == "manual":
        return None

    if rule.strategy == "least_loaded":
        loads = scoped.session.execute(
            sqltext(
                """
                SELECT assignee_id, count(*) AS n FROM helix_review_queue_items
                WHERE state IN ('open','claimed') AND assignee_id = ANY(:c)
                GROUP BY assignee_id
                """
            ),
            {"c": candidates},
        ).all()
        by_user = {str(r.assignee_id): r.n for r in loads}
        chosen = min(candidates, key=lambda c: by_user.get(str(c), 0))
    else:  # round_robin
        n = scoped.session.execute(
            sqltext("SELECT count(*) FROM helix_review_queue_items WHERE domain = :d"),
            {"d": item.domain},
        ).scalar_one()
        chosen = candidates[n % len(candidates)]

    scoped.session.execute(
        sqltext("UPDATE helix_review_queue_items SET assignee_id = :u WHERE id = :id"),
        {"u": chosen, "id": item_id},
    )
    return chosen
