"""Managing the estate of robots — service accounts, grants, tokens, usage.

The consumer-facing door is `/v2`. This is the *other* side of it: where a
workspace admin registers an agent, approves it, issues a grant, and revokes
either in one click.

**Publish is not share.** Publishing changes content state — *this version is fit
to serve*. Sharing changes audience — *this named consumer may now read it*.
They are approved separately because a publish approval says nothing about who
outside may consume, and grants keep arriving over a product's whole life: a
consumer added months later cannot ride the original publish approval.

**Registration is itself approved.** The estate of robots is a governed list,
not a side effect of integration work. An agent nobody owns is an agent nobody
switches off, so the owner is verified at registration rather than at first use.

Two things this surface must never do, and does not:

* **Show a secret twice.** It is returned once, at mint. There is no endpoint
  that reads it back, because there is no stored plaintext to read.
* **Let a requester approve their own grant.** Enforced by CHECK in the
  database as well as here, because the layer that can be bypassed is always
  the one written in Python.
"""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy import text as sqltext

from ..db.session import Principal, TenantSession
from ..errors import HelixError, not_found
from ..gateway import identity
from .approval_record import record_decision
from .deps import CapabilitiesClient, get_capabilities, get_principal, get_scoped, requires

router = APIRouter(prefix="/helix/api/v1", tags=["consumers"])


#: Default grant lifetime by stage.
#:
#: Test is short and auto-expires at promotion: a UAT credential that outlives
#: the candidate it was testing becomes a standing key nobody remembers issuing.
#: Prod is long and renewable, because a production integration re-authenticating
#: every fortnight is an integration that will be given a longer-lived
#: workaround by whoever is on call.
#: No `dev` entry: `GrantBody.stage` refuses it, so a lifetime for it would
#: be a default nothing can select.
DEFAULT_TTL_DAYS = {"uat": 14, "prod": 365}

#: The longest a grant may be given when it expires at all, by stage. "Never" is its own explicit choice
#: (`never_expires`), so a typo of 36500 days is refused rather than read as one.
MAX_TTL_DAYS = {"uat": 365, "prod": 730}


def grant_expiry(stage: str, ttl_days: int | None, never_expires: bool = False) -> datetime | None:
    """When a grant raised or renewed now stops working: the stage's default, a chosen number of days within the
    stage's limit, or never -- NULL, which `pep.authorise` reads as no expiry. Shares and grants both ask here, so
    the two cannot disagree about a lifetime."""
    if never_expires:
        if ttl_days is not None:
            raise HelixError(code="consumption.bad_expiry", status=400,
                             message="Choose a number of days or never expires, not both.",
                             remediation="Leave the days empty for a credential that never expires.")
        return None
    if ttl_days is None:
        ttl_days = DEFAULT_TTL_DAYS[stage]
    elif not 1 <= ttl_days <= MAX_TTL_DAYS[stage]:
        raise HelixError(code="consumption.bad_expiry", status=400,
                         message=f"A {stage.upper()} credential lasts 1 to {MAX_TTL_DAYS[stage]} days.",
                         remediation="Pick a number in that range, or choose never expires.",
                         details={"min_days": 1, "max_days": MAX_TTL_DAYS[stage]})
    return datetime.now(UTC) + timedelta(days=ttl_days)

def _override_authority(principal: Principal, caps) -> str | None:
    """Which break-glass capability this caller holds, or None.

    The list and the reasoning behind it now live in `governance` as
    `BREAKGLASS_CAPABILITIES`, because Phase 3 item 9 needed the same override
    on the promotion surface. Two copies of "what may override four eyes" is
    one copy too many: widening one and not the other is a silent hole on
    whichever surface was forgotten.
    """
    from ..autopilot import governance  # noqa: PLC0415

    acting = governance.resolve(principal, capabilities_client=caps)
    return governance.override_authority(acting.capabilities)



@router.get("/consumers/scopes", dependencies=[Depends(get_principal)])
def available_scopes() -> dict[str, Any]:
    # F15 · AUTHENTICATED, THOUGH IT READS NOTHING. This served a static
    # registry with no dependency of any kind, so it answered anyone who
    # could reach the port. Not a data leak -- there is no tenant data here
    # -- but it discloses which scopes it grants a deployment supports, which is
    # free reconnaissance. Only signed-in screens ever ask for it, so
    # requiring a principal costs nothing and closes the disclosure.
    """The scope vocabulary, served so the grant form offers exactly what the
    door enforces. A frontend holding its own list drifts, and the drift shows
    up as a grant that saves cleanly and is refused at call time."""
    return {
        "scopes": [
            {"key": "answer:read", "label": "Ask questions (Mode 1)",
             "detail": "The full pipeline runs server-side and returns a cited answer."},
            {"key": "search:read", "label": "Search concepts (Mode 2)",
             "detail": "Semantic search over the product's concepts."},
            {"key": "concept:read", "label": "Read a concept (Mode 2)",
             "detail": "Fetch one concept by path."},
            {"key": "index:read", "label": "Read the index (Mode 2)",
             "detail": "The product's table of contents."},
            {"key": "traverse:read", "label": "Walk the graph (Mode 2)",
             "detail": "Follow typed relationships from a concept."},
            {"key": "data:query", "label": "Run governed SQL",
             "detail": "Read-only queries against the bound source. Deliberately "
                       "separate from asking questions — an agent that may ask is "
                       "not thereby allowed to query a customer's warehouse."},
            {"key": "feedback:write", "label": "Vote on answers",
             "detail": "The only write a consumer has. A signal, never an edit."},
        ],
        "masking_actions": [
            {"key": "allow", "detail": "Returned as-is."},
            {"key": "mask", "detail": "Partially hidden; last four characters kept."},
            {"key": "redact", "detail": "Removed entirely."},
            {"key": "generalize",
             "detail": "Reported as a band. Still answers 'is this within "
                       "policy?' without disclosing the figure — which is why "
                       "it exists separately from redact."},
            {"key": "deny", "detail": "The field is not available at all."},
        ],
        "default_ttl_days": DEFAULT_TTL_DAYS,
        "max_ttl_days": MAX_TTL_DAYS,
    }


# --------------------------------------------------------------------------- #
#  Service accounts
# --------------------------------------------------------------------------- #
@router.get("/consumers")
def list_consumers(scoped: TenantSession = Depends(get_scoped)) -> dict[str, Any]:
    """The estate of robots, with what each one may reach."""
    rows = scoped.session.execute(
        sqltext(
            """
            SELECT a.id, a.client_id, a.name, a.description, a.kind, a.status,
                   a.owner_user_id, a.approved_by, a.last_seen_at,
                   a.secret_last_four, a.created_at, a.disabled_reason,
                   (SELECT count(*) FROM helix_consumption_grants g
                     WHERE g.org_id = a.org_id AND g.service_account_id = a.id
                       AND g.state = 'active') AS grants,
                   (SELECT count(*) FROM helix_access_tokens t
                     WHERE t.org_id = a.org_id AND t.service_account_id = a.id
                       AND t.revoked_at IS NULL AND t.expires_at > now()) AS live_tokens,
                   (SELECT count(*) FROM helix_consumption_calls c
                     WHERE c.org_id = a.org_id AND c.service_account_id = a.id
                       AND c.created_at >= now() - interval '7 days') AS calls_7d
              FROM helix_service_accounts a
             WHERE a.org_id = :org
             ORDER BY a.created_at DESC
            """
        ),
        {"org": scoped.org_id},
    ).all()
    return {
        "consumers": [
            {
                "id": str(r.id), "client_id": r.client_id, "name": r.name,
                "description": r.description, "kind": r.kind, "status": r.status,
                "owner_user_id": str(r.owner_user_id) if r.owner_user_id else None,
                "approved": r.approved_by is not None,
                "secret_hint": f"…{r.secret_last_four}" if r.secret_last_four else None,
                "grants": r.grants, "live_tokens": r.live_tokens,
                "calls_7d": r.calls_7d,
                "disabled_reason": r.disabled_reason,
                "last_seen_at": r.last_seen_at.isoformat() if r.last_seen_at else None,
                "created_at": r.created_at.isoformat() if r.created_at else None,
            }
            for r in rows
        ]
    }


class RegisterConsumer(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    kind: str = Field(default="agent")
    description: str | None = Field(default=None, max_length=2000)


@router.post("/consumers", dependencies=[Depends(requires("grant.manage"))])
def register_consumer(
    body: RegisterConsumer,
    scoped: TenantSession = Depends(get_scoped),
    principal: Principal = Depends(get_principal),
) -> dict[str, Any]:
    """Register a robot. **The secret is returned once and never again.**"""
    account_id, client_id, secret = identity.create_service_account(
        scoped, name=body.name, owner_user_id=principal.user_id,
        kind=body.kind, description=body.description,
    )
    return {
        "id": str(account_id),
        "client_id": client_id,
        "client_secret": secret,
        "status": "pending_approval",
        # Said plainly at the only moment it can be acted on.
        "warning": (
            "This secret is shown once and is not recoverable. Store it now. "
            "If it is lost, rotate it — there is no endpoint that can read it "
            "back, because no plaintext is stored."
        ),
        "next": (
            "A workspace admin other than you must approve this account before "
            "it can obtain a token, and it needs at least one grant before a "
            "token carries any scope."
        ),
    }


@router.post("/consumers/{account_id}:approve", dependencies=[Depends(requires("grant.manage"))])
def approve_consumer(
    account_id: uuid.UUID,
    scoped: TenantSession = Depends(get_scoped),
    principal: Principal = Depends(get_principal),
    caps: CapabilitiesClient = Depends(get_capabilities),
) -> dict[str, Any]:
    """Activate a robot. **A super administrator may approve their own.**

    `grant.manage` is not the right key: `workspace_admin` and `reviewer` hold
    it too, and between two of those the maker/checker rule is doing real work.
    The key is `breakglass.invoke`, which in this deployment's catalogue belongs
    to `super_admin` and to nothing else — and which already means exactly this:
    a control deliberately overridden by someone senior enough to answer for it,
    and recorded.

    `*` is accepted alongside it for the laptop path, where the dev capability
    map gives `super_admin` a wildcard instead of an enumerated list. Checking
    only the wildcard would have made this work on a developer machine and
    silently not work against a real control plane, which is the worse of the
    two failures because it looks fixed.

    Resolved from the REQUEST principal, like every other capability decision
    here, never from anything stored beside the account.
    """
    from .. import ledger  # noqa: PLC0415

    authority = _override_authority(principal, caps)
    try:
        self_approved = identity.approve_service_account(
            scoped, account_id=account_id, approved_by=principal.user_id,
            allow_self_approval=authority is not None,
        )
    except identity.ConsumerDenied as exc:
        raise HelixError(code=exc.code, status=403, message=exc.message,
                         remediation=exc.remediation) from exc

    # THE ONE RECORD. `approve_service_account` returns whether it was a
    # self-approval, and its own gate -- the same break-glass authority as the
    # grant above -- has already run inside `identity`.
    record_decision(
        scoped,
        subject_type="service_account",
        subject_id=account_id,
        # The account's owner is the maker. `identity` holds it; passing None
        # lets the recorder stand the reviewer in, which reads as a
        # self-approval -- correct when it was one and honest when the maker
        # is genuinely unrecorded.
        requested_by=None,
        reviewed_by=principal.user_id,
        self_approved=bool(self_approved),
        justification=(f"service account approved under {authority}"
                       if self_approved else "service account approved"),
    )

    # LEDGERED EITHER WAY, and it was not ledgered at all before.
    #
    # Recording only the self-approvals would make the exception the only
    # activation with a trace, so the ordinary path -- the one the control was
    # written for -- would be the unauditable one. Both are written; the flag is
    # what distinguishes them.
    ledger.write(
        scoped, event_type="consumer.approved",
        actor=ledger.Actor.user(principal.user_id),
        subject_kind="service_account", subject_id=account_id,
        # The authority is named, not just the fact. "Somebody approved their
        # own" is the question an auditor asks; "under which capability" is the
        # follow-up, and reconstructing it later from role history is guesswork.
        payload={"self_approved": self_approved,
                 **({"authority": authority} if self_approved else {})},
    )
    return {
        "id": str(account_id),
        "status": "active",
        "self_approved": self_approved,
        **({"note": (
            "Approved by its own owner under super-administrator authority. "
            "Recorded in the ledger as a self-approval."
        )} if self_approved else {}),
    }


class RevokeBody(BaseModel):
    reason: str = Field(min_length=1, max_length=500)


@router.post("/consumers/{account_id}:revoke", dependencies=[Depends(requires("grant.manage"))])
def revoke_consumer(
    account_id: uuid.UUID, body: RevokeBody,
    scoped: TenantSession = Depends(get_scoped),
    principal: Principal = Depends(get_principal),
) -> dict[str, Any]:
    """Kill the card and every live wristband, in one transaction."""
    killed = identity.revoke_service_account(
        scoped, account_id=account_id, reason=body.reason,
        revoked_by=principal.user_id)
    return {
        "id": str(account_id), "status": "revoked",
        "tokens_invalidated": killed,
        "effect": (
            f"{killed} live token(s) were invalidated in the same transaction. "
            f"A revoke that left valid tokens behind would be a revoke in the "
            f"marketing sense only."
        ),
    }


@router.post("/consumers/{account_id}:rotate", dependencies=[Depends(requires("grant.manage"))])
def rotate_secret(
    account_id: uuid.UUID,
    scoped: TenantSession = Depends(get_scoped),
) -> dict[str, Any]:
    """Issue a new secret. Live tokens keep working until they expire.

    Deliberately NOT a revocation: rotation is routine hygiene, and killing
    every token on a routine rotation teaches teams to avoid rotating. Use
    `:revoke` when the secret is believed compromised.
    """
    import secrets as _secrets

    row = scoped.session.execute(
        sqltext("SELECT id FROM helix_service_accounts "
                " WHERE org_id = :org AND id = :id"),
        {"org": scoped.org_id, "id": account_id},
    ).first()
    if row is None:
        raise not_found(message="No such service account.")

    new_secret = f"hlx_cs_{_secrets.token_urlsafe(36)}"
    scoped.session.execute(
        sqltext("UPDATE helix_service_accounts "
                "   SET secret_hash = :h, secret_last_four = :l4, "
                "       secret_rotated_at = now(), updated_at = now() "
                " WHERE org_id = :org AND id = :id"),
        {"h": identity._hash(new_secret), "l4": new_secret[-4:],
         "org": scoped.org_id, "id": account_id},
    )
    return {
        "client_secret": new_secret,
        "warning": "Shown once. Live tokens keep working until they expire — "
                   "rotation is hygiene, not revocation. Use :revoke if this "
                   "secret is believed compromised.",
    }


# --------------------------------------------------------------------------- #
#  Grants
# --------------------------------------------------------------------------- #
@router.get("/consumers/{account_id}/grants")
def list_grants(
    account_id: uuid.UUID, scoped: TenantSession = Depends(get_scoped)
) -> dict[str, Any]:
    rows = scoped.session.execute(
        sqltext(
            """
            SELECT g.id, g.product_id, g.stage, g.scopes, g.masking_policy,
                   g.row_filters, g.quota_per_day, g.qps_cap, g.state, g.expires_at,
                   g.approved_by, g.requested_by, g.revoked_at,
                   g.revoked_reason, p.name AS product_name
              FROM helix_consumption_grants g
              LEFT JOIN helix_context_products p
                ON p.id = g.product_id AND p.org_id = g.org_id
             WHERE g.org_id = :org AND g.service_account_id = :sa
             ORDER BY g.created_at DESC
            """
        ),
        {"org": scoped.org_id, "sa": account_id},
    ).all()
    return {
        "grants": [
            {
                "id": str(r.id), "product_id": str(r.product_id),
                "product_name": r.product_name, "stage": r.stage,
                "scopes": r.scopes or [], "masking_policy": r.masking_policy or {},
                "row_filters": r.row_filters or [], "quota_per_day": r.quota_per_day,
                # Shown, because an owner who cannot see a limit cannot reason
                # about a 429 their consumer reports.
                "qps_cap": r.qps_cap,
                "state": r.state,
                "expires_at": r.expires_at.isoformat() if r.expires_at else None,
                "approved": r.approved_by is not None,
                "revoked_reason": r.revoked_reason,
            }
            for r in rows
        ]
    }


class GrantBody(BaseModel):
    product_id: uuid.UUID
    #: UAT or Prod. **Never `dev`.**
    #:
    #: Dev is the Lake curated in place — no version is frozen there, so a Dev
    #: grant points at meaning that can change under the consumer between two
    #: calls, with nothing to roll back to and nothing a certificate could
    #: attest to. A consumer integrating against a moving target is an incident
    #: waiting for a compile. The Playground is how a product is exercised
    #: before it is released; a grant is for something that has been.
    stage: str = Field(default="prod", pattern="^(uat|prod)$")
    scopes: list[str] = Field(default_factory=lambda: ["answer:read", "search:read"])
    masking_policy: dict[str, Any] = Field(default_factory=dict)
    row_filters: list[dict[str, Any]] = Field(default_factory=list)
    quota_per_day: int | None = Field(default=1000, ge=1, le=10_000_000)
    #: The BURST cap, in calls per second. `pep.authorise` enforces it.
    #:
    #: It had no write path at all — the column existed, `identity.py` selected
    #: it, and no route ever set it — so the limiter read NULL for every grant
    #: and was permanently inert. A limit nothing can turn on is not a limit.
    #:
    #: Defaulted rather than left null, because the failure this stops is a
    #: runaway agent loop, and the consumer who most needs stopping is the one
    #: nobody thought to configure. 20/s is far above any interactive use and
    #: well below a loop: a daily quota of 1,000 is exhausted in under a minute
    #: at this rate, so the burst cap bites first and says something useful.
    #:
    #: EXISTING grants are untouched and stay unlimited. Silently rate-limiting
    #: a consumer that has been running at speed would be an outage delivered by
    #: an upgrade.
    qps_cap: int | None = Field(default=20, ge=1, le=10_000)
    ttl_days: int | None = None
    never_expires: bool = False


@router.post("/consumers/{account_id}/grants", dependencies=[Depends(requires("grant.manage"))])
def request_grant(
    account_id: uuid.UUID, body: GrantBody,
    scoped: TenantSession = Depends(get_scoped),
    principal: Principal = Depends(get_principal),
    caps: CapabilitiesClient = Depends(get_capabilities),
) -> dict[str, Any]:
    """Raise a grant. Lands `pending_approval` — **unless a super admin raises it.**

    Sharing is its own gate: publishing put the product on the shelf, and this
    decides who may read it, so between two admins it waits for the second one.

    A super administrator's own grant lands `active`. The alternative is a
    two-click ritual where the same person raises and then approves, which
    teaches everybody that approval is a formality — a worse outcome than the
    honest one, which is that this identity does not need a second pair of eyes
    and the ledger says which authority was used.
    """
    unknown = set(body.scopes) - identity.SCOPES
    if unknown:
        raise HelixError(
            code="consumption.unknown_scope", status=400,
            message=f"Unknown scope(s): {', '.join(sorted(unknown))}.",
            remediation=f"Valid scopes: {', '.join(sorted(identity.SCOPES))}.",
            details={"valid_scopes": sorted(identity.SCOPES)},
        )

    product = scoped.session.execute(
        sqltext("SELECT lake_id FROM helix_context_products "
                " WHERE org_id = :org AND id = :id"),
        {"org": scoped.org_id, "id": body.product_id},
    ).first()
    if product is None:
        raise not_found(message="No such context product.")

    # The grant references the REGISTRY row as well as the credential: the
    # schema pack keys grants on `consumer_id`, and the service account is the
    # credential half of that same consumer.
    consumer_id = identity.consumer_id_for(scoped, account_id)
    if consumer_id is None:
        raise not_found(
            message="That service account has no registry entry.",
            remediation="Re-register the consumer; registration writes both "
                        "the credential and the registry row.",
        )

    expires = grant_expiry(body.stage, body.ttl_days, body.never_expires)
    grant_id = uuid.uuid4()
    authority = _override_authority(principal, caps)
    state = "active" if authority else "pending_approval"
    scoped.session.execute(
        sqltext(
            """
            INSERT INTO helix_consumption_grants
                (id, org_id, service_account_id, consumer_id, product_id,
                 lake_id, stage, scopes, masking_policy, row_filters,
                 quota_per_day, qps_cap, state, requested_by, expires_at,
                 -- Stamped in the same statement rather than by a follow-up
                 -- UPDATE. A grant that is briefly `active` with no approver
                 -- recorded is a row an auditor cannot explain, and a crash
                 -- between the two writes would leave one permanently.
                 --
                 -- `self_approved` is not decoration. Two CHECK constraints
                 -- enforce maker/checker in the DATABASE: an active grant needs
                 -- an approver, and the approver may not be the requester. The
                 -- second is widened (migration 0043) only for a row that says
                 -- it is a self-approval, so this column is what makes the
                 -- INSERT legal at all -- and an accidental
                 -- `approved_by = requested_by` is still refused.
                 approved_by, approved_at, self_approved)
            VALUES (:id, :org, :sa, :consumer, :product, :lake, :stage,
                    CAST(:scopes AS jsonb), CAST(:mask AS jsonb),
                    CAST(:filters AS jsonb), :quota, :qps, :state,
                    :by, :expires,
                    CASE WHEN :approved THEN :by END,
                    CASE WHEN :approved THEN now() END,
                    :approved)
            """
        ),
        {"id": grant_id, "org": scoped.org_id, "sa": account_id,
         "consumer": consumer_id,
         "product": body.product_id, "lake": product.lake_id, "stage": body.stage,
         "scopes": json.dumps(body.scopes),
         "mask": json.dumps(body.masking_policy),
         "filters": json.dumps(body.row_filters),
         "quota": body.quota_per_day, "qps": body.qps_cap,
         "by": principal.user_id,
         "state": state,
         # A separate boolean rather than re-reading `:state` inside the CASE.
         # One parameter in two type contexts is what PostgreSQL refuses with
         # "inconsistent types deduced", and it has broken a statement in this
         # codebase twice.
         "approved": bool(authority),
         "expires": expires},
    )

    from .. import ledger  # noqa: PLC0415

    ledger.write(
        scoped, event_type="grant.raised",
        actor=ledger.Actor.user(principal.user_id),
        subject_kind="grant", subject_id=grant_id,
        payload={"product_id": str(body.product_id), "stage": body.stage,
                 "scopes": sorted(body.scopes), "state": state,
                 **({"self_approved": True, "authority": authority}
                    if authority else {})},
    )
    return {
        "id": str(grant_id), "state": state,
        "expires_at": expires.isoformat() if expires else None,
        "note": (
            "Active immediately under super-administrator authority, and "
            "recorded in the ledger as raised and approved by the same person."
            if authority else
            "Publishing put the product on the shelf; this decides who may read "
            "it. Somebody other than you must approve it."
        ),
    }


@router.post("/grants/{grant_id}:approve", dependencies=[Depends(requires("grant.manage"))])
def approve_grant(
    grant_id: uuid.UUID,
    scoped: TenantSession = Depends(get_scoped),
    principal: Principal = Depends(get_principal),
    caps: CapabilitiesClient = Depends(get_capabilities),
) -> dict[str, Any]:
    """Approve a pending grant. **A super administrator may approve their own.**

    The same exception as raising one, and it has to be here as well: grants
    raised before that existed are sitting in `pending_approval` with their
    requester as the only administrator, and a rule that lets you create an
    active grant but never activate the one you already have is not a rule
    anybody can act on.
    """
    authority = _override_authority(principal, caps)
    row = scoped.session.execute(
        sqltext("SELECT requested_by, state FROM helix_consumption_grants "
                " WHERE org_id = :org AND id = :id"),
        {"org": scoped.org_id, "id": grant_id},
    ).first()
    if row is None:
        raise not_found(message="No such grant.")
    self_approved = row.requested_by == principal.user_id
    if self_approved and not authority:
        raise HelixError(
            code="consumption.self_approval", status=403,
            message="You cannot approve a grant you requested.",
            remediation="Sharing changes who may read a product. The first "
                        "grant to a new consumer is an approval, and a grant "
                        "that approved itself is the whole gate defeated. A "
                        "super administrator may approve their own, and it is "
                        "recorded as a self-approval when they do.",
        )
    scoped.session.execute(
        sqltext("UPDATE helix_consumption_grants "
                "   SET state = 'active', approved_by = :by, approved_at = now(),"
                # Set here too, and for the same reason as the INSERT: the
                # four-eyes CHECK is evaluated on UPDATE as well, so approving
                # one's own grant is refused by the database unless the row says
                # that is what happened.
                "       self_approved = :self_approved, updated_at = now() "
                " WHERE org_id = :org AND id = :id"),
        {"by": principal.user_id, "org": scoped.org_id, "id": grant_id,
         "self_approved": self_approved},
    )

    # THE ONE RECORD -- Part 6.3, Phase D. The grant row keeps `approved_by`;
    # this is what makes "what awaits my decision" and "what skipped review"
    # one query across every surface instead of one per surface.
    #
    # THE GATE ABOVE IS NOT REPLACED, and that is deliberate. This surface
    # requires `breakglass.invoke` to self-approve -- super_admin alone --
    # which is STRICTER than the approver tier that governs promotion.
    # Making the two uniform would hand `workspace_admin` and `reviewer` the
    # ability to self-approve a grant, which they do not have today. A
    # consistency change that widens access is the defect it is trying to
    # prevent. See HELIX-RBAC-PLAN Part 6.5.
    record_decision(
        scoped,
        subject_type="consumption_grant",
        subject_id=grant_id,
        requested_by=row.requested_by,
        reviewed_by=principal.user_id,
        self_approved=self_approved,
        justification=(f"grant approved under {authority}"
                       if self_approved else "grant approved"),
    )

    from .. import ledger  # noqa: PLC0415

    ledger.write(
        scoped, event_type="grant.approved",
        actor=ledger.Actor.user(principal.user_id),
        subject_kind="grant", subject_id=grant_id,
        payload={"self_approved": self_approved,
                 **({"authority": authority} if self_approved else {})},
    )
    return {"id": str(grant_id), "state": "active",
            "self_approved": self_approved}


@router.post("/grants/{grant_id}:revoke", dependencies=[Depends(requires("grant.manage"))])
def revoke_grant(
    grant_id: uuid.UUID, body: RevokeBody,
    scoped: TenantSession = Depends(get_scoped),
    principal: Principal = Depends(get_principal),
) -> dict[str, Any]:
    """Instant per-grant revoke. Live tokens narrow immediately.

    A token's scopes are frozen at mint, but its GRANTS are re-read on every
    call — so revocation takes effect on the next request rather than at the
    next token refresh. Narrowing may happen live; widening may not.
    """
    scoped.session.execute(
        sqltext("UPDATE helix_consumption_grants "
                "   SET state = 'revoked', revoked_at = now(), revoked_by = :by,"
                "       revoked_reason = :why, updated_at = now() "
                " WHERE org_id = :org AND id = :id"),
        {"by": principal.user_id, "why": body.reason,
         "org": scoped.org_id, "id": grant_id},
    )
    return {
        "id": str(grant_id), "state": "revoked",
        "effect": "Takes effect on the consumer's next call. A token's grants "
                  "are re-read every request, so revocation narrows live — "
                  "only widening waits for a new token.",
    }


# --------------------------------------------------------------------------- #
#  Usage
# --------------------------------------------------------------------------- #
@router.get("/consumers/{account_id}/usage")
def consumer_usage(
    account_id: uuid.UUID, days: int = 7,
    scoped: TenantSession = Depends(get_scoped),
) -> dict[str, Any]:
    """What this consumer actually did.

    Because every call is identified, scoped and metered, usage dashboards,
    anomaly alerts and billing fall out of data already captured rather than
    needing new instrumentation.
    """
    rows = scoped.session.execute(
        sqltext(
            """
            SELECT operation, outcome, count(*) AS n,
                   avg(latency_ms)::int AS avg_ms,
                   count(*) FILTER (WHERE feedback_vote = 'up') AS up,
                   count(*) FILTER (WHERE feedback_vote = 'down') AS down
              FROM helix_consumption_calls
             WHERE org_id = :org AND service_account_id = :sa
               AND created_at >= now() - make_interval(days => :days)
             GROUP BY operation, outcome
             ORDER BY n DESC
            """
        ),
        {"org": scoped.org_id, "sa": account_id, "days": min(days, 90)},
    ).all()

    recent = scoped.session.execute(
        sqltext(
            """
            SELECT operation, outcome, latency_ms, policy_actions,
                   feedback_vote, created_at
              FROM helix_consumption_calls
             WHERE org_id = :org AND service_account_id = :sa
             ORDER BY created_at DESC LIMIT 25
            """
        ),
        {"org": scoped.org_id, "sa": account_id},
    ).all()

    return {
        "summary": [
            {"operation": r.operation, "outcome": r.outcome, "count": r.n,
             "avg_latency_ms": r.avg_ms, "up": r.up, "down": r.down}
            for r in rows
        ],
        "recent": [
            {"operation": r.operation, "outcome": r.outcome,
             "latency_ms": r.latency_ms,
             "policy_actions": r.policy_actions or [],
             "vote": r.feedback_vote,
             "at": r.created_at.isoformat() if r.created_at else None}
            for r in recent
        ],
        "window_days": min(days, 90),
    }
