"""AgentCore stopped issuing tokens. This is how it verifies the ones it gets.

Login, signup and SSO moved into the control plane, which is now the sole
issuer for both products. AgentCore's side of that is small and lives here:
verify an RS256 token against the control plane's published JWKS, then find --
or provision -- the local `agentcore_user` row the rest of the application
needs for its foreign keys and its role.

WHY VERIFICATION IS OFFLINE. A screen makes dozens of requests. One call to the
control plane per request would make it a hard dependency of every page load in
both products and a single point of failure for both. The JWKS is fetched once,
cached by key id, and RS256 verification is local arithmetic from then on --
which is what the published contract
tells third parties to do.

WHY THE LOCAL USER ROW STILL EXISTS. Agents, projects, files and every audit
column carry `user_id` foreign keys into `agentcore_user`. Authentication moved;
the profile and the ROLE did not. So the token says who you are, and this module
looks up what AgentCore already knows about you -- provisioning a row on first
sight, exactly as the Azure SSO handler did before it moved.
"""
from __future__ import annotations

import asyncio
import os
import secrets
import uuid
from datetime import datetime, timezone
from typing import Any

import httpx
from fastapi import HTTPException, status
from jose import jwt
from loguru import logger
from sqlalchemy import func
from sqlmodel import select

from agentcore.services.auth.permissions import normalize_role
from agentcore.services.database.models.user.model import User

ISSUER = "platform-control-plane"
AUDIENCE = "agentcore"

_jwks_cache: dict[str, Any] = {}
_jwks_lock = asyncio.Lock()

# person_id -> loop time of the last fruitless org lookup. Bounded by the
# number of org-less people who signed in within the TTL, which is small.
# ponytail: plain dict, swap for an LRU if a deployment ever has many.
_org_miss_cache: dict[str, float] = {}


def control_plane_base() -> str:
    """Where the control plane lives. No default that guesses a host.

    A wrong URL here does not fail loudly -- it fails as "every login is
    rejected", which reads like a password problem and gets debugged as one.
    """
    base = (os.environ.get("PLATFORM_BASE_URL")
            or os.environ.get("AGENTCORE_PLATFORM_BASE_URL") or "").rstrip("/")
    if not base:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=("PLATFORM_BASE_URL is not set, so tokens cannot be "
                    "verified. AgentCore no longer issues its own -- the "
                    "control plane does."))
    return base


def is_root(claims: dict[str, Any]) -> bool:
    """Is the person this token names the platform operator?

    THE ANSWER COMES FROM THE TOKEN, NOT FROM THIS PRODUCT'S CONFIGURATION.
    There is one root for the whole platform, declared once as
    PLATFORM_ROOT_EMAIL in the control plane's environment, and the control
    plane signs the answer into every access token it issues.

    This used to read AGENTCORE_PLATFORM_ROOT_EMAIL out of AgentCore's own
    settings. That made the same fact configurable in two places with nothing
    reconciling them, so the two could disagree -- and when they did, the same
    person was root in one product and consumer in the other, with neither
    screen able to explain it. Deleting the second declaration is what stops
    that, not remembering to keep them equal.

    Trustworthy because the claim is inside the RS256 signature, which is
    already verified before this is called: a client can read `is_root` but
    cannot change it without the control plane's private key.

    Absent claim means NOT root. A token minted before this claim existed, or
    by something that is not the control plane, must not confer ownership of
    the platform -- unconfigured, or unknown, can never mean "everyone".
    """
    return claims.get("is_root") is True


async def _jwks(force: bool = False) -> dict[str, Any]:
    """The control plane's public keys, cached by kid.

    Refetched when a token arrives with a kid we have not seen -- which is what
    key rotation looks like from here. The control plane derives its kid from
    the key itself (RFC 7638 thumbprint), so a new kid genuinely means a new
    key rather than a restarted process.
    """
    async with _jwks_lock:
        if _jwks_cache and not force:
            return _jwks_cache
        url = f"{control_plane_base()}/platform/v1/.well-known/jwks.json"
        try:
            async with httpx.AsyncClient(timeout=5.0) as client:
                response = await client.get(url)
                response.raise_for_status()
                keys = response.json()
        except Exception as exc:  # noqa: BLE001
            logger.error(f"Cannot reach the control plane JWKS at {url}: {exc}")
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Cannot reach the control plane to verify your session.",
            ) from exc
        _jwks_cache.clear()
        _jwks_cache.update(keys)
        return _jwks_cache


def _shared_public_key() -> str | None:
    """The control plane's PUBLIC key, derived from the shared key file.

    OFFLINE VERIFICATION, AND A DELIBERATE TRADE. Configured, AgentCore
    verifies without reaching the control plane at all: no JWKS fetch, no
    startup ordering, no PLATFORM_BASE_URL. That was asked for, and the cost is
    stated plainly rather than hidden:

      * the file on disk is the control plane's PRIVATE key, so anything that
        can read it can MINT a token for any person in either product;
      * key rotation stops being free -- the kid no longer has to match
        anything published, so both services must be updated together.

    WHAT THIS FUNCTION DOES NOT DO IS SIGN. It loads the private key and
    immediately discards everything except the public half, and nothing in
    AgentCore imports a signing primitive. That does not undo the exposure --
    the file is still there -- but it means forging a token requires reading
    that file, not calling something AgentCore already has.
    """
    path = os.environ.get("PLATFORM_SIGNING_KEY_FILE", "")
    if not path or not os.path.isfile(path):
        return None
    try:
        from cryptography.hazmat.primitives import serialization

        with open(path, "rb") as fh:
            private = serialization.load_pem_private_key(fh.read(), password=None)
        return private.public_key().public_bytes(
            serialization.Encoding.PEM,
            serialization.PublicFormat.SubjectPublicKeyInfo).decode()
    except Exception as exc:  # noqa: BLE001
        # An unreadable key file must not silently fall through to a network
        # fetch that may succeed: the two would then verify against different
        # keys depending on the day, and nobody would know which.
        logger.error(f"PLATFORM_SIGNING_KEY_FILE at {path} cannot be read: {exc}")
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="The configured signing key cannot be read.") from exc


async def verify_platform_token(token: str) -> dict[str, Any]:
    """Claims, or 401. Never a partially-trusted result.

    `audience` and `issuer` are both checked. Skipping the audience would let a
    token minted for Helix authenticate here, which is precisely the thing one
    shared issuer makes possible if nobody checks.
    """
    shared = _shared_public_key()
    if shared is not None:
        try:
            return jwt.decode(token, shared, algorithms=["RS256"],
                              audience=AUDIENCE, issuer=ISSUER)
        except Exception as exc:  # noqa: BLE001
            logger.debug("Platform token rejected: signature, audience or expiry")
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED,
                                detail="Could not validate credentials",
                                headers={"WWW-Authenticate": "Bearer"}) from exc

    keys = await _jwks()
    try:
        header = jwt.get_unverified_header(token)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED,
                            detail="Could not validate credentials",
                            headers={"WWW-Authenticate": "Bearer"}) from exc

    kid = header.get("kid")
    known = {k.get("kid") for k in keys.get("keys", [])}
    if kid not in known:
        # A kid we have never seen is either rotation or an attacker guessing.
        # Refetch ONCE; if it is still unknown, reject. Refetching per request
        # would turn an invalid token into a denial-of-service against the
        # control plane.
        keys = await _jwks(force=True)

    try:
        return jwt.decode(token, keys, algorithms=["RS256"],
                          audience=AUDIENCE, issuer=ISSUER)
    except Exception as exc:  # noqa: BLE001
        logger.debug("Platform token rejected: signature, audience or expiry")
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED,
                            detail="Could not validate credentials",
                            headers={"WWW-Authenticate": "Bearer"}) from exc


async def mirror_platform_org(claims: dict[str, Any], user: User, db) -> None:
    """Project the person's control-plane organisation into AgentCore's tables.

    WITHOUT THIS, EVERY ORG-SCOPED ROUTE IS UNREACHABLE UNDER
    the control plane, which is now the only source. `resolve_local_user` provisions the USER on
    first sign-in and stops there, but AgentCore scopes its resources by
    ORGANISATION, and it validates a supplied `org_id` against its own
    `agentcore_organization` table:

        model_registry.py:232   knowledge_bases.py:266   mcp_registry.py:257
        connector_catalogue.py:288   guardrails_catalogue.py:158
        evaluation.py:209

    A control-plane organisation was never mirrored there, and no membership
    row was ever written, so `_resolve_user_primary_dept` returned (None, None)
    and the caller was asked for an `org_id` that could then only be rejected.
    Measured 2026-08-13: creating a model returned 400 "Invalid org_id" for
    BOTH the caller's real organisation and a random one -- the same answer,
    because the table was empty either way.

    THERE IS NO LONGER AN ORGANISATION TO MIRROR -- ONLY A MEMBERSHIP TO WRITE.
    `agentcore_organization` is gone and `Organization` maps
    `platform_organizations`, so the two id spaces are one id space and the
    organisation named by /me/orgs is already present under that id. What
    remains is the part AgentCore genuinely owns: the membership row that ties
    a local user to that organisation with a local role. The name of this
    function is now historical.

    NEVER FATAL. Sign-in must not depend on this call: the control plane being
    slow would otherwise lock everyone out of a product they can still
    partially use. A failure here leaves the user without an org scope -- the
    state they are in today -- and says so in the log.
    """
    from agentcore.services.database.models.organization.model import Organization
    from agentcore.services.database.models.role.model import Role
    from agentcore.services.database.models.user_organization_membership.model import (
        UserOrganizationMembership,
    )

    person_id = claims.get("sub")
    if not person_id:
        return

    # THE HOT PATH MUST NOT REACH THE CONTROL PLANE. `resolve_local_user` runs
    # on EVERY authenticated request, and this module opens by explaining why
    # per-request calls to the control plane are exactly what verification was
    # designed to avoid. So: one indexed local SELECT, and the network call
    # only when there is genuinely nothing to mirror.
    existing = (await db.exec(select(UserOrganizationMembership.id).where(
        UserOrganizationMembership.user_id == user.id,
        UserOrganizationMembership.status == "active"))).first()

    # A MEMBERSHIP IS NOT PROOF THE ROLE ARRIVED WITH IT.
    #
    # This returned on `existing is not None` alone, and that skipped the role
    # adoption below — which is the whole reason this function reaches the
    # control plane at all. The two are written by DIFFERENT actors: when an
    # operator adds somebody through the console, the control plane writes the
    # membership row itself, so by the time the person first signs in a
    # membership already exists and this returned before adopting anything.
    #
    # Measured: person granted `agentcore.department_admin` by root, arrives at
    # /api/users/whoami, and `agentcore_user.role` stays `consumer` — which
    # `connector_catalogue` then reads to decide what they may see. The comment
    # on the adoption block describes exactly this failure; the guard was added
    # afterwards and short-circuited the fix.
    #
    # So the hot path still exits early — but only once the role is something
    # other than the provisioning default. A person whose role is resolved
    # never asks again; one still sitting at `consumer` is the only case that
    # can have something to adopt.
    if existing is not None and normalize_role(user.role) != "consumer":
        return

    # A person with no organisation ANYWHERE would otherwise ask on every
    # request and never get an answer, which is the same per-request dependency
    # by another route. Remember the miss briefly; a grant made during the
    # window costs at most this long to appear.
    now = asyncio.get_running_loop().time()
    ttl = float(os.getenv("PLATFORM_ORG_MIRROR_MISS_TTL", "60"))
    asked = _org_miss_cache.get(str(person_id))
    if asked is not None and (now - asked) < ttl:
        return

    try:
        headers = {}
        service_key = os.getenv("PLATFORM_SERVICE_KEY", "").strip()
        if service_key:
            headers["X-Service-Key"] = service_key
        timeout = float(os.getenv("PLATFORM_ORG_MIRROR_TIMEOUT", "3.0"))
        async with httpx.AsyncClient(timeout=timeout) as client:
            resp = await client.get(
                f"{control_plane_base()}/platform/v1/me/orgs",
                params={"person_id": str(person_id), "product": "agentcore"},
                headers=headers)
        resp.raise_for_status()
        orgs = resp.json() or []
    except Exception as exc:  # noqa: BLE001
        _org_miss_cache[str(person_id)] = now
        logger.debug(f"Org mirror skipped for {user.email}: {type(exc).__name__}")
        return

    if not orgs:
        _org_miss_cache[str(person_id)] = now
        return

    # ADOPT THE PLATFORM'S AGENTCORE ROLE ON FIRST MIRROR — the vice-versa
    # half of "create this department in both products". A department admin
    # appointed from Helix exists here only as a role binding until first
    # sign-in, and provisioning defaults the row to `consumer`, so the person
    # the platform says administers a department arrived unable to see it.
    # Only the provisioning default is upgraded: a role an administrator set
    # by hand is never overwritten, and root stays root.
    # DECLARED BEFORE THE FIRST WRITE, not after it. This sat below the
    # adoption block and was re-initialised to False there, so a role
    # adopted here was assigned to the ORM object and then never committed:
    # `if changed: await db.commit()` saw False and the change died with
    # the session. Measured — a person granted `agentcore.department_admin`
    # stayed `consumer` through every sign-in.
    changed = False
    if not is_root(claims) and normalize_role(user.role) == "consumer":
        adopted = normalize_role(
            ((orgs[0].get("roles_by_app") or {}).get("agentcore")) or "") or None
        if not adopted or adopted == "consumer":
            # Correctly a consumer. Remember that, or every request from every
            # read-only user would reach the control plane from here.
            _org_miss_cache[str(person_id)] = now
        if adopted and adopted != "consumer":
            user.role = adopted
            db.add(user)
            changed = True
            # The Department column on the admin page reads the USER row, not
            # the binding. Cosmetic, so best-effort: name the unit the
            # binding scopes to, and lose nothing if the lookup cannot.
            if adopted == "department_admin":
                try:
                    from sqlalchemy import text as _sqltext

                    paths = [p for p in (orgs[0].get("scope_paths") or [])
                             if len(str(p).split(".")) >= 3]
                    if paths:
                        await db.execute(
                            _sqltext("SELECT set_config('app.org_id', :o, true)"),
                            {"o": str(orgs[0].get("org_id"))})
                        dept = (await db.execute(_sqltext(
                            "SELECT name FROM platform_org_units "
                            " WHERE scope_path = text2ltree(:p)"),
                            {"p": str(paths[0])})).scalar()
                        if dept:
                            user.department_name = dept
                except Exception:  # noqa: BLE001 — cosmetic only
                    pass

    role_name = normalize_role(user.role) or "consumer"
    role_id = (await db.exec(
        select(Role.id).where(func.lower(Role.name) == role_name,
                              Role.app == "agentcore"))).first()
    if role_id is None:
        # The role the user carries has no row here. Fall back rather than
        # abandon the mirror: an org with the wrong role is recoverable by an
        # administrator, no org at all is not visible to one.
        role_id = (await db.exec(
            select(Role.id).where(func.lower(Role.name) == "consumer",
                                  Role.app == "agentcore"))).first()
    if role_id is None:
        logger.warning("Org mirror skipped: no agentcore role in platform_roles")
        return

    # THE WRITES ARE INSIDE THE GUARD TOO, AND THAT IS THE POINT.
    #
    # This block first shipped with only the HTTP call wrapped, which made the
    # "never fatal" promise above a lie: `agentcore_organization.owner_user_id`
    # is NOT NULL, the projected row omitted it, and the IntegrityError
    # propagated out of a dependency and turned an ordinary authenticated GET
    # into a 500. A best-effort projection must not be able to fail a request
    # that never asked for it.
    try:
        # A SAVEPOINT, NOT THE WHOLE TRANSACTION.
        #
        # The first version called `db.rollback()` in the handler below, which
        # is the caller's session -- a best-effort projection would then throw
        # away whatever the request had already done and leave the ORM objects
        # it still held expired. Nesting means a failure here rolls back only
        # what this function wrote.
        #
        # `changed` is NOT re-initialised here: the role adoption above may
        # already have set it, and resetting would discard that write.
        nested = await db.begin_nested()
        for entry in orgs:
            platform_org_id = entry.get("org_id")
            if not platform_org_id:
                continue
            name = entry.get("org_name") or "Organisation"
            # A PRIMARY-KEY LOOKUP, AND THERE IS NOTHING LEFT TO CREATE.
            #
            # `Organization` maps `platform_organizations` now -- the control
            # plane's own row, not a projection of it -- so the organisation
            # /me/orgs just named is already here by definition, under the id it
            # was named by. What used to be a mirror is a read.
            #
            # AgentCore MUST NOT INSERT HERE. Writing a row into the control
            # plane's table from a product would make two services owners of
            # one table, which is the arrangement this whole migration removed.
            # If the row is genuinely absent something is wrong upstream, and
            # the honest response is to skip the entry and say so -- not to
            # invent an organisation the control plane does not know about.
            org = await db.get(Organization, uuid.UUID(str(platform_org_id)))
            if org is None:
                logger.warning(
                    f"/me/orgs named org {platform_org_id}, which is absent from "
                    f"platform_organizations; skipping membership for {user.email}")
                continue

            member = (await db.exec(select(UserOrganizationMembership).where(
                UserOrganizationMembership.user_id == user.id,
                UserOrganizationMembership.org_id == org.id))).first()
            if member is None:
                db.add(UserOrganizationMembership(
                    user_id=user.id, org_id=org.id, status="active",
                    role_id=role_id, accepted_at=datetime.now(timezone.utc)))
                changed = True
            elif member.status != "active":
                member.status = "active"
                db.add(member)
                changed = True

        await nested.commit()
        if changed:
            await db.commit()
    except Exception as exc:  # noqa: BLE001
        try:
            if nested.is_active:
                await nested.rollback()
        except Exception:  # noqa: BLE001
            pass
        _org_miss_cache[str(person_id)] = now
        logger.warning(f"Org mirror failed for {user.email}: {type(exc).__name__}: {exc}")


async def resolve_local_user(claims: dict[str, Any], db) -> User:
    """The `agentcore_user` row for the person the token names.

    Matched on email, and provisioned on first sight. Just-in-time provisioning
    is not new behaviour: the Azure SSO handler did exactly this before it
    moved to the control plane, because an SSO deployment cannot ask an
    administrator to pre-create every employee.

    The ROLE is AgentCore's, not the token's. The control plane authenticates;
    what a person may do here is still `agentcore_user.role` until the RBAC
    half of this programme lands. A token that carried its own role would make
    two sources of truth and no way to reconcile them.
    """
    email = (claims.get("email") or "").strip().lower()
    if not email:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED,
                            detail="Token carries no identity.",
                            headers={"WWW-Authenticate": "Bearer"})

    from sqlalchemy import func, or_

    user = (await db.exec(
        select(User).where(
            User.deleted_at.is_(None),
            or_(func.lower(User.email) == email,
                func.lower(User.username) == email),
        ))).first()

    root = is_root(claims)

    if user is None and claims.get("sub") and not root:
        # A person switched off everywhere -- deactivated or removed -- gets no fresh row from a token that is still
        # in flight (2026-10-29: a removed admin came back as a live account nobody created).
        from sqlalchemy import text as _text

        off = (await db.execute(_text(
            "SELECT bool_and(deprovisioned_at IS NOT NULL) FROM platform_principals "
            " WHERE person_id = CAST(:p AS uuid) AND type = 'human'"), {"p": str(claims["sub"])})).scalar()
        if off:
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED,
                                detail="This account has been deactivated. Ask your administrator to activate it.",
                                headers={"WWW-Authenticate": "Bearer"})

    if user is None:
        user = User(
            username=email,
            email=email,
            display_name=claims.get("name") or claims.get("display_name"),
            # Never used: this account authenticates at the control plane. A
            # random value rather than an empty string so that nothing can
            # ever verify against it by accident.
            password=secrets.token_urlsafe(32),
            role="root" if root else "consumer",
            is_superuser=root,
            is_active=True,
            platform_person_id=claims.get("sub"),
        )
        db.add(user)
        await db.commit()
        await db.refresh(user)
        logger.info(f"Provisioned a local user for {email} on first sign-in")
        await mirror_platform_org(claims, user, db)
        return user

    changed = False
    # Re-asserted on every request, not just at creation: an administrator can
    # demote any row, including this one, and PLATFORM_ROOT_EMAIL is meant to
    # be the answer to "who owns this deployment" rather than a one-time seed.
    if root and normalize_role(user.role) != "root":
        user.role, user.is_superuser, changed = "root", True, True
    # Backfills the join that agentcore_user.platform_person_id was added for.
    if claims.get("sub") and str(user.platform_person_id or "") != str(claims["sub"]):
        user.platform_person_id = claims["sub"]
        changed = True
    if changed:
        db.add(user)
        await db.commit()
        await db.refresh(user)
    # Retried for existing users, not only at creation: an organisation is
    # usually granted AFTER the person first signs in, and mirroring only on
    # the create path would mean they never pick it up. Costs one indexed
    # SELECT once they have one.
    await mirror_platform_org(claims, user, db)
    return user
