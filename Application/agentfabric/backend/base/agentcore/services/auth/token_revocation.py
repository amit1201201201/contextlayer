from __future__ import annotations

import os

from agentcore.services.cache.redis_client import get_redis_client
from agentcore.services.deps import get_settings_service


# `AUTH_REDIS_SECURITY_KEYS_ENABLED` AND AGENTCORE'S OWN REVOCATION ARE GONE.
#
# They were a matched pair -- `revoke_user_tokens` wrote
# `auth:revoked_after:user:{agentcore_user.id}` and `is_user_token_revoked`
# read it -- and the reader was reachable only from `create_refresh_token`,
# which has had no route since `api/login.py` was deleted. Both sat behind the
# flag, false in every .env in both trees.
#
# WHICH MADE THE FLAG WORSE THAN DEAD, and is why this is a deletion rather
# than a default change. The WRITE half was live: `invalidate_user_auth` calls
# it from the delete route, hard_delete and soft_delete. Switched on, it wrote
# keys nothing consults -- so an operator enabling it believed deleted users
# were locked out, and nothing enforced that anywhere.
#
# What replaced it is below: the control plane's key, which all three products
# read on every authenticated request. Deleting a user now calls
# `POST /auth/persons/{id}/revoke` and the sessions actually end.

# ---------------------------------------------------------------------------
#  The control plane's revocations
# ---------------------------------------------------------------------------
# WHY THIS IS A SECOND FUNCTION AND NOT A CHANGE TO THE ONE ABOVE.
#
# They answer different questions against different keys. The one above is
# AgentCore's own, keyed on `agentcore_user.id` and gated on
# AUTH_REDIS_SECURITY_KEYS_ENABLED -- a flag that has defaulted to false in
# every .env in both trees, so it has never run. Its only caller is
# `create_refresh_token`, which has no route.
#
# This one is keyed on the PERSON -- the control plane's `sub` -- because that
# is who signs out. Platform writes the key on logout and password reset; Helix
# reads the same one. It is NOT behind the same flag: a person who signed out
# must stop working here whenever revocation is available, not only where
# somebody remembered to switch a feature on.
class RevocationUnavailable(RuntimeError):
    """Raised only when AUTH_REVOCATION_REQUIRED=true and Redis cannot answer.

    Separate from the ordinary failure so the call site can answer 503 -- "I
    cannot tell you" -- rather than 401, which would tell a legitimate user
    their credential was wrong.
    """


def _revocation_required() -> bool:
    """Whether a revocation check that cannot run should REFUSE the request.

    Default false, matching `PLATFORM_REDIS_REQUIRED` and `HELIX_REDIS_REQUIRED`:
    this Redis is a single node, and making every authenticated request depend
    on it is a larger outage than the one it prevents. Turn it on where Redis is
    replicated enough that refusing is the smaller failure.
    """
    return os.getenv("AUTH_REVOCATION_REQUIRED", "false").strip().lower() in {
        "1", "true", "yes", "on",
    }


PLATFORM_REVOKED_AFTER_PERSON = "auth:revoked_after:person:{person_id}"
PLATFORM_REVOKED_SESSION = "auth:revoked:sid:{sid}"


async def is_platform_token_revoked(
    person_id: str | None, sid: str | None, token_iat: int | None
) -> bool:
    """Has the control plane recalled this token?

    Fails OPEN and logs, matching Platform's and Helix's default: this Redis is
    a single node, and making every authenticated request in the product depend
    on it is a larger outage than the one it prevents.
    """
    if not person_id and not sid:
        return False
    try:
        settings_service = get_settings_service()
        redis = get_redis_client(settings_service)
        keys = []
        if person_id:
            keys.append(PLATFORM_REVOKED_AFTER_PERSON.format(person_id=person_id))
        if sid:
            keys.append(PLATFORM_REVOKED_SESSION.format(sid=sid))
        # One GET per key, not MGET: these two keys never share a hash slot and
        # a clustered Redis refuses multi-key commands across slots. The
        # `except` below would swallow that into a permanent silent fail-open.
        # Full reasoning: CLUSTER SAFETY in `platform/backend/app/redis_support.py`.
        values = [await redis.get(key) for key in keys]
    except Exception as exc:  # noqa: BLE001
        from loguru import logger

        # FAIL OPEN OR REFUSE, and the deployment decides which.
        #
        # `AUTH_REVOCATION_REQUIRED` is named for what it governs, not for
        # Redis: AgentCore uses the same Redis for jobs, events, memory, the
        # permission cache, LTM and the identity blocklist, and none of those
        # are affected by this flag. Only this check is.
        #
        # 503 rather than 401 is decided at the call site -- telling somebody
        # their credential was wrong, when the truth is we could not check, is
        # the wrong answer to give a legitimate user.
        if _revocation_required():
            logger.error(
                "Platform revocation check failed and AUTH_REVOCATION_REQUIRED "
                "is on; refusing the request.")
            raise RevocationUnavailable(str(exc)) from exc
        logger.exception("Platform revocation check failed; allowing the request")
        return False

    lookup = dict(zip(keys, values))

    if sid:
        if lookup.get(PLATFORM_REVOKED_SESSION.format(sid=sid)) is not None:
            return True
    if person_id:
        revoked_after = lookup.get(
            PLATFORM_REVOKED_AFTER_PERSON.format(person_id=person_id))
        if revoked_after is not None:
            if token_iat is None:
                # A token with no `iat` cannot be compared, so it cannot be
                # shown to predate the revocation -- and must not thereby
                # escape it.
                return True
            try:
                return int(token_iat) <= int(
                    revoked_after.decode() if isinstance(revoked_after, bytes) else revoked_after)
            except (TypeError, ValueError):
                return True
    return False
