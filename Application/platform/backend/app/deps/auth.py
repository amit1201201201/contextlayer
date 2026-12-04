"""Who is calling, and may they change the shape of the platform?

Until this file existed the answer to the second question was "anyone who can
reach port 8007". `POST /orgs` created organisations and `POST /oauth/token`
minted a token for any `subject_id` with no credential at all -- both under a
docstring saying "Platform operator only".

WHAT CHANGED WHEN IDENTITY MOVED HERE. This module used to verify AgentCore's
HS256 token with a shared SECRET_KEY and read the role out of `agentcore_user`.
Now the control plane issues its own RS256 tokens (app/api/auth.py) and
verifies them with the key it signs with -- no shared secret, no second issuer,
and the same key products verify against through the published JWKS.

AUTHORISATION IS STILL SPLIT, DELIBERATELY. Authentication moved; the role did
not. `agentcore_user.role` remains AgentCore's answer to what a person may do,
and this module reads it only to decide who is an operator. Moving both in one
change would mean cutting over the login path and the permission model of a
live product at the same time, with no way to tell which half broke.
"""
from __future__ import annotations

import os
import secrets
from typing import Any

import jwt
from fastapi import Depends, Header, HTTPException, Request
from sqlalchemy import text

from app import redis_support
from app.db.session import operator_tx

# The browser talks to ONE origin -- the dev proxy, or one nginx -- so both
# services read the same cookie jar. The name is AgentCore's because these were
# AgentCore's cookies before identity moved, and renaming them would have
# signed everybody out for no gain.
ACCESS_COOKIE = "access_token_ag"

OPERATOR_ROLE = "root"
ISSUER = "platform-control-plane"
AUDIENCES = ["agentcore", "helix", "platform"]


def _fail(status_code: int, reason: str, message: str) -> HTTPException:
    """The control plane's error envelope, matching app/api/*.py."""
    return HTTPException(
        status_code=status_code,
        detail={"error": {"code": "unauthorized" if status_code == 401 else "forbidden",
                          "reason_code": reason, "message": message}},
    )


def _bearer_token(request: Request) -> str:
    """The Authorization header first, then the cookie.

    THAT ORDER MATTERS. A cookie is attached by the browser automatically; a
    header is attached by the caller deliberately. Reading the cookie first
    means an explicit credential is silently ignored whenever a stale one
    happens to be in the jar -- which is how a test that presents a REFRESH
    token and expects rejection instead gets a cheerful 200, authenticated as
    whoever the cookie belonged to. It was found exactly that way.

    Both are accepted because the console is a browser and curl is not;
    supporting only one would make this guard untestable without a browser.
    """
    header = request.headers.get("authorization") or ""
    if header.lower().startswith("bearer "):
        token = header[7:].strip()
        if token:
            return token
    return request.cookies.get(ACCESS_COOKIE) or ""


def _verify(token: str) -> dict[str, Any]:
    # Imported here, not at module scope: app.api.identity imports
    # require_operator from this module, so a top-level import would be a
    # cycle. The keyring is a process singleton either way.
    from app.api.identity import keyring

    kr = keyring()
    try:
        return jwt.decode(token, kr.private.public_key(), algorithms=["RS256"],
                          audience=AUDIENCES, issuer=ISSUER)
    except jwt.PyJWTError as exc:
        # Expiry, bad signature, wrong issuer and malformed all report
        # identically. Telling an unauthenticated caller WHICH part of their
        # token was wrong is free information for guessing at the rest.
        raise _fail(401, "invalid_token",
                    "That session is not valid. Sign in again.") from exc


async def current_principal(request: Request) -> dict[str, Any]:
    """Verify the caller's token and say who they are.

    Raises 401 for anything that is not a live session. It does NOT check the
    role -- `require_operator` does -- so a route that wants "any signed-in
    user" can depend on this one.
    """
    token = _bearer_token(request)
    if not token:
        raise _fail(401, "no_credential",
                    "Sign in first. No session cookie and no bearer token.")

    claims = _verify(token)

    # A refresh token is a credential for GETTING a credential, not one for
    # calling things. Both are RS256 and both verify; only `typ` separates
    # them, so it is checked rather than assumed.
    if claims.get("typ") == "refresh":
        raise _fail(401, "wrong_token_type",
                    "A refresh token cannot be used to call the control plane.")

    person_id, email = claims.get("sub"), (claims.get("email") or "").lower()
    if not person_id:
        raise _fail(401, "invalid_token", "That session is not valid. Sign in again.")

    # HAS THIS TOKEN BEEN RECALLED?
    #
    # A valid signature used to be the end of the enquiry, and that is what made
    # sign-out cosmetic: `logout` deleted cookies, `POST /sessions:revoke` wrote
    # `platform_sessions.revoked_at` that only `/introspect` ever read, and a
    # token captured beforehand kept working until it expired on its own.
    #
    # One Redis round trip, both keys pipelined, before the database is touched
    # -- a recalled token should cost the cheapest possible refusal, not two
    # queries and then a refusal.
    try:
        if await redis_support.is_revoked(person_id, claims.get("sid"), claims.get("iat")):
            raise _fail(401, "session_revoked",
                        "That session has been ended. Sign in again.")
    except redis_support.RedisUnavailable as exc:
        # Reached only when PLATFORM_REDIS_REQUIRED=true. The deployment has
        # said a missed revocation is worse than an outage, so this is 503 --
        # "cannot answer" -- and never 401, which would tell a legitimate user
        # their credential was wrong.
        raise _fail(503, "revocation_unavailable",
                    "Cannot verify session status. Try again shortly.") from exc

    engine = getattr(request.app.state, "engine", None)
    if engine is None:
        raise _fail(503, "engine_not_initialised",
                    "The control plane is starting or shutting down.")

    async with operator_tx(engine) as conn:
        credential = (await conn.execute(text("""
            SELECT c.person_id, c.email, c.is_active, p.display_name
              FROM platform_credentials c
              JOIN platform_persons p ON p.id = c.person_id
             WHERE c.person_id = :p
        """), {"p": person_id})).mappings().first()

        # AgentCore still owns the role. Matched on email because a person here
        # and a user there are the same human recognised by the same address --
        # the column that would join them, agentcore_user.platform_person_id,
        # is not backfilled and joining on an empty column silently makes
        # everybody role-less.
        role_row = (await conn.execute(text("""
            SELECT role, is_active FROM agentcore_user
             WHERE lower(email) = :e AND deleted_at IS NULL
        """), {"e": email})).mappings().first() if email else None

    # SSO and operator-invited people have no password credential, and that is
    # not a reason to reject a token this service signed itself.
    if credential is not None and not credential["is_active"]:
        raise _fail(401, "inactive_user", "That account is not active.")
    if role_row is not None and not role_row["is_active"]:
        raise _fail(401, "inactive_user", "That account is not active.")

    return {
        "person_id": person_id,
        "email": email or (credential["email"] if credential else None),
        "display_name": credential["display_name"] if credential else None,
        "role": (role_row["role"] if role_row else None),
        "sid": claims.get("sid"),
    }


def _is_root_email(email: str | None) -> bool:
    from app.api.auth import is_root_email
    return is_root_email(email or "")


async def require_operator(
    principal: dict[str, Any] = Depends(current_principal),
) -> dict[str, Any]:
    """Platform operator only. The enforcement behind that docstring.

    Two ways to be one, and they are not redundant:

      * the configured PLATFORM_ROOT_EMAIL -- which works from the first
        signup, before AgentCore has ever seen the person, and is the answer to
        "who sets up a brand new deployment";
      * `role = 'root'` on an existing agentcore_user -- so an operator
        promoted through AgentCore's own admin screens keeps working.

    Take the email rule away and a fresh install has no operator and no way to
    make one. Take the role away and everyone already administering a live
    deployment is locked out at cutover.
    """
    if _is_root_email(principal.get("email")):
        return principal
    if str(principal.get("role") or "").strip().lower() == OPERATOR_ROLE:
        return principal
    raise _fail(403, "not_an_operator",
                "This action is restricted to the platform operator.")


# ---------------------------------------------------------------------------
# Services, not people
# ---------------------------------------------------------------------------
# EVERY WRITE WAS GATED AND EVERY READ WAS OPEN. Measured against the running
# app on 2026-08-12, with no token and no cookie:
#
#   GET  /orgs                     200, every organisation
#   GET  /orgs/{id}/identities     200, every human's email and person_id
#   GET  /orgs/{id}/workspaces     200
#   GET  /orgs/{id}/bindings/all   200, the entire access matrix
#   GET  /me                       200, any subject's profile by UUID
#   POST /introspect               200, a token oracle
#   POST /sessions:revoke          200 {"revoked": true} -- ANY user, logged out
#
# The last one is a write that was filed with the reads. The rest leak the
# tenancy graph to anyone who can reach port 8007.
#
# The fix cannot be `require_operator` everywhere. /me/capabilities and
# access:check are what both products call on EVERY request, so
# gating them on a human operator would break sign-in for everyone. They are
# machine calls and get a machine credential.


def _service_key() -> str:
    return os.environ.get("PLATFORM_SERVICE_KEY", "").strip()


#: A key per calling service (G6), each held to the routes that service calls today. The shared PLATFORM_SERVICE_KEY
#: stays as a fallback with its old, unrestricted reach -- the decision of 2026-10-30.
SCOPED_SERVICE_KEYS = {
    "agentcore": "PLATFORM_SERVICE_KEY_AGENTCORE",
    "helix": "PLATFORM_SERVICE_KEY_HELIX",
    "reporter": "PLATFORM_SERVICE_KEY_REPORTER",   # the sidecars: package inventory only
}
_V1 = "/platform/v1"
_REPORT = {("POST", f"{_V1}/packages/report")}
CALLER_ROUTES: dict[str, set[tuple[str, str]]] = {
    "agentcore": _REPORT | {
        ("GET", f"{_V1}/packages/reported"),
        ("GET", f"{_V1}/me/orgs"),
        ("GET", f"{_V1}/roles/{{app}}/{{key}}/actions"),
        ("GET", f"{_V1}/orgs/{{org_id}}/catalogue/models"),
        ("GET", f"{_V1}/orgs/{{org_id}}/bindings"),
        ("POST", f"{_V1}/orgs/{{org_id}}/bindings"),
        ("POST", f"{_V1}/orgs/{{org_id}}/principals/{{principal_id}}:remove"),
        ("POST", f"{_V1}/orgs/{{org_id}}/principals/{{principal_id}}:suspend"),
        ("POST", f"{_V1}/orgs/{{org_id}}/principals/{{principal_id}}:activate"),
        ("POST", f"{_V1}/orgs/{{org_id}}/workspaces/{{unit_id}}:archive"),
        ("POST", f"{_V1}/auth/persons/{{person_id}}/revoke"),
    },
    "helix": _REPORT | {
        ("GET", f"{_V1}/me/orgs"),
        ("GET", f"{_V1}/me/capabilities"),
        ("GET", f"{_V1}/rbac/matrix"),
        ("GET", f"{_V1}/orgs/{{org_id}}/bindings"),
        ("GET", f"{_V1}/orgs/{{org_id}}/bindings/all"),
        ("POST", f"{_V1}/orgs/{{org_id}}/bindings"),
        ("DELETE", f"{_V1}/orgs/{{org_id}}/bindings/{{binding_id}}"),
        ("GET", f"{_V1}/orgs/{{org_id}}/principals"),
        ("POST", f"{_V1}/orgs/{{org_id}}/principals"),
        ("POST", f"{_V1}/orgs/{{org_id}}/principals/{{principal_id}}:remove"),
        ("POST", f"{_V1}/orgs/{{org_id}}/principals/{{principal_id}}:suspend"),
        ("POST", f"{_V1}/orgs/{{org_id}}/principals/{{principal_id}}:activate"),
        ("GET", f"{_V1}/orgs/{{org_id}}/workspaces"),
        ("POST", f"{_V1}/orgs/{{org_id}}/workspaces"),
        ("POST", f"{_V1}/orgs/{{org_id}}/workspaces/{{unit_id}}:archive"),
    },
    "reporter": _REPORT,
}


def check_service_key(presented: str | None, request: Request | None = None) -> str:
    """Which service presented this key: "shared", "agentcore", "helix" or "reporter". Raises unless one matches.

    compare_digest rather than `==`: plain string equality returns early on the
    first differing byte, and the time it takes therefore leaks the length of
    the matching prefix.

    REFUSES WHEN UNCONFIGURED, which is the whole reason this is a function and
    not an inline comparison. An unset key must never read as "anyone may
    call" -- that is precisely the state this comment block documents.

    A scoped key is also held to its caller's routes (needs `request`); the shared key is not.
    """
    keys = {"shared": _service_key(),
            **{caller: os.environ.get(env, "").strip() for caller, env in SCOPED_SERVICE_KEYS.items()}}
    if not any(keys.values()):
        raise _fail(503, "service_auth_unconfigured",
                    "PLATFORM_SERVICE_KEY is not set, so no service can "
                    "authenticate. Set it here and in each calling service.")
    caller = next((c for c, expected in keys.items()
                   if expected and presented and secrets.compare_digest(presented, expected)), None)
    if caller is None:
        raise _fail(401, "bad_service_key",
                    "X-Service-Key is missing or wrong.")
    if caller != "shared" and request is not None:
        route = getattr(request.scope.get("route"), "path", "")
        if (request.method, route) not in CALLER_ROUTES[caller]:
            raise _fail(403, "service_key_out_of_scope", f"The {caller} service key may not call {request.method} {route}.")
    return caller


async def require_service(
    request: Request,
    x_service_key: str | None = Header(default=None, alias="X-Service-Key"),
) -> dict[str, Any]:
    return {"kind": "service", "caller": check_service_key(x_service_key, request)}


async def require_service_or_operator(
    request: Request,
    x_service_key: str | None = Header(default=None, alias="X-Service-Key"),
) -> dict[str, Any]:
    """A calling service OR a signed-in operator.

    Both, because these routes have two legitimate callers with nothing in
    common: AgentCore and the five sidecars reach them machine-to-machine with
    a service key, and the operator console reaches the same data with a human
    session. Requiring one would break the other.

    The service key is tried FIRST and its failure is not swallowed. Falling
    back to the operator path on a WRONG key would turn a bad credential into a
    confusing 401 about signing in, and -- worse -- would let a caller probe
    keys without ever being told the key was the thing that was wrong.
    """
    if x_service_key is not None:
        return {"kind": "service", "caller": check_service_key(x_service_key, request)}
    return await require_operator(await current_principal(request))
