"""
Consumer identity — every caller is someone.

A product consumed by an anonymous bearer of one static token records *the
persona asked*, not who actually called. This is the platform's own token
service, so a consumer needs exactly one thing — outbound HTTPS to the Gateway.
No cloud portal, no app registration: an agent on a VM, an on-prem box, another
cloud or a laptop consumes identically. The enterprise IdP authenticates
*humans*; machines authenticate against Helix directly.

Three rules the implementation exists to hold:

**The secret is never stored.** Only a hash. `create_service_account` returns the
plaintext once, at mint, and there is no code path that can produce it again —
so "resend me the secret" is honestly impossible rather than merely discouraged.

**A token cannot widen after it is minted.** Scopes and grant ids are frozen onto
the token. If a grant is broadened tomorrow, yesterday's wristband still says
what it said; the consumer re-authenticates to pick the change up. Reading
scopes live would mean a token quietly gaining reach nobody re-approved.

**Revoking the card kills the wristbands.** Suspending an account invalidates its
live tokens in the same transaction, because a one-click revoke that leaves an
hour of valid tokens behind is a one-click revoke in the marketing sense only.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

from sqlalchemy import text as sqltext

if TYPE_CHECKING:  # pragma: no cover
    from ..db.session import TenantSession

#: Access-token lifetime. One hour: long enough that an agent is not
#: re-authenticating mid-workflow, short enough that a leaked token is a
#: contained incident rather than a standing one. Configurable down, never up
#: past a day — a token that outlives the working day it was issued in has
#: stopped being a session credential.
DEFAULT_TTL_SECONDS = 3600
MAX_TTL_SECONDS = 86_400

#: The scopes a grant may confer. A closed set, because a scope invented at a
#: call site is a permission nobody reviewed.
#:
#: `data:query` is deliberately separate from `answer:read`: an agent that may
#: ask questions is not thereby allowed to run governed SQL against a customer's
#: warehouse, and bundling them would make the narrower grant unexpressible.
SCOPES = frozenset({
    "answer:read",     # Mode 1 — ask a question, get a synthesised answer
    "search:read",     # Mode 2 — semantic search over the product's concepts
    "concept:read",    # Mode 2 — fetch one concept by path
    "index:read",      # Mode 2 — the product's table of contents
    "traverse:read",   # Mode 2 — walk the graph
    "data:query",      # governed SQL against the bound source
    "feedback:write",  # vote on an answer — the ONLY write a consumer has
})

#: Token prefix, so a credential found in a config file or a log is instantly
#: identifiable as a Helix token and can be revoked without guesswork.
TOKEN_PREFIX = "hlx_at_"


class ConsumerDenied(Exception):
    """Authentication or authorisation failed, with a reason worth returning."""

    def __init__(self, code: str, message: str, remediation: str = "") -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.remediation = remediation


@dataclass
class ConsumerPrincipal:
    """Who is calling, and exactly what they may do.

    Assembled once at the door and passed down. Nothing below re-reads the
    database to decide permission — one resolution, one answer, no chance of two
    layers disagreeing about the same token.
    """

    service_account_id: uuid.UUID
    org_id: uuid.UUID
    client_id: str
    name: str
    token_id: uuid.UUID
    scopes: frozenset[str]
    stage: str
    grants: list[dict[str, Any]] = field(default_factory=list)
    #: The human a copilot is acting for, when the token carries the claim.
    #: Both the agent AND the human reach the ledger — closing the gap between
    #: "consumer" and "persona".
    on_behalf_of_user_id: uuid.UUID | None = None

    def may(self, scope: str) -> bool:
        return scope in self.scopes

    def require(self, scope: str) -> None:
        if scope not in self.scopes:
            raise ConsumerDenied(
                "consumption.scope_denied",
                f"This token does not carry the {scope!r} scope.",
                f"It holds: {', '.join(sorted(self.scopes)) or 'nothing'}. Ask "
                f"the product owner to widen the grant, then re-authenticate — "
                f"an existing token never widens on its own.",
            )

    def grant_for(self, product_id: uuid.UUID) -> dict[str, Any] | None:
        for g in self.grants:
            if str(g["product_id"]) == str(product_id):
                return g
        return None


def _hash(value: str) -> str:
    """SHA-256. Compared with `compare_digest` at every use site."""
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


# ---------------------------------------------------------------------------
#  Service accounts
# ---------------------------------------------------------------------------
def create_service_account(
    scoped: "TenantSession",
    *,
    name: str,
    owner_user_id: uuid.UUID,
    kind: str = "agent",
    description: str | None = None,
    workspace_id: uuid.UUID | None = None,
) -> tuple[uuid.UUID, str, str]:
    """Register a robot. Returns ``(id, client_id, client_secret)``.

    Writes BOTH halves: the credential (`helix_service_accounts`) and the
    registry entry (`helix_consumers`). They are two views of one thing —
    `helix_consumers.service_account_id` has referenced this since the schema
    pack shipped — and creating only one leaves the registry empty while grants
    reference a consumer that does not exist.

    The secret is returned **once**. It is stored as a hash and there is no
    function anywhere that can recover it — losing it means rotating it, which
    is the correct outcome and the one that makes the hash worth having.

    The account lands `pending_approval`. Registration is itself an approved
    act: the estate of robots is a governed list, not a side effect of
    integration work, and the named owner is verified here rather than at first
    use.
    """
    account_id = uuid.uuid4()
    client_id = f"hlx_{uuid.uuid4().hex[:24]}"
    client_secret = f"hlx_cs_{secrets.token_urlsafe(36)}"

    if workspace_id is None:
        workspace_id = scoped.session.execute(
            sqltext("SELECT workspace_id FROM helix_lakes WHERE org_id = :org "
                    " LIMIT 1"),
            {"org": scoped.org_id},
        ).scalar()

    scoped.session.execute(
        sqltext(
            """
            INSERT INTO helix_service_accounts
                (id, org_id, workspace_id, client_id, secret_hash,
                 secret_last_four, secret_rotated_at, name, description,
                 owner_user_id, kind, status)
            VALUES (:id, :org, :ws, :cid, :hash, :last4, now(), :name, :descr,
                    :owner, :kind, 'pending_approval')
            """
        ),
        {"id": account_id, "org": scoped.org_id, "ws": workspace_id,
         "cid": client_id, "hash": _hash(client_secret),
         "last4": client_secret[-4:], "name": name, "descr": description,
         "owner": owner_user_id, "kind": kind},
    )

    # The registry half. `helix_consumers.kind` has its own narrower vocabulary
    # than a service account's, so it is mapped rather than passed through — an
    # unmapped kind would violate a CHECK at insert and read as a broken
    # registration rather than as a vocabulary mismatch.
    registry_kind = {
        "agent": "agent", "copilot": "copilot", "workflow": "agent",
        "ide": "coding_agent", "bi_tool": "dashboard", "service": "agent",
    }.get(kind, "agent")

    scoped.session.execute(
        sqltext(
            """
            INSERT INTO helix_consumers
                (id, org_id, workspace_id, key, name, kind, owner_user_id,
                 service_account_id, call_count)
            VALUES (:id, :org, :ws, :key, :name, :kind, :owner, :sa, 0)
            """
        ),
        {"id": uuid.uuid4(), "org": scoped.org_id, "ws": workspace_id,
         "key": _slug(name), "name": name, "kind": registry_kind,
         "owner": owner_user_id, "sa": account_id},
    )
    return account_id, client_id, client_secret


def _slug(name: str) -> str:
    """A registry key from a display name.

    Suffixed with entropy because the key is unique per workspace and two teams
    naming an agent `invoice-agent` is not a conflict either of them should have
    to resolve.
    """
    import re

    base = re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_")[:40] or "consumer"
    return f"{base}_{secrets.token_hex(3)}"


def consumer_id_for(scoped: "TenantSession", account_id: uuid.UUID) -> uuid.UUID | None:
    """The registry row behind a service account."""
    return scoped.session.execute(
        sqltext("SELECT id FROM helix_consumers "
                " WHERE org_id = :org AND service_account_id = :sa"),
        {"org": scoped.org_id, "sa": account_id},
    ).scalar()


def approve_service_account(
    scoped: "TenantSession", *, account_id: uuid.UUID, approved_by: uuid.UUID,
    allow_self_approval: bool = False,
) -> bool:
    """Activate a registered robot. **Maker is not checker, with one exception.**

    Returns True when the approver was the owner — a self-approval — so the
    caller can record it as one. It is deliberately a RETURN VALUE and not a
    silent success: an exception to a control that leaves no trace is not an
    exception, it is a hole.

    `allow_self_approval` is for the holder of the workspace-wide capability
    (`*`), and only that. The rule exists so registration cannot approve itself,
    and for two ordinary admins it still holds exactly as before. But a
    single-operator workspace has nobody else to ask, and a control that cannot
    be satisfied is not a control — it is a product that stops working, and it
    gets worked around in ways nobody records. Better to permit it to the one
    identity that could grant itself the capability anyway, and write down that
    it happened.
    """
    owner = scoped.session.execute(
        sqltext("SELECT owner_user_id, status FROM helix_service_accounts "
                " WHERE org_id = :org AND id = :id"),
        {"org": scoped.org_id, "id": account_id},
    ).first()
    if owner is None:
        raise ConsumerDenied("consumption.no_such_account",
                             "No such service account.")
    self_approved = owner.owner_user_id == approved_by
    if self_approved and not allow_self_approval:
        raise ConsumerDenied(
            "consumption.self_approval",
            "You cannot approve a service account you own.",
            "Registration is a governed act, so the approver must be somebody "
            "other than the owner — otherwise the gate approves itself. A "
            "workspace administrator may approve their own, and it is recorded "
            "as a self-approval when they do.",
        )
    scoped.session.execute(
        sqltext("UPDATE helix_service_accounts "
                "   SET status = 'active', approved_by = :by, approved_at = now(),"
                "       updated_at = now() "
                " WHERE org_id = :org AND id = :id"),
        {"by": approved_by, "org": scoped.org_id, "id": account_id},
    )
    return self_approved


def revoke_service_account(
    scoped: "TenantSession", *, account_id: uuid.UUID, reason: str,
    revoked_by: uuid.UUID | None = None,
) -> int:
    """Suspend the card AND kill every live wristband it minted.

    In one statement pair, in one transaction. A revoke that leaves an hour of
    valid tokens behind is a revoke in the marketing sense only, and an hour is
    exactly long enough for the incident you revoked because of.
    """
    scoped.session.execute(
        sqltext("UPDATE helix_service_accounts "
                "   SET status = 'revoked', disabled_reason = :why, updated_at = now() "
                " WHERE org_id = :org AND id = :id"),
        {"why": reason, "org": scoped.org_id, "id": account_id},
    )
    killed = scoped.session.execute(
        sqltext("UPDATE helix_access_tokens SET revoked_at = now(), updated_at = now() "
                " WHERE org_id = :org AND service_account_id = :id "
                "   AND revoked_at IS NULL"),
        {"org": scoped.org_id, "id": account_id},
    ).rowcount
    return killed


# ---------------------------------------------------------------------------
#  Tokens — OAuth 2.0 client credentials
# ---------------------------------------------------------------------------
def mint_token(
    scoped: "TenantSession",
    *,
    client_id: str,
    client_secret: str,
    ttl_seconds: int = DEFAULT_TTL_SECONDS,
    stage: str | None = None,
    on_behalf_of_user_id: uuid.UUID | None = None,
) -> dict[str, Any]:
    """Exchange the ID card for a day pass.

    The token's scopes are the **union of the account's active grants**, frozen
    at this moment. A grant broadened tomorrow does not widen this token; the
    consumer re-authenticates and gets a new one. That is the difference between
    a credential and a live permission lookup, and only the first can be audited
    after the fact.
    """
    from ..org_status import GONE, org_is_active  # noqa: PLC0415

    if not org_is_active(scoped.session, scoped.org_id):      # deletion plan U3
        raise ConsumerDenied("consumption.org_deleted", GONE, "Nothing it published is served until root restores it.")
    ttl = max(60, min(int(ttl_seconds), MAX_TTL_SECONDS))

    row = scoped.session.execute(
        sqltext(
            """
            SELECT id, org_id, secret_hash, status, name
              FROM helix_service_accounts
             WHERE client_id = :cid
            """
        ),
        {"cid": client_id},
    ).first()

    # One refusal for "no such client" and "wrong secret", deliberately: two
    # distinguishable failures let an attacker enumerate valid client ids.
    if row is None or not hmac.compare_digest(row.secret_hash, _hash(client_secret)):
        raise ConsumerDenied(
            "consumption.invalid_client",
            "Client authentication failed.",
            "Check the client id and secret. If the secret was lost it cannot "
            "be recovered — rotate it.",
        )
    if row.status != "active":
        raise ConsumerDenied(
            "consumption.account_not_active",
            f"This service account is {row.status.replace('_', ' ')}.",
            "A registered account must be approved by a workspace admin before "
            "it can obtain a token.",
        )

    grants = _active_grants(scoped, account_id=row.id, stage=stage)
    if not grants:
        raise ConsumerDenied(
            "consumption.no_grants",
            "This account holds no active grant.",
            "Publishing a product puts it on the shelf; a grant is what lets a "
            "named consumer read it. Ask the product owner to raise one.",
        )

    # A stage-pinned token cannot reach another stage. Not by policy — the
    # stage is stamped on the token and every read filters on it. Without an explicit stage, a credential holding
    # both prefers PROD, and the token carries only that stage's grants: it used to take grants[0]'s stage but keep
    # every grant, so a read could pick a grant from the other stage and be refused (G7).
    pinned = stage or ("prod" if any(g["stage"] == "prod" for g in grants) else grants[0]["stage"])
    grants = [g for g in grants if g["stage"] == pinned]
    scopes: set[str] = set()
    for g in grants:
        scopes.update(g.get("scopes") or [])

    token = f"{TOKEN_PREFIX}{secrets.token_urlsafe(40)}"
    token_id = uuid.uuid4()
    expires = datetime.now(UTC) + timedelta(seconds=ttl)

    import json

    scoped.session.execute(
        sqltext(
            """
            INSERT INTO helix_access_tokens
                (id, org_id, service_account_id, token_hash, token_prefix,
                 scopes, grant_ids, stage, issued_at, expires_at)
            VALUES (:id, :org, :sa, :hash, :prefix, CAST(:scopes AS jsonb),
                    CAST(:grants AS jsonb), :stage, now(), :expires)
            """
        ),
        {"id": token_id, "org": row.org_id, "sa": row.id,
         "hash": _hash(token), "prefix": token[:16],
         "scopes": json.dumps(sorted(scopes)),
         "grants": json.dumps([str(g["id"]) for g in grants]),
         "stage": pinned, "expires": expires},
    )

    return {
        "access_token": token,
        "token_type": "Bearer",
        "expires_in": ttl,
        "scope": " ".join(sorted(scopes)),
        # Returned so a consumer can log WHICH stage it is pinned to rather
        # than assuming production and discovering otherwise in an incident.
        "stage": pinned,
        "issued_to": row.name,
    }


def resolve_token(scoped: "TenantSession", token: str) -> ConsumerPrincipal:
    """Turn a bearer token into a principal, or refuse with a reason."""
    from ..org_status import GONE, org_is_active  # noqa: PLC0415

    if not org_is_active(scoped.session, scoped.org_id):      # deletion plan U3
        raise ConsumerDenied("consumption.org_deleted", GONE, "Nothing it published is served until root restores it.")
    if not token or not token.startswith(TOKEN_PREFIX):
        raise ConsumerDenied(
            "consumption.malformed_token",
            "That is not a Helix access token.",
            f"Tokens begin with {TOKEN_PREFIX!r}. Obtain one from "
            f"POST /v2/oauth/token using your client id and secret.",
        )

    row = scoped.session.execute(
        sqltext(
            """
            SELECT t.id, t.org_id, t.service_account_id, t.scopes, t.grant_ids,
                   t.stage, t.expires_at, t.revoked_at,
                   a.client_id, a.name, a.status
              FROM helix_access_tokens t
              JOIN helix_service_accounts a
                ON a.id = t.service_account_id AND a.org_id = t.org_id
             WHERE t.token_hash = :hash
            """
        ),
        {"hash": _hash(token)},
    ).first()

    if row is None:
        raise ConsumerDenied("consumption.invalid_token",
                             "This token is not recognised.")
    if row.revoked_at is not None:
        raise ConsumerDenied(
            "consumption.token_revoked", "This token has been revoked.",
            "Re-authenticate. If authentication also fails, the service "
            "account itself was revoked.",
        )
    if row.expires_at <= datetime.now(UTC):
        raise ConsumerDenied(
            "consumption.token_expired", "This token has expired.",
            "Tokens are short-lived by design. Re-authenticate with your "
            "client credentials.",
        )
    if row.status != "active":
        # The account was suspended after this token was minted. Checked
        # separately so the message names the real cause rather than reporting
        # a valid token as invalid.
        raise ConsumerDenied(
            "consumption.account_not_active",
            f"The service account behind this token is {row.status}.",
        )

    grants = _grants_by_id(scoped, [uuid.UUID(g) for g in (row.grant_ids or [])])

    # METERING MUST NEVER BLOCK THE REQUEST IT IS METERING.
    #
    # This is a plain UPDATE on the token row, so it takes a row lock held
    # until the request's transaction ends. The MCP Streamable HTTP transport
    # opens a GET that streams heartbeats for five minutes, and that request
    # resolved this same token first -- so the lock sat there for the life of
    # the stream while the `tools/list` POST behind it waited on the same row
    # and died at the 30-second statement timeout. A five-minute stream against
    # a 30-second timeout does not fail sometimes; it fails every time, and it
    # surfaced as "could not list tools", pointing at the protocol.
    #
    # SKIP LOCKED makes the write best-effort: if somebody else holds the row,
    # the count is not incremented and the request proceeds. `last_used_at` is
    # an operational metric. Losing an increment when a token is used twice at
    # once costs a number; blocking cost the product.
    scoped.session.execute(
        sqltext("UPDATE helix_access_tokens "
                "   SET last_used_at = now(), use_count = use_count + 1 "
                " WHERE id IN (SELECT id FROM helix_access_tokens "
                "               WHERE id = :id FOR UPDATE SKIP LOCKED)"),
        {"id": row.id},
    )

    return ConsumerPrincipal(
        service_account_id=row.service_account_id,
        org_id=row.org_id,
        client_id=row.client_id,
        name=row.name,
        token_id=row.id,
        # Frozen at mint, read back here. Not recomputed from the grants: a
        # token that widens because a grant widened is a permission nobody
        # re-approved.
        scopes=frozenset(row.scopes or []),
        stage=row.stage or "prod",
        grants=grants,
    )


def _active_grants(
    scoped: "TenantSession", *, account_id: uuid.UUID, stage: str | None
) -> list[dict[str, Any]]:
    rows = scoped.session.execute(
        sqltext(
            """
            SELECT id, product_id, lake_id, product_version_id, stage, scopes,
                   masking_policy, row_filters, quota_per_day, qps_cap, expires_at
              FROM helix_consumption_grants
             WHERE org_id = :org AND service_account_id = :sa
               AND state = 'active'
               AND revoked_at IS NULL
               -- NULL is "never expires" (a share issued that way, a coded app's grant): `> now()` alone is never
               -- true for it, and such a credential could not mint a token at all.
               AND (expires_at IS NULL OR expires_at > now())
               AND (CAST(:stage AS text) IS NULL OR stage = CAST(:stage AS text))
            """
        ),
        {"org": scoped.org_id, "sa": account_id, "stage": stage},
    ).all()
    return [dict(r._mapping) for r in rows]


def _grants_by_id(
    scoped: "TenantSession", grant_ids: list[uuid.UUID]
) -> list[dict[str, Any]]:
    if not grant_ids:
        return []
    rows = scoped.session.execute(
        sqltext(
            """
            SELECT id, product_id, lake_id, product_version_id, stage, scopes,
                   masking_policy, row_filters, quota_per_day, qps_cap,
                   expires_at, state, revoked_at
              FROM helix_consumption_grants
             WHERE org_id = :org AND id = ANY(:ids)
            """
        ),
        {"org": scoped.org_id, "ids": grant_ids},
    ).all()
    # A grant revoked AFTER the token was minted must stop working immediately.
    # This is the one place the live state beats the frozen copy, and it is the
    # right way round: revocation may narrow a token, never widen it.
    return [
        dict(r._mapping) for r in rows
        if r.state == "active" and r.revoked_at is None
    ]
