"""The Decision Ledger — hash-chained, append-only, dual-attributed.

Two properties make this an audit artefact rather than a log table.

**The chain.** Each entry's hash covers the previous entry's hash, so removing
or altering one row breaks every link after it. Verification is a scan, not a
trust exercise. Governance-class events chain **synchronously**, under a
per-org advisory lock, because an async writer that drops one entry produces a
chain that verifies fine and is missing a fact.

**Dual attribution.** Every act the Autopilot performs is signed *Maya (via
Autopilot)* — one human, one delegate, never anonymous. That is enforced by a
CHECK on the table, not by remembering to pass a field.

Extensions go in ``payload``, never as new columns: the hash covers a fixed
shape, so a new column would invalidate every prior link. That is exactly why
``feedback_event`` from the learning loop is a payload extension.
"""
from __future__ import annotations

import hashlib
import json
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import text

from .db.session import TenantSession

#: Event types that chain synchronously. Everything else may be written
#: fire-and-forget off the request path, because a delayed operational metric
#: costs latency and a missing governance entry costs the audit.
GOVERNANCE_PREFIXES = (
    "lake.", "concept.", "edge.", "proposal.", "promotion.", "grant.",
    "approval.", "attest.", "reconciliation.", "certification.", "bulk.",
    # `consumer.` chains here because activating a service account IS the
    # maker/checker gate -- it is the decision that lets a robot obtain a token
    # at all, and the one an auditor asks about when a workspace administrator
    # approves their own. Written fire-and-forget it could be the entry that is
    # missing, which is the one case the distinction above exists to prevent.
    "consumer.",
)

#: Advisory lock namespace for ledger chaining. Distinct from the three
#: migration locks (112233 / 770311 / 880412), which share one keyspace under a
#: single database.
LEDGER_LOCK_NAMESPACE = 880_500


def is_governance_event(event_type: str) -> bool:
    return event_type.startswith(GOVERNANCE_PREFIXES)


def _canonical(payload: dict[str, Any]) -> str:
    """Sorted, separator-fixed JSON.

    Key order decides the digest, so it has to be pinned. ``sort_keys`` plus
    fixed separators means the same logical payload hashes identically whichever
    process wrote it and whichever Python version serialised it.
    """
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)


def compute_hash(
    *,
    org_id: uuid.UUID,
    seq: int,
    event_type: str,
    actor_type: str,
    actor_id: str | None,
    on_behalf_of_user_id: uuid.UUID | None,
    subject_kind: str | None,
    subject_id: uuid.UUID | None,
    payload: dict[str, Any],
    created_at: datetime,
    prev_hash: bytes | None,
) -> bytes:
    """The chain link.

    ``prev_hash`` is included, which is what makes this a chain rather than a
    row-wise checksum: altering entry N invalidates N+1, N+2 and everything
    after, so tampering cannot be localised.
    """
    material = "|".join(
        [
            str(org_id),
            str(seq),
            event_type,
            actor_type,
            actor_id or "",
            str(on_behalf_of_user_id or ""),
            subject_kind or "",
            str(subject_id or ""),
            _canonical(payload),
            created_at.astimezone(timezone.utc).isoformat(),
            (prev_hash or b"").hex(),
        ]
    )
    return hashlib.sha256(material.encode("utf-8")).digest()


@dataclass(frozen=True)
class Actor:
    """Who acted, and on whose behalf.

    The Autopilot case is the reason this is a type rather than two strings: an
    autopilot act **must** carry the human, and building it through
    :meth:`autopilot` makes that unforgettable rather than merely required.
    """

    actor_type: str
    actor_id: str | None = None
    on_behalf_of_user_id: uuid.UUID | None = None
    binding_id: uuid.UUID | None = None

    @classmethod
    def user(cls, user_id: uuid.UUID, binding_id: uuid.UUID | None = None) -> "Actor":
        return cls("user", str(user_id), None, binding_id)

    @classmethod
    def autopilot(
        cls,
        thread_id: uuid.UUID,
        on_behalf_of: uuid.UUID,
        binding_id: uuid.UUID | None = None,
    ) -> "Actor":
        """*Maya (via Autopilot)*.

        ``on_behalf_of`` is a required positional argument, because an
        Autopilot act with no human behind it is precisely what dual
        attribution exists to prevent — and the database CHECK would refuse it
        anyway, one layer too late to be a good error message.
        """
        return cls("autopilot", str(thread_id), on_behalf_of, binding_id)

    @classmethod
    def process(cls, name: str) -> "Actor":
        return cls("process", f"process:{name}")

    @classmethod
    def service_account(cls, sa_id: uuid.UUID, on_behalf_of: uuid.UUID | None = None) -> "Actor":
        return cls("service_account", str(sa_id), on_behalf_of)


def write(
    scoped: TenantSession,
    *,
    event_type: str,
    actor: Actor,
    subject_kind: str | None = None,
    subject_id: uuid.UUID | None = None,
    lake_id: uuid.UUID | None = None,
    product_version_id: uuid.UUID | None = None,
    payload: dict[str, Any] | None = None,
    correlation_id: str | None = None,
) -> uuid.UUID:
    """Append one entry and return its id.

    Governance events take a per-org advisory lock for the duration of the
    transaction, so two concurrent writers cannot both read sequence N and both
    chain onto the same predecessor — which would produce two entries claiming
    the same position and a chain that cannot be verified.
    """
    session = scoped.session
    org_id = scoped.org_id
    payload = payload or {}

    if is_governance_event(event_type):
        session.execute(
            text("SELECT pg_advisory_xact_lock(:ns, :org)"),
            {"ns": LEDGER_LOCK_NAMESPACE, "org": hash(org_id) & 0x7FFFFFFF},
        )

    row = session.execute(
        text(
            """
            SELECT seq, entry_hash FROM helix_ledger_entries
            WHERE org_id = :org ORDER BY seq DESC LIMIT 1
            """
        ),
        {"org": org_id},
    ).first()

    seq = (row.seq if row else 0) + 1
    prev_hash = row.entry_hash if row else None
    created_at = datetime.now(timezone.utc)
    entry_id = uuid.uuid4()

    entry_hash = compute_hash(
        org_id=org_id,
        seq=seq,
        event_type=event_type,
        actor_type=actor.actor_type,
        actor_id=actor.actor_id,
        on_behalf_of_user_id=actor.on_behalf_of_user_id,
        subject_kind=subject_kind,
        subject_id=subject_id,
        payload=payload,
        created_at=created_at,
        prev_hash=prev_hash,
    )

    session.execute(
        text(
            """
            INSERT INTO helix_ledger_entries
              (id, org_id, seq, event_type, lake_id, product_version_id,
               subject_kind, subject_id, actor_type, actor_id,
               on_behalf_of_user_id, binding_id, payload, prev_hash, entry_hash,
               correlation_id, created_at, data_class)
            VALUES
              (:id, :org, :seq, :et, :lake, :pv, :sk, :si, :at, :ai, :obo, :bid,
               CAST(:payload AS jsonb), :prev, :hash, :corr, :created, 'content')
            """
        ),
        {
            "id": entry_id, "org": org_id, "seq": seq, "et": event_type,
            "lake": lake_id, "pv": product_version_id,
            "sk": subject_kind, "si": subject_id,
            "at": actor.actor_type, "ai": actor.actor_id,
            "obo": actor.on_behalf_of_user_id, "bid": actor.binding_id,
            "payload": _canonical(payload), "prev": prev_hash, "hash": entry_hash,
            "corr": correlation_id, "created": created_at,
        },
    )
    return entry_id


def verify_chain(scoped: TenantSession, *, limit: int | None = None) -> dict[str, Any]:
    """Walk the chain and report the first break.

    Returns rather than raises: an auditor wants *where* it broke, and a
    verification that stops at an exception loses the position.
    """
    sql = """
        SELECT id, seq, event_type, actor_type, actor_id, on_behalf_of_user_id,
               subject_kind, subject_id, payload, created_at, prev_hash, entry_hash
        FROM helix_ledger_entries WHERE org_id = :org ORDER BY seq
    """
    if limit:
        sql += f" LIMIT {int(limit)}"

    rows = scoped.session.execute(text(sql), {"org": scoped.org_id}).all()

    expected_prev: bytes | None = None
    for i, r in enumerate(rows):
        if r.prev_hash != expected_prev:
            return {
                "ok": False, "checked": i, "broken_at_seq": r.seq,
                "reason": "prev_hash does not match the preceding entry's hash",
            }
        recomputed = compute_hash(
            org_id=scoped.org_id, seq=r.seq, event_type=r.event_type,
            actor_type=r.actor_type, actor_id=r.actor_id,
            on_behalf_of_user_id=r.on_behalf_of_user_id,
            subject_kind=r.subject_kind, subject_id=r.subject_id,
            payload=r.payload or {}, created_at=r.created_at, prev_hash=r.prev_hash,
        )
        if recomputed != bytes(r.entry_hash):
            return {
                "ok": False, "checked": i, "broken_at_seq": r.seq,
                "reason": "entry contents do not match its recorded hash",
            }
        expected_prev = bytes(r.entry_hash)

    return {"ok": True, "checked": len(rows), "broken_at_seq": None, "reason": None}
