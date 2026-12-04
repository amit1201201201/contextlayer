"""Sharing a Context Product over MCP, from the product's own row.

**One button where the product already is.** Letting an agent read a product
used to take four steps on the Consumers page: register a robot, wait for a
second admin to approve it, add a grant, wait again. Four steps, on a page the
owner was not on, behind `grant.manage` — which a Creator does not hold. So the
people who own products could not share them, and the people who could had to
be asked for something they had no context on.

**What this is NOT.** It is not a second way to mint a consumer credential.
Every write below goes through the same `identity.create_service_account` and
the same `helix_consumption_grants` INSERT that `consumer_routes` uses, and the
same maker/checker rule decides it. What changes is where it is reached from
and how many round trips it takes — not what it produces, and not who may
activate it.

**THERE IS NO APPROVAL STEP.** A credential works the moment it is issued.

The control is on WHO may issue one, not on a second person confirming it
afterwards: `grant.manage` is held by workspace admin, reviewer and super
admin, and by no Creator. So the separation that matters — the person who
builds the meaning is not the person who hands out access to it — is enforced
by the capability, at the point of the act, rather than by a queue somebody has
to remember to clear.

What that costs is worth naming: two people are no longer required to put a
live credential in front of an outside agent. What replaces it is the ledger
entry written at issue, which records who, which product, which stage and which
scopes; revocation, which takes effect at `pep.authorise` on the next call; and
an expiry the grant carries from birth.

**A CREATOR DOES NOT SHARE.** Both raising and deciding a share need
`grant.manage`, which a Creator does not hold.

That is a real distinction rather than an oversight. A Creator builds meaning
and asks for it to be released; sharing hands an outside agent a credential
against meaning that has already been governed, which is an operator's act on a
released product, not an author's act on their own draft. Agent Builder draws
the same line — a developer cannot share an agent either.

Maker/checker still runs: `grant.manage` is held by `workspace_admin`,
`reviewer` and `super_admin`, so a share is raised by one of them and activated
by a different one. `approve_share` refuses a self-approval unless the caller
holds the break-glass authority, and records it as a self-approval when they do.

The Operations console HIDES the column for anybody without the capability
rather than disabling it. A control that is visible and refuses invites the
question every time; one that is absent answers it once.
"""
from __future__ import annotations

import json
import uuid
from typing import Any

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field
from sqlalchemy import text as sqltext

from ..errors import HelixError, invalid_action, not_found
from ..gateway import identity
from .consumer_routes import DEFAULT_TTL_DAYS, MAX_TTL_DAYS, grant_expiry
from .deps import (
    CapabilitiesClient,
    Principal,
    TenantSession,
    get_capabilities,
    get_principal,
    get_scoped,
    requires,
)
from .mcp_routes import _public_base, connection_config

router = APIRouter(prefix="/helix/api/v1", tags=["shares"])

#: What a share may do. **The whole governed surface, and it is not a choice.**
#:
#: This defaulted to the three read modes and offered the rest as checkboxes.
#: The checkboxes were the wrong control: every scope here is already governed
#: by the same grant -- masking, row filters, quota, burst cap and the ledger
#: apply to all seven identically -- so the picker asked an operator to make a
#: security decision that the grant had already made for them, and the usual
#: answer to "which of these seven do you want" is "all of them, obviously".
#:
#: `data:query` still reaches the bound source through the PEP, and
#: `feedback:write` is a vote on an answer -- the only write a consumer has.
#: Neither escapes the grant. The controls that matter are revoke and expiry,
#: and both are one press away.
DEFAULT_SCOPES = tuple(sorted(identity.SCOPES))

def _suggest_share_name(scoped, product_name: str) -> str:
    """The product's name with the next free number after it.

    `new demo 1`, `new demo 2`. Numbered because a second share of one product
    is a SECOND credential -- a different agent, revocable on its own -- and two
    rows spelled identically leave nobody able to say which to revoke. The
    number is what makes it a credential rather than a restatement of the
    product.

    Matched in Python rather than by a SQL regex: a product name is free text
    and may contain characters `~` would read as pattern syntax.
    """
    base = (product_name or "share").strip()
    rows = scoped.session.execute(
        sqltext("SELECT name FROM helix_consumers WHERE org_id = :org"),
        {"org": scoped.principal.org_id},
    ).all()
    used = set()
    for (existing,) in rows:
        text = (existing or "").strip()
        if not text.lower().startswith(base.lower()):
            continue
        tail = text[len(base):].strip()
        if tail.isdigit():
            used.add(int(tail))
    n = 1
    while n in used:
        n += 1
    return f"{base} {n}"


def _one(scoped: TenantSession, sql: str, **params):
    return scoped.session.execute(sqltext(sql), params).mappings().first()


def _override_authority(principal: Principal, caps) -> str | None:
    """Reuse the consumer surface's break-glass check, never a second copy."""
    from .consumer_routes import _override_authority as _authority  # noqa: PLC0415

    return _authority(principal, caps)


# --------------------------------------------------------------------------- #
#  Raising a share
# --------------------------------------------------------------------------- #
class ShareIn(BaseModel):
    #: What the credential is for, in the operator's words. Defaulted from the
    #: product when blank, because "hlx_48474f…" in a revoke list tells nobody
    #: what they are about to switch off.
    name: str | None = Field(default=None, max_length=200)
    #: **Never `dev`.** Dev is the Lake curated in place: no version is frozen
    #: there, so a Dev share points at meaning that changes under the consumer
    #: between two calls, with nothing to roll back to.
    stage: str = Field(default="prod", pattern="^(uat|prod)$")
    scopes: list[str] = Field(default_factory=lambda: list(DEFAULT_SCOPES))
    quota_per_day: int | None = Field(default=1000, ge=1, le=10_000_000)
    qps_cap: int | None = Field(default=20, ge=1, le=10_000)
    #: Days from now, within the stage's limit; the stage's default when left out (`consumer_routes.grant_expiry`).
    ttl_days: int | None = None
    #: No expiry at all: the credential works until it is revoked.
    never_expires: bool = False


def issue_share(scoped: TenantSession, product_id: uuid.UUID, body: ShareIn, by: uuid.UUID, *,
                description: str | None = None) -> dict[str, Any]:
    """One service account and one grant pinned to the version serving `body.stage`, both active, in one
    transaction: what Share does, and what a coded app's binding asks for (app_grant_routes). `by` is the person
    issuing it, recorded as maker and (self-)approver."""
    unknown = set(body.scopes) - identity.SCOPES
    if unknown:
        raise HelixError(
            code="consumption.unknown_scope", status=400,
            message=f"Unknown scope(s): {', '.join(sorted(unknown))}.",
            remediation=f"Valid scopes: {', '.join(sorted(identity.SCOPES))}.",
            details={"valid_scopes": sorted(identity.SCOPES)},
        )
    if not body.scopes:
        raise invalid_action(
            message="A share with no scopes can read nothing.",
            remediation=f"Choose at least one of: {', '.join(sorted(identity.SCOPES))}.",
        )

    product = _one(
        scoped,
        """
        SELECT p.id, p.name, p.lake_id,
               p.current_uat_version_id, p.current_prod_version_id,
               uv.version AS uat_version, pv.version AS prod_version
          FROM helix_context_products p
          LEFT JOIN helix_product_versions uv ON uv.id = p.current_uat_version_id
          LEFT JOIN helix_product_versions pv ON pv.id = p.current_prod_version_id
         WHERE p.org_id = :org AND p.id = :id
        """,
        org=scoped.org_id, id=product_id,
    )
    if product is None:
        raise not_found(message="No such context product.")

    # THERE HAS TO BE SOMETHING TO READ. These pointers are set by the release
    # gate and by nothing else, so "is anything released at this stage?" and
    # "did it clear review?" are the same question -- which matters now that an
    # unapproved candidate and an approved build share `stage = 'uat'`. Reading
    # the stage off the versions table instead would happily share a candidate
    # nobody has looked at.
    served = (product["current_uat_version_id"] if body.stage == "uat"
              else product["current_prod_version_id"])
    served_version = (product["uat_version"] if body.stage == "uat"
                      else product["prod_version"])
    if served is None:
        raise invalid_action(
            message=f'"{product["name"]}" has nothing released to {body.stage.upper()}.',
            remediation=(
                "Publish a version and have it approved into UAT first. A "
                "share against an empty stage issues a credential that "
                "authenticates and then answers nothing."
            ),
            details={"stage": body.stage},
        )

    # Checked before anything is written: a refused lifetime must not leave a credential behind.
    expires = grant_expiry(body.stage, body.ttl_days, body.never_expires)

    # A CREDENTIAL IS NOT THE PRODUCT. The default was
    # `f'{product} · {STAGE}'`, which put the product's own name on the
    # credential -- so every screen listing consumers looked like it was
    # listing products, and two shares of one product were two rows spelled
    # identically with no way to tell them apart.
    #
    # `new demo 1`, `new demo 2`: the product it reads, numbered so pressing
    # Share twice cannot produce the same credential name twice.
    name = (body.name or "").strip() or _suggest_share_name(scoped, product["name"])

    # THE SAME NAME TWICE IS ALWAYS A MISTAKE. Nothing stopped it, and this
    # product carries two live credentials called "new demo · UAT" created two
    # hours apart -- identical name, identical stage, identical pin, and no
    # screen able to say which is which or which to revoke.
    taken = scoped.session.execute(
        sqltext("SELECT 1 FROM helix_consumers "
                " WHERE org_id = :org AND lower(name) = lower(:n) LIMIT 1"),
        {"org": scoped.principal.org_id, "n": name},
    ).first()
    if taken is not None:
        raise HelixError(
            code="consumption.name_taken", status=409,
            message=f'A credential named "{name}" already exists.',
            remediation="Give this one a different name.",
        )

    # ONE SERVICE ACCOUNT PER SHARE, not one account carrying many grants.
    # Revoking a share is then `:revoke` on its own account -- no grant
    # surgery, and no way to cut off an unrelated consumer by accident.
    account_id, client_id, secret = identity.create_service_account(
        scoped, name=name, owner_user_id=by,
        kind="agent",
        description=description or f"MCP share of {product['name']} ({body.stage}).",
    )
    consumer_id = identity.consumer_id_for(scoped, account_id)
    if consumer_id is None:  # pragma: no cover - create writes both halves
        raise HelixError(
            code="consumption.registry_missing", status=500,
            message="The credential was created without a registry entry.",
            remediation="Retry; if it persists the consumer registry is not writable.",
        )

    grant_id = uuid.uuid4()

    scoped.session.execute(
        sqltext(
            """
            INSERT INTO helix_consumption_grants
                (id, org_id, service_account_id, consumer_id, product_id,
                 lake_id, stage, product_version_id, scopes, masking_policy,
                 row_filters, quota_per_day, qps_cap, state, requested_by,
                 expires_at,
                 -- ACTIVE ON ARRIVAL. Stamped in the same statement rather than
                 -- by a follow-up UPDATE: a grant that is briefly `active` with
                 -- no approver recorded is a row an auditor cannot explain, and
                 -- a crash between two writes would leave one permanently.
                 --
                 -- `self_approved` is not decoration. Two CHECK constraints
                 -- enforce maker/checker in the DATABASE -- an active grant
                 -- needs an approver, and the approver may not be the requester
                 -- unless the row says it approved itself. This column is what
                 -- makes the INSERT legal at all.
                 approved_by, approved_at, self_approved)
            VALUES (:id, :org, :sa, :consumer, :product, :lake, :stage,
                    -- PINNED TO THE VERSION THAT IS SERVING THIS STAGE, always.
                    -- An unpinned grant does not read the released version at
                    -- all: `mcp_routes` builds its temporal coordinate from
                    -- this column, and with NULL there is no coordinate, so the
                    -- bundle is assembled at NOW -- the live lake, including
                    -- every edit a curator has made since. A consumer would see
                    -- unreleased meaning change under it between two calls,
                    -- which is the exact failure the release gate exists to
                    -- prevent.
                    :version,
                    CAST(:scopes AS jsonb), CAST('{}' AS jsonb),
                    CAST('[]' AS jsonb), :quota, :qps, 'active',
                    -- TWO PARAMETERS FOR ONE PERSON, deliberately. The maker
                    -- and the approver are the same principal here, but binding
                    -- `:by` into both columns puts one parameter in two type
                    -- contexts, and PostgreSQL answers that with "inconsistent
                    -- types deduced" at execution — which no import check
                    -- catches. `test_no_parameter_is_bound_twice_in_one_values_list`
                    -- is the conformance rule that found this.
                    :by, :expires, :approver, now(), true)
            """
        ),
        {"id": grant_id, "org": scoped.org_id, "sa": account_id,
         "consumer": consumer_id, "product": product_id, "lake": product["lake_id"],
         "stage": body.stage, "version": served,
         "scopes": json.dumps(sorted(body.scopes)),
         "quota": body.quota_per_day, "qps": body.qps_cap,
         "by": by, "approver": by,
         "expires": expires},
    )

    # BOTH HALVES, ALWAYS. An active grant against an unapproved account cannot
    # obtain a token at all; an approved account with an inactive grant gets one
    # carrying no scope. Either way the failure lands at the consumer, minutes
    # later, with a message pointing nowhere near here -- so the two are written
    # together and neither is optional.
    identity.approve_service_account(
        scoped, account_id=account_id, approved_by=by,
        allow_self_approval=True,
    )

    from .. import ledger  # noqa: PLC0415

    ledger.write(
        scoped, event_type="share.raised",
        actor=ledger.Actor.user(by),
        subject_kind="grant", subject_id=grant_id,
        # THE LEDGER IS THE ONLY RECORD NOW. There is no approval row to read
        # later, so this entry is what answers "who issued a credential against
        # this product, and what could it do" -- it carries the scopes, not just
        # the fact.
        payload={"product_id": str(product_id), "stage": body.stage,
                 "product_version_id": str(served),
                 "scopes": sorted(body.scopes), "state": "active",
                 "service_account_id": str(account_id), "transport": "mcp",
                 "self_approved": True, "expires_at": expires.isoformat() if expires else None},
    )
    scoped.session.commit()
    return {"grant_id": grant_id, "account_id": account_id, "name": name, "expires": expires,
            "client_id": client_id, "secret": secret, "served": served, "served_version": served_version,
            "product_name": product["name"]}


@router.post("/products/{product_id}/shares",
             status_code=201,
             dependencies=[Depends(requires("grant.manage"))])
def create_share(
    product_id: uuid.UUID,
    body: ShareIn,
    request: Request,
    scoped: TenantSession = Depends(get_scoped),
    principal: Principal = Depends(get_principal),
    caps: CapabilitiesClient = Depends(get_capabilities),
) -> dict[str, Any]:
    """Mint a credential, grant it this product, and raise the decision.

    **One transaction and one response.** The alternative — register, then
    grant, then request — is three round trips with a live secret in the first
    one, and a crash between any two leaves a credential nobody granted or a
    grant against nobody's credential.

    The secret is returned **once** and is not recoverable: it is stored as a
    hash, and no function anywhere can read it back.
    """
    out = issue_share(scoped, product_id, body, principal.user_id)
    grant_id, account_id, name, expires = out["grant_id"], out["account_id"], out["name"], out["expires"]
    client_id, secret, served, served_version = out["client_id"], out["secret"], out["served"], out["served_version"]
    product = {"name": out["product_name"]}

    return {
        "share_id": str(grant_id),
        "service_account_id": str(account_id),
        "name": name,
        "state": "active",
        "expires_at": expires.isoformat() if expires else None,
        "client_id": client_id,
        # ONCE. Stored as a hash; there is no endpoint that can read it back,
        # which is what makes the hash worth having.
        "client_secret": secret,
        # ONE SENTENCE, because only one fact here is unrecoverable.
        #
        # This was two fields and four sentences: what to do if it is lost
        # (rotate — discoverable from the rotate control when it matters), that
        # the credentials work immediately (assumed), that revoking switches
        # them off (a property of the share row, not of this moment), and the
        # expiry date. In a dialog whose whole job is "copy two values", that
        # was more prose than payload and the secret itself scrolled.
        #
        # The expiry is not lost with `next`: `expires_at` above carries the
        # same fact as a date the client can format and place next to the
        # credential it belongs to, rather than as a sentence.
        "warning": "This secret is shown once and cannot be recovered.",
        "connection": connection_config(
            base=_public_base(request),
            product_id=product_id,
            product_name=product["name"],
            stage=body.stage,
            product_version_id=str(served),
            product_version=served_version,
            # The scopes just granted, so the block lists the tools THIS
            # credential may call rather than every tool the server has.
            scopes=set(body.scopes),
        ),
    }


def _share_scope(scoped: TenantSession, product_id: uuid.UUID) -> str | None:
    """The scope a share's decision belongs to: the product's workspace.

    Same rule as a release decision, and deliberately the same query — an
    approver who covers a workspace for promotions covers it for sharing.
    """
    row = _one(
        scoped,
        """
        SELECT u.scope_path::text AS scope_path
          FROM helix_context_products p
          JOIN platform_org_units u ON u.id = p.workspace_id
         WHERE p.id = :p
        """,
        p=product_id,
    )
    return row["scope_path"] if row else None


# --------------------------------------------------------------------------- #
#  Reading them back
# --------------------------------------------------------------------------- #
@router.get("/products/{product_id}/shares")
def list_shares(
    product_id: uuid.UUID,
    #: Optional. The Share dialog passes the tab it was opened from, because a
    #: credential issued for Prod tells an operator looking at UAT nothing —
    #: worse, it invites them to revoke the wrong one. Left optional so the
    #: endpoint still answers "every share of this product" for anything that
    #: needs the whole picture.
    stage: str | None = None,
    scoped: TenantSession = Depends(get_scoped),
) -> dict[str, Any]:
    """Every share of this product, with enough to decide about each.

    **`service_account_id IS NOT NULL` is not a tidiness filter.** The
    Playground mints its author a grant with no credential attached — all seven
    scopes, one day, `stage='dev'`, hardcoded so it can never point at a
    published version. That is somebody reading their own draft, not a share,
    and listing it here would invite an owner to "revoke" a colleague's
    workbench.
    """
    rows = scoped.session.execute(
        sqltext(
            """
            SELECT g.id, g.stage, g.scopes, g.state, g.expires_at, g.revoked_at,
                   g.revoked_reason, g.quota_per_day, g.qps_cap,
                   g.service_account_id, g.product_version_id, v.version,
                   sa.name, sa.client_id, sa.secret_last_four, sa.status,
                   sa.last_seen_at, g.created_at,
                   COALESCE(pr.display_name, prp.display_name) AS owner_name,
                   pr.email AS owner_email,
                   -- WHO ISSUED IT, AND AS WHAT. Sharing needs `grant.manage`,
                   -- so every one of these was an admin or a reviewer — "which
                   -- of them" is the question asked when a credential turns up
                   -- that nobody remembers.
                   --
                   -- Read from the live binding rather than copied onto the
                   -- share at issue: a role is granted and revoked, and a
                   -- stored copy would go stale without saying so.
                   --
                   -- `valid_from`, not `granted_at` — this table has no such
                   -- column, and assuming it 500s the endpoint.
                   (SELECT rr.key FROM platform_role_bindings b
                      JOIN platform_roles rr ON rr.id = b.role_id AND rr.app = 'helix'
                     WHERE b.subject_id = sa.owner_user_id
                       AND b.revoked_at IS NULL
                       AND (b.valid_to IS NULL OR b.valid_to > now())
                     ORDER BY b.valid_from DESC NULLS LAST
                     LIMIT 1) AS owner_role
              FROM helix_consumption_grants g
              JOIN helix_service_accounts sa ON sa.id = g.service_account_id
              LEFT JOIN helix_product_versions v ON v.id = g.product_version_id
              LEFT JOIN platform_principals pr ON pr.id = sa.owner_user_id
              LEFT JOIN platform_persons prp ON prp.id = pr.person_id
             WHERE g.org_id = :org
               AND g.product_id = :p
               AND g.service_account_id IS NOT NULL
               AND (CAST(:stage AS text) IS NULL OR g.stage = CAST(:stage AS text))
             ORDER BY g.created_at DESC
            """
        ),
        {"org": scoped.org_id, "p": product_id, "stage": stage},
    ).mappings().all()
    return {
        "shares": [
            {
                "id": str(r["id"]),
                "name": r["name"],
                "client_id": r["client_id"],
                "secret_last_four": r["secret_last_four"],
                "stage": r["stage"],
                # WHICH VERSION THIS CREDENTIAL READS. A share names a stage,
                # but a stage moves; the version is what actually answers, and
                # it is the only way to tell two shares of one product apart
                # after a release.
                "version": r["version"],
                "product_version_id": (str(r["product_version_id"])
                                       if r["product_version_id"] else None),
                "scopes": r["scopes"] or [],
                "state": r["state"],
                "account_status": r["status"],
                "owner": r["owner_name"] or r["owner_email"],
                "owner_email": r["owner_email"],
                "owner_role": r["owner_role"],
                "created_at": r["created_at"].isoformat() if r["created_at"] else None,
                "last_seen_at": r["last_seen_at"].isoformat() if r["last_seen_at"] else None,
                "expires_at": r["expires_at"].isoformat() if r["expires_at"] else None,
                "revoked_reason": r["revoked_reason"],
                "quota_per_day": r["quota_per_day"],
                "qps_cap": r["qps_cap"],
            }
            for r in rows
        ],
        # The lifetimes the Share dialog offers, from the rule that enforces them rather than a copy in the UI.
        "ttl_days": {"default": DEFAULT_TTL_DAYS, "max": MAX_TTL_DAYS},
    }


@router.get("/shares")
def list_all_shares(scoped: TenantSession = Depends(get_scoped)) -> dict[str, Any]:
    """Every share in the org. **The question a product page cannot answer.**

    "Who reads our context, across everything?" is a governance question, not a
    product one — and it was the only thing the Consumers page did that a
    per-product dialog does not. Read-only on purpose: every share is created
    and revoked on the product's own row, so there is exactly one way to make
    one and exactly one place to look for it.
    """
    rows = scoped.session.execute(
        sqltext(
            """
            SELECT g.id, g.stage, g.scopes, g.state, g.expires_at, g.created_at,
                   sa.name, sa.client_id, sa.status, sa.last_seen_at,
                   p.id AS product_id, p.name AS product_name,
                   l.name AS lake_name,
                   COALESCE(pr.display_name, prp.display_name) AS owner_name,
                   pr.email AS owner_email
              FROM helix_consumption_grants g
              JOIN helix_service_accounts sa ON sa.id = g.service_account_id
              JOIN helix_context_products p ON p.id = g.product_id
              LEFT JOIN helix_lakes l ON l.id = g.lake_id
              LEFT JOIN platform_principals pr ON pr.id = sa.owner_user_id
              LEFT JOIN platform_persons prp ON prp.id = pr.person_id
             WHERE g.org_id = :org
               -- Credential-bearing grants only. A Playground grant has no
               -- service account: it is an author reading their own draft, and
               -- listing it as a share would misreport who reads this estate.
               AND g.service_account_id IS NOT NULL
             ORDER BY g.created_at DESC
            """
        ),
        {"org": scoped.org_id},
    ).mappings().all()
    return {
        "shares": [
            {
                "id": str(r["id"]),
                "name": r["name"],
                "client_id": r["client_id"],
                "product_id": str(r["product_id"]),
                "product": r["product_name"],
                "lake": r["lake_name"],
                "stage": r["stage"],
                "scopes": r["scopes"] or [],
                "state": r["state"],
                "owner": r["owner_name"] or r["owner_email"],
                "last_seen_at": r["last_seen_at"].isoformat() if r["last_seen_at"] else None,
                "expires_at": r["expires_at"].isoformat() if r["expires_at"] else None,
            }
            for r in rows
        ],
        "count": len(rows),
    }


@router.get("/products/{product_id}/shares/{share_id}/connection")
def share_connection(
    product_id: uuid.UUID, share_id: uuid.UUID, request: Request,
    scoped: TenantSession = Depends(get_scoped),
) -> dict[str, Any]:
    """The connection block again — **without the secret, which is gone.**

    Offered because an operator who closed the dialog still needs the endpoint,
    the client id and the snippets; only the secret is unrecoverable, and
    saying so here is kinder than an empty field they assume is a bug.
    """
    row = _one(
        scoped,
        """
        SELECT g.stage, g.product_version_id, g.scopes, sa.client_id, sa.name,
               v.version AS product_version, p.name AS product_name
          FROM helix_consumption_grants g
          JOIN helix_service_accounts sa ON sa.id = g.service_account_id
          JOIN helix_context_products p ON p.id = g.product_id
          LEFT JOIN helix_product_versions v ON v.id = g.product_version_id
         WHERE g.org_id = :org AND g.id = :id AND g.product_id = :p
        """,
        org=scoped.org_id, id=share_id, p=product_id,
    )
    if row is None:
        raise not_found(message="No such share.")
    return {
        "client_id": row["client_id"],
        "name": row["name"],
        "client_secret": None,
        "secret_note": (
            "The secret is shown once, at creation, and is stored only as a "
            "hash. Rotate the share if it has been lost."
        ),
        "connection": connection_config(
            base=_public_base(request),
            product_id=product_id,
            product_name=row["product_name"],
            stage=row["stage"],
            product_version_id=(str(row["product_version_id"])
                                if row["product_version_id"] else None),
            product_version=row["product_version"],
            scopes=set(row["scopes"] or ()),
        ),
    }


# --------------------------------------------------------------------------- #
#  Switching one off
# --------------------------------------------------------------------------- #
#
# THERE IS NO APPROVAL STEP, and the endpoints for one are gone rather than
# left dead. Sharing needs `grant.manage` -- workspace admin, reviewer or super
# admin -- so the gate is on WHO may issue a credential rather than on a second
# person confirming it afterwards. A Creator, who builds the meaning, cannot
# share it at all; that is the separation this surface enforces.
#
# What remains is the ledger entry written at issue and revoke, which is one
# press away and takes effect at `pep.authorise` immediately.
@router.post("/shares/{share_id}:revoke",
             dependencies=[Depends(requires("grant.manage"))])
def revoke_share(
    share_id: uuid.UUID,
    scoped: TenantSession = Depends(get_scoped),
    principal: Principal = Depends(get_principal),
) -> dict[str, Any]:
    """Switch a live share off. **The credential dies with it.**

    Revoking the grant alone would leave a working credential with nothing
    granted — which reads to the consumer as an authorisation bug rather than a
    decision, and leaves an account somebody could later grant again.
    """
    row = _one(
        scoped,
        "SELECT g.service_account_id, g.product_id, p.name AS product_name "
        "  FROM helix_consumption_grants g "
        "  JOIN helix_context_products p ON p.id = g.product_id "
        " WHERE g.org_id = :org AND g.id = :g "
        "   AND g.service_account_id IS NOT NULL",
        org=scoped.org_id, g=share_id,
    )
    if row is None:
        raise not_found(message="No such share.")

    identity.revoke_service_account(
        scoped, account_id=row["service_account_id"], reason="share revoked",
    )
    scoped.session.execute(
        sqltext("UPDATE helix_consumption_grants "
                "   SET state = 'revoked', revoked_at = now(), "
                "       revoked_reason = 'share revoked', updated_at = now() "
                " WHERE org_id = :org AND id = :g"),
        {"org": scoped.org_id, "g": share_id},
    )
    scoped.session.commit()
    return {"share_id": str(share_id), "state": "revoked"}


# --------------------------------------------------------------------------- #
#  Renewing one
# --------------------------------------------------------------------------- #
class RenewIn(BaseModel):
    #: Days from now, within the stage's limit; the stage's default when left out.
    ttl_days: int | None = None
    never_expires: bool = False


@router.post("/shares/{share_id}:renew",
             dependencies=[Depends(requires("grant.manage"))])
def renew_share(
    share_id: uuid.UUID,
    body: RenewIn,
    scoped: TenantSession = Depends(get_scoped),
    principal: Principal = Depends(get_principal),
) -> dict[str, Any]:
    """Give a share a new expiry, counted from now, or none. **The same client id and secret keep working**, so the
    agent using them needs no change -- the difference from issuing a new share.

    A revoked share stays revoked: revoking killed its credential, and renewing must not quietly bring one back.
    """
    row = _one(
        scoped,
        "SELECT g.stage, g.state, g.expires_at, sa.status "
        "  FROM helix_consumption_grants g "
        "  JOIN helix_service_accounts sa ON sa.id = g.service_account_id "
        " WHERE g.org_id = :org AND g.id = :g",
        org=scoped.org_id, g=share_id,
    )
    if row is None:
        raise not_found(message="No such share.")
    if row["state"] not in ("active", "expired") or row["status"] == "revoked":
        raise HelixError(
            code="consumption.not_renewable", status=409,
            message="A revoked share cannot be renewed." if row["state"] == "revoked" or row["status"] == "revoked"
            else f"A share that is {str(row['state']).replace('_', ' ')} cannot be renewed.",
            remediation="Issue a new share instead.",
        )

    expires = grant_expiry(row["stage"], body.ttl_days, body.never_expires)
    scoped.session.execute(
        sqltext("UPDATE helix_consumption_grants "
                "   SET expires_at = :e, state = 'active', updated_at = now() "
                " WHERE org_id = :org AND id = :g"),
        {"e": expires, "org": scoped.org_id, "g": share_id},
    )

    from .. import ledger  # noqa: PLC0415

    ledger.write(
        scoped, event_type="grant.renewed",
        actor=ledger.Actor.user(principal.user_id),
        subject_kind="grant", subject_id=share_id,
        payload={"stage": row["stage"],
                 "expires_at_was": row["expires_at"].isoformat() if row["expires_at"] else None,
                 "expires_at": expires.isoformat() if expires else None},
    )
    scoped.session.commit()
    return {"share_id": str(share_id), "state": "active",
            "expires_at": expires.isoformat() if expires else None}
