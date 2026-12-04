from __future__ import annotations

import os
from uuid import UUID

from agentcore.services.auth.identity_blocklist import block_identity
from agentcore.services.cache.user_cache import UserCacheService
from agentcore.services.deps import get_settings_service


async def _revoke_platform_sessions(person_id: str | None, *, reason: str) -> bool:
    """Ask the control plane to end every session this PERSON holds.

    THE KEY THIS REACHES IS THE ONE THAT IS READ. `revoke_user_tokens` below
    writes `auth:revoked_after:user:{agentcore_user.id}`, whose only reader
    sits behind a route that no longer exists; the control plane writes
    `auth:revoked_after:person:{person_id}`, which Platform, Helix and this
    product all consult on every authenticated request.

    WHY NOT WRITE THAT KEY DIRECTLY. The control plane owns its TTL, and
    `_revocation_ttl` floors it at the refresh lifetime -- a revocation must
    outlive the longest credential it cancels. Re-deriving that here would
    eventually drift, and the failure is silent: sign-outs that stop applying.

    NEVER RAISES. Callers are mid-deletion; a half-removed account is worse
    than a token that outlives it by one lifetime. Returns whether the
    revocation was actually recorded so the caller can log the difference.
    """
    if not person_id:
        # No platform identity means no platform token to revoke. Not an
        # error: a user created before identity moved has no `person_id`.
        return False

    base = (os.environ.get("PLATFORM_BASE_URL")
            or os.environ.get("AGENTCORE_PLATFORM_BASE_URL") or "").rstrip("/")
    if not base:
        from loguru import logger
        logger.error(
            "Cannot revoke platform sessions for person {}: PLATFORM_BASE_URL "
            "is not set, so this deletion leaves their tokens working.",
            person_id)
        return False

    headers = {"X-Platform-Contract-Version": "1"}
    # Same variable the rest of this product sends -- see dept_admin and
    # authz_source. Without it the route answers 401 and the tokens survive.
    service_key = (os.getenv("PLATFORM_SERVICE_KEY")
                   or os.getenv("AGENTCORE_PLATFORM_SERVICE_KEY") or "").strip()
    if service_key:
        headers["X-Service-Key"] = service_key

    try:
        import httpx

        async with httpx.AsyncClient(timeout=5.0) as client:
            r = await client.post(
                f"{base}/platform/v1/auth/persons/{person_id}/revoke",
                headers=headers, json={"reason": reason},
            )
            r.raise_for_status()
            recorded = bool(r.json().get("ok"))
    except Exception:  # noqa: BLE001
        from loguru import logger
        logger.exception(
            "Revoking platform sessions failed for person {}; their tokens "
            "remain valid until they expire.", person_id)
        return False

    if not recorded:
        from loguru import logger
        logger.error(
            "The control plane did not record a revocation for person {} -- "
            "usually Redis being unconfigured. Their tokens remain valid.",
            person_id)
    return recorded


async def invalidate_user_auth(
    user_id: UUID,
    *,
    email: str | None = None,
    entra_object_id: str | None = None,
    person_id: str | None = None,
) -> None:
    """Stop this user working: sessions, identity, caches.

    `person_id` is the control plane's id for the same human --
    `agentcore_user.platform_person_id`. Callers pass it because they already
    hold the row; without it the platform half is skipped and only the local
    caches and the blocklist are cleared, which is what this function did for
    every caller before.
    """
    await _revoke_platform_sessions(person_id, reason="the user was deleted in AgentCore")
    await clear_user_caches(user_id, email=email, entra_object_id=entra_object_id)


async def clear_user_caches(user_id: UUID, *, email: str | None = None, entra_object_id: str | None = None) -> None:
    """Forget the cached copy of this user. BEST EFFORT, like every other cache use in this product: an unreachable
    Redis ("Redis Cluster cannot be connected") crashed user deletion before it wrote anything. A stale entry ages
    out; a delete that cannot run does not."""
    try:
        await block_identity(email=email, entra_object_id=entra_object_id)
        await UserCacheService(get_settings_service()).delete_user(str(user_id))
    except Exception as exc:  # noqa: BLE001
        from loguru import logger
        logger.warning("Could not clear the cached user {}: {}", user_id, exc)
