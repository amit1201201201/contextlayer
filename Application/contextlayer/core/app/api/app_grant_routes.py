"""Grants for coded apps, issued to Agent Fabric on an app's behalf (SDK plan, Phase 2; decided 2026-10-30).

A coded app that binds a context product needs what Share issues: one service account and one grant, pinned to the
version its stage serves. Share needs `grant.manage`, which the developer binding the app usually lacks, so Agent
Fabric asks here with its own service key (HELIX_APP_GRANT_SERVICE_KEY, from Key Vault). Helix still decides:

- **who:** the developer named as `acting_person_id` must have Helix access in the product's organisation, hold
  `lake.read`, and reach the product's workspace through their own scope paths;
- **what:** something must be released to the stage (`issue_share` refuses otherwise);
- **how long:** a revoke here suspends the account and every token it minted.

Agent Fabric keeps the secret in Key Vault and never hands it to the app; the app reaches the product through the
gateway. Approval is Agent Fabric's: none for UAT, the PROD promotion for PROD.
"""
from __future__ import annotations

import secrets
import uuid
from typing import Literal

from fastapi import APIRouter, Depends, Header
from pydantic import BaseModel, Field

from ..db.session import Principal, request_session
from ..errors import HelixError
from ..gateway import identity
from .deps import get_capabilities, helix_orgs_for
from .share_routes import ShareIn, _share_scope, issue_share

router = APIRouter(prefix="/helix/api/v1/app-grants", tags=["app grants"])


def _agent_fabric(x_service_key: str | None = Header(default=None, alias="X-Service-Key")) -> None:
    from ..config import get_settings

    expected = get_settings().app_grant_service_key
    if not expected:
        raise HelixError(code="auth.unconfigured", status=503, message="App grants are not configured here.",
                         remediation="Set HELIX_APP_GRANT_SERVICE_KEY (or its Key Vault secret name).")
    if not x_service_key or not secrets.compare_digest(x_service_key.encode(), expected.encode()):
        raise HelixError(code="auth.bad_service_key", status=401, message="X-Service-Key is missing or wrong.",
                         remediation="Only Agent Fabric calls this, with its own key.")


def _acting(org_id: uuid.UUID, person_id: uuid.UUID) -> Principal:
    """The developer as a Helix principal in this organisation, or a refusal."""
    org = next((o for o in helix_orgs_for(str(person_id)) if str(o.get("org_id")) == str(org_id)), None)
    if org is None:
        raise HelixError(code="consumption.not_visible", status=403,
                         message="The developer has no Context Helix access in this organisation.",
                         remediation="Ask an admin to give them a Helix role, or have someone who has one bind it.")
    return Principal(user_id=uuid.UUID(str(org["principal_id"])), org_id=org_id,
                     scope_paths=tuple(org.get("scope_paths") or ()), actor_kind="user")


READ_SCOPES = ("answer:read", "concept:read", "index:read", "search:read", "traverse:read")


class AppGrantIn(BaseModel):
    org_id: uuid.UUID
    product: str = Field(min_length=1, max_length=200, description="The product's id or name.")
    stage: Literal["uat", "prod"]
    #: Every READ scope by default: an MCP client opens with `initialize` and `tools/list`, which need
    #: `index:read`, so the old default (answer and search only) could not reach the product at all.
    #: `data:query` and `feedback:write` are asked for explicitly (`helix bind ... --scopes`).
    scopes: list[str] = Field(default_factory=lambda: sorted(READ_SCOPES))
    acting_person_id: uuid.UUID
    app_name: str = Field(min_length=1, max_length=60)


@router.post("", status_code=201, dependencies=[Depends(_agent_fabric)])
def issue_app_grant(body: AppGrantIn) -> dict:
    from ..autopilot import governance  # noqa: PLC0415

    principal = _acting(body.org_id, body.acting_person_id)
    governance.require_capability(governance.resolve(principal, capabilities_client=get_capabilities()),
                                  "lake.read")
    from sqlalchemy import text as sqltext

    with request_session(principal) as scoped:
        product_id = scoped.session.execute(sqltext(
            "SELECT id FROM helix_context_products WHERE org_id = :org AND deleted_at IS NULL "
            "AND (id::text = :p OR lower(name) = lower(:p)) ORDER BY id::text = :p DESC LIMIT 1"),
            {"org": body.org_id, "p": body.product}).scalar()
        scope = _share_scope(scoped, product_id) if product_id else None
        if scope is None or not any(scope == p or scope.startswith(f"{p}.") for p in principal.scope_paths):
            raise HelixError(code="consumption.not_visible", status=403,
                             message="The developer cannot see this context product.",
                             remediation="Bind a product in a workspace they belong to.")
        # NO EXPIRY: the grant lives as long as the app's binding. Unbinding revokes it and each promotion replaces
        # it, so a date could only make a working app stop on its own (a UAT grant lapsed after 14 days).
        share = ShareIn(name=f"app {body.app_name} {body.stage} {uuid.uuid4().hex[:6]}", stage=body.stage,
                        scopes=body.scopes, never_expires=True)
        out = issue_share(scoped, product_id, share, principal.user_id,
                          description=f"Coded app {body.app_name} ({body.stage.upper()}), through Agent Fabric.")
    return {"product_id": str(product_id), "service_account_id": str(out["account_id"]),
            "grant_id": str(out["grant_id"]),
            "client_id": out["client_id"], "client_secret": out["secret"],
            "product_version_id": str(out["served"]), "product_version": out["served_version"],
            "product_name": out["product_name"],
            "expires_at": out["expires"].isoformat() if out["expires"] else None}


@router.delete("/{client_id}", dependencies=[Depends(_agent_fabric)])
def revoke_app_grant(client_id: str, org_id: uuid.UUID) -> dict:
    """The app's binding ended: the account and every token it minted stop working now."""
    from sqlalchemy import text as sqltext

    with request_session(Principal(user_id=None, org_id=org_id, actor_kind="system")) as scoped:
        account = scoped.session.execute(sqltext("SELECT id FROM helix_service_accounts WHERE client_id = :c"),
                                         {"c": client_id}).scalar()
        if account is None:
            return {"revoked": False}
        ended = identity.revoke_service_account(scoped, account_id=account,
                                                reason="coded app binding removed in Agent Fabric")
        # The grant ends with its credential, as a revoked share's does: a row that says `active` over a dead
        # credential reads as live to anyone auditing who can read the product.
        scoped.session.execute(sqltext(
            "UPDATE helix_consumption_grants SET state = 'revoked', revoked_at = now(), "
            "       revoked_reason = 'coded app binding removed', updated_at = now() "
            " WHERE org_id = :o AND service_account_id = :a AND state <> 'revoked'"), {"o": org_id, "a": account})
    return {"revoked": True, "tokens_ended": ended}
