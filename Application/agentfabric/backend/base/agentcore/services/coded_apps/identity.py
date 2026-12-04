"""Who is calling the gateway, beyond an app key (SDK plan, Phase 4; decided 2026-11-01: built now, inert until the
gateway runs in Azure and the front door exists).

**App tokens (no long-lived secret in a deployed app).**
1. A deployed app asks Container Apps for an Entra token of its own managed identity (`id-ca-<app>-<env>`, created
   at deploy). No secret is involved.
2. It exchanges that token at `POST /token` for a 15-minute app token (`hxt_...`), and uses it like a key.

The identity's resource id (the token's `xms_mirid` claim) names the app and the environment. Agent Fabric checks
the issuer, the audience and that the identity lives in the coded apps' resource group.

Configuration: `CODED_APPS_TOKEN_TENANT_ID` (or `AZURE_TENANT_ID`) and `CODED_APPS_TOKEN_AUDIENCE`. Unset, the
exchange answers 503 and keys keep working.

**On behalf of a person.** The front door (plan 4.0) signs a short assertion naming the person using the app: an
RS256 JWT verified with `CODED_APPS_ASSERTION_PUBLIC_KEY`, of at most 5 minutes, for this app. A call that carries
one is narrowed to what the app may do AND what that person may do, never more.
"""
from __future__ import annotations

import os
import re
import time
from functools import lru_cache
from uuid import UUID

import jwt

APP_TOKEN_PREFIX = "hxt_"
APP_TOKEN_TTL = 15 * 60
ASSERTION_HEADER = "x-helix-user-assertion"
ASSERTION_MAX_AGE = 5 * 60
_MIRID = re.compile(r"/resourcegroups/(?P<rg>[^/]+)/providers/microsoft\.managedidentity/userassignedidentities/"
                    r"id-ca-(?P<app>[0-9a-f]{32})-(?P<env>dev|uat|prod)$", re.IGNORECASE)


class IdentityRefused(Exception):
    def __init__(self, status: int, message: str, code: str):
        super().__init__(message)
        self.status, self.code = status, code


def _signing_secret() -> str:
    secret = os.getenv("CODED_APPS_TOKEN_SECRET", "")
    if not secret:
        from agentcore.services.deps import get_settings_service

        secret = get_settings_service().auth_settings.SECRET_KEY.get_secret_value()
    return secret


def mint_app_token(app_id: UUID, environment: str) -> tuple[str, int]:
    now = int(time.time())
    claims = {"sub": str(app_id), "env": environment, "typ": "helix-app", "iss": "agenthelix-gateway", "iat": now,
              "exp": now + APP_TOKEN_TTL}
    return APP_TOKEN_PREFIX + jwt.encode(claims, _signing_secret(), algorithm="HS256"), APP_TOKEN_TTL


def read_app_token(token: str) -> tuple[UUID, str] | None:
    """(app id, environment) of a live app token; None when it is not one of ours or has expired."""
    try:
        claims = jwt.decode(token.removeprefix(APP_TOKEN_PREFIX), _signing_secret(), algorithms=["HS256"],
                            issuer="agenthelix-gateway", options={"require": ["exp", "sub", "env"]})
    except jwt.PyJWTError:
        return None
    return (UUID(claims["sub"]), claims["env"]) if claims.get("typ") == "helix-app" else None


@lru_cache(maxsize=4)
def _entra_keys(tenant: str) -> jwt.PyJWKClient:
    return jwt.PyJWKClient(f"https://login.microsoftonline.com/{tenant}/discovery/v2.0/keys", cache_keys=True,
                           lifespan=3600)


def app_from_identity_token(token: str, *, resource_group: str, keys=None) -> tuple[UUID, str]:
    """The (app, environment) whose managed identity this Entra token is for. `keys` replaces Entra's key set (tests)."""
    tenant = os.getenv("CODED_APPS_TOKEN_TENANT_ID") or os.getenv("AZURE_TENANT_ID", "")
    audience = os.getenv("CODED_APPS_TOKEN_AUDIENCE", "")
    if not (tenant and audience):
        raise IdentityRefused(503, "Token exchange is not configured on this platform yet; use the app key.",
                              "exchange_unconfigured")
    try:
        key = (keys or _entra_keys(tenant)).get_signing_key_from_jwt(token).key
        claims = jwt.decode(token, key, algorithms=["RS256"], audience=audience,
                            issuer=[f"https://login.microsoftonline.com/{tenant}/v2.0", f"https://sts.windows.net/{tenant}/"],
                            options={"require": ["exp", "iss", "aud"]})
    except jwt.PyJWTError as exc:
        raise IdentityRefused(401, f"The identity token is not valid: {exc}", "invalid_identity_token") from None
    found = _MIRID.search(claims.get("xms_mirid") or "")
    if not found or found["rg"].lower() != resource_group.lower():
        raise IdentityRefused(403, "This token is not for a coded app's identity.", "not_an_app_identity")
    return UUID(found["app"]), found["env"].lower()


def read_assertion(assertion: str, app_id: UUID, *, public_key: str | None = None) -> str:
    """The person (platform person id) a front-door assertion names, for this app; raises when it is not valid."""
    key = public_key or os.getenv("CODED_APPS_ASSERTION_PUBLIC_KEY", "").replace("\\n", "\n")
    if not key:
        raise IdentityRefused(503, "On-behalf-of calls are not configured on this platform yet.", "obo_unconfigured")
    try:
        claims = jwt.decode(assertion, key, algorithms=["RS256"], audience="agenthelix-gateway",
                            options={"require": ["exp", "iat", "sub", "app"]})
    except jwt.PyJWTError as exc:
        raise IdentityRefused(401, f"The user assertion is not valid: {exc}", "invalid_user_assertion") from None
    if claims["app"] != str(app_id) or claims["exp"] - claims["iat"] > ASSERTION_MAX_AGE:
        raise IdentityRefused(401, "The user assertion is not for this app, or lives too long.", "invalid_user_assertion")
    return str(claims["sub"])


async def person_user(session, person_id: str):
    """The Agent Fabric user behind a platform person (None: nobody here)."""
    from sqlmodel import select

    from agentcore.services.database.models.user.model import User

    return (await session.exec(select(User).where(User.platform_person_id == UUID(person_id),
                                                  User.deleted_at.is_(None)))).first()


async def user_may(session, user, kind: str, row) -> bool:
    """Whether this person may use the resource themselves: the rule each Agent Fabric page lists it by."""
    from agentcore.services.auth.scope_membership import scope_memberships

    if user is None:
        return False
    org_ids, dept_pairs = await scope_memberships(session, user.id, pairs=True)
    if kind == "model":
        from agentcore.components.models._rbac_helpers import can_access_model_dict

        role = str(getattr(user, "role", "") or "").lower()
        if role == "root":
            return True
        data = row.model_dump() if hasattr(row, "model_dump") else dict(row)
        return can_access_model_dict(data, role, str(user.id), user.username or "", org_ids,
                                     {d for _, d in dept_pairs})
    if kind == "mcp":
        from agentcore.api.mcp_registry import _can_access_server
        from agentcore.services.database.models.mcp_registry.model import McpRegistry

        return _can_access_server(McpRegistry.model_validate(row), user, org_ids, dept_pairs)
    if kind == "connector":
        from agentcore.api.connector_catalogue import _can_access_connector

        return _can_access_connector(row, user, org_ids, dept_pairs)
    if kind in ("vector_db", "graph"):
        departments = {d for _, d in dept_pairs}
        return row.org_id in org_ids and (row.dept_id is None or row.dept_id in departments)
    if kind == "agent":
        from agentcore.api.orchestrator import _user_can_access_deployment

        return await _user_can_access_deployment(session, user, row)
    return False   # context products: Helix's on-behalf-of is not wired yet, so a narrowed call is refused
