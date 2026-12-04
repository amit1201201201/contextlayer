"""Redis for Helix: read the platform's revocations, nothing else yet.

HELIX NEVER REVOKES. It does not issue credentials -- the control plane does --
so this module has no writer. What it has is the other half of sign-out: a
person who signs out at the console must stop being able to act here, and
without this check they carried on until their token expired on its own,
because a signature that verified was the whole of the question.

THE KEY VOCABULARY IS SHARED AND FIXED. These two strings are also written in
`platform/backend/app/redis_support.py`, and they must stay byte-identical --
Platform writes them, Helix and AgentFabric read them. They deliberately sit
OUTSIDE `redis_key_prefix`: prefixes exist so three products can cache on one
Redis without colliding, but a revocation key behind `helix:` is a key the
control plane never wrote, and Helix would look for it forever without ever
raising anything. Silent, and a security failure.

`tests/test_revocation_keys.py` asserts the two copies still agree, because a
shared constant with no shared package is a convention, and conventions drift.

SYNCHRONOUS ON PURPOSE. Every Helix route handler is a plain `def` and
`get_principal` is called from them directly; threading an async client through
would be a large refactor of working code to buy nothing on a call that is at
most two `GET`s against a service on the same network behind a two-second
timeout.
"""
from __future__ import annotations

import json
import logging
from typing import Any

logger = logging.getLogger(__name__)

# Identical to platform/backend/app/redis_support.py. Change both or neither.
REVOKED_AFTER_PERSON = "auth:revoked_after:person:{person_id}"
REVOKED_SESSION = "auth:revoked:sid:{sid}"

_TRUE = {"1", "true", "yes", "on"}
_client: Any = None
_client_signature: tuple[Any, ...] | None = None


def person_key(person_id: str) -> str:
    return REVOKED_AFTER_PERSON.format(person_id=str(person_id))


def session_key(sid: str) -> str:
    return REVOKED_SESSION.format(sid=str(sid))


def _settings() -> Any:
    """Helix's Settings, which is the ONLY place `.env` values exist.

    NOT `os.environ`. pydantic-settings reads the env file into the Settings
    object and exports nothing to the process environment, so reading
    `HELIX_REDIS_HOST` from `os.environ` returns None no matter how correctly
    it is written in the file. That is exactly how the first version of this
    module failed: `is_enabled()` was always False, the revocation check never
    ran, and a signed-out person kept working with nothing logged.
    """
    from .config import get_settings

    return get_settings()


def auth_mode() -> str:
    mode = str(getattr(_settings(), "redis_auth_mode", "password") or "password").lower()
    return mode if mode in {"password", "entra", "none"} else "password"


def is_enabled() -> bool:
    """Off until a host is named, so this deploys in one step.

    An unset host means Helix behaves exactly as it does today rather than
    refusing to start, which matters because Helix must remain deployable
    without the control plane's Redis being reachable first.
    """
    return bool(str(getattr(_settings(), "redis_host", "") or "").strip())


def is_required() -> bool:
    """Whether an unreachable Redis refuses the request or waves it through.

    Defaults to False -- fail open, log at ERROR -- for the same reason as the
    control plane: this Redis is a single node, and turning it into a hard
    dependency of every authenticated request in every product is a larger
    outage than the one it prevents. Set true where a missed revocation is the
    worse failure.
    """
    return bool(getattr(_settings(), "redis_required", False))


def client() -> Any:
    global _client, _client_signature
    if not is_enabled():
        return None

    s = _settings()
    mode = auth_mode()
    signature = (mode, s.redis_host, s.redis_port, s.redis_db, s.redis_ssl)
    if _client is not None and _client_signature == signature:
        return _client

    from redis import Redis

    kwargs: dict[str, Any] = {
        "host": str(s.redis_host).strip(),
        "port": int(s.redis_port),
        "db": int(s.redis_db),
        "ssl": bool(s.redis_ssl),
        # Bounded: this sits on the authentication path, so a hung Redis must
        # not hang every request behind it.
        "socket_connect_timeout": 2,
        "socket_timeout": 2,
        "decode_responses": True,
    }

    if mode == "entra":
        # Imported here, not at module scope, so `password` mode never pays for
        # azure-identity and Helix gains no hard Azure dependency to run.
        try:
            from azure.identity import DefaultAzureCredential
            from redis.credentials import CredentialProvider
        except ImportError as exc:  # noqa: BLE001
            raise RuntimeError(
                "HELIX_REDIS_AUTH_MODE=entra needs azure-identity installed."
            ) from exc

        scope = s.redis_entra_scope
        object_id = s.redis_entra_object_id

        class _EntraProvider(CredentialProvider):
            def __init__(self) -> None:
                self._cred = DefaultAzureCredential(
                    exclude_interactive_browser_credential=True)

            def get_credentials(self) -> tuple[str, str]:
                return (object_id, self._cred.get_token(scope).token)

        kwargs["credential_provider"] = _EntraProvider()
    elif mode == "password":
        password = str(s.redis_password or "").strip()
        if password:
            kwargs["password"] = password
        else:
            logger.warning("HELIX_REDIS_AUTH_MODE=password with no password set.")
    else:
        logger.warning("HELIX_REDIS_AUTH_MODE=none -- connecting unauthenticated.")

    _client = Redis(**kwargs)
    _client_signature = signature
    logger.info("Redis configured: host=%s mode=%s", kwargs["host"], mode)
    return _client


class RedisUnavailable(RuntimeError):
    """Raised only when HELIX_REDIS_REQUIRED=true and Redis cannot answer."""


# --------------------------------------------------------------------------
#  Shared caches
# --------------------------------------------------------------------------
# THESE ARE PREFIXED AND THE REVOCATION KEYS ABOVE ARE NOT, and the difference
# is the point. A cache is Helix's own and must not collide with AgentFabric's
# on a shared instance, so it carries `redis_key_prefix`. A revocation key is
# WRITTEN BY THE CONTROL PLANE and must be found under exactly the name the
# control plane used, so it carries no prefix at all.
def _prefixed(key: str) -> str:
    return f"{str(getattr(_settings(), 'redis_key_prefix', 'helix:') or 'helix:')}{key}"


def cache_get(key: str) -> Any:
    """A cached JSON value, or None on miss, outage or malformed content.

    Never raises. A cache that can fail a request is not a cache -- every
    caller here has a way to compute the answer, which is why this returns None
    rather than propagating.
    """
    conn = client()
    if conn is None:
        return None
    try:
        raw = conn.get(_prefixed(key))
    except Exception as exc:  # noqa: BLE001
        logger.warning("Cache read failed for %s: %s", key, exc)
        return None
    if raw is None:
        return None
    try:
        return json.loads(raw)
    except (TypeError, ValueError):
        # Someone else's value, or a format from a previous release. Treat it
        # as a miss rather than crashing on data we do not control.
        return None


def cache_set(key: str, value: Any, ttl_seconds: int) -> None:
    conn = client()
    if conn is None:
        return
    try:
        conn.setex(_prefixed(key), max(1, int(ttl_seconds)), json.dumps(value))
    except Exception as exc:  # noqa: BLE001
        logger.warning("Cache write failed for %s: %s", key, exc)


def is_revoked(person_id: str | None, sid: str | None, issued_at: int | None) -> bool:
    """Whether the control plane has recalled this token.

    Two `GET`s at most, no scan. A missing `iat` counts as revoked whenever a
    revocation exists for the person: a token too old to carry the claim must
    not thereby opt out of being cancelled.
    """
    conn = client()
    if conn is None:
        return False

    keys = []
    if person_id:
        keys.append(person_key(person_id))
    if sid:
        keys.append(session_key(sid))
    if not keys:
        return False

    try:
        # One GET per key, not MGET: these two keys never share a hash slot and
        # a clustered Redis refuses multi-key commands across slots, which this
        # module would fail SILENTLY open on. Full reasoning: CLUSTER SAFETY in
        # `platform/backend/app/redis_support.py`.
        values = [conn.get(key) for key in keys]
    except Exception as exc:  # noqa: BLE001
        logger.error("Revocation check failed: %s", exc)
        if is_required():
            raise RedisUnavailable(str(exc)) from exc
        return False

    lookup = dict(zip(keys, values))
    if sid and lookup.get(session_key(sid)) is not None:
        return True
    if person_id:
        revoked_after = lookup.get(person_key(person_id))
        if revoked_after is not None:
            if issued_at is None:
                return True
            try:
                return int(issued_at) <= int(revoked_after)
            except (TypeError, ValueError):
                return True
    return False
