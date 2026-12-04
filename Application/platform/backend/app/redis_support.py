"""Redis for the control plane: one client, two auth modes, one keyspace.

WHY THIS EXISTS. Signing out did not sign anybody out. `POST /auth/logout`
deleted three cookies and returned `{"ok": true}`, and `current_principal`
verified a signature and asked no further questions -- so a token captured
before logout kept working for its full lifetime, and `POST /sessions:revoke`
wrote `platform_sessions.revoked_at` that only `/introspect` ever read. An
administrator revoking a session got a success response and no revocation.

A stateless RS256 token cannot be recalled. The standard answer is a denylist
the verifier consults, and it has to be fast enough to sit on every
authenticated request -- which is Redis, and is why this module exists.

WHAT THIS IS NOT. It is not the source of truth. `platform_sessions` stays
authoritative, exactly as `0001_platform_baseline` says: "Redis mirrors hot
state but Postgres is authoritative, because revocation must be immediate
rather than effective-at-next-login." Redis is the fast path; the row is the
record.

TWO AUTH MODES, ONE VARIABLE. `PLATFORM_REDIS_AUTH_MODE` is the only thing a
deployment changes between a laptop and Azure:

    password   REDIS_PASSWORD. The local default.
    entra      DefaultAzureCredential, streaming, for Azure Managed Redis.
    none       no credential. Warns. For CI and throwaway containers.

Keyed on the MODE, never on whether a password happens to be set: a stale
`PLATFORM_REDIS_PASSWORD` left in a file must not silently decide how a
production process authenticates. AgentFabric learned that one first and its
reasoning is copied here deliberately.

DEFAULTING TO `password`, NOT `entra`. AgentFabric defaults the other way and
it is the wrong default for a first run: with `entra` a plain
`REDIS_HOST=localhost` still tries to fetch a token from an endpoint that does
not resolve offline, which is precisely the wall the old tree hit. A missing
variable should produce the configuration that works on the machine in front of
you and fails visibly when it does not.
"""
from __future__ import annotations

import logging
import os
import time
from typing import Any
from uuid import UUID

logger = logging.getLogger(__name__)

# --------------------------------------------------------------------------
#  The keyspace
# --------------------------------------------------------------------------
# OUTSIDE EVERY PER-SERVICE PREFIX, ON PURPOSE.
#
# Platform WRITES these; Helix and AgentFabric READ them. Caches can and should
# be namespaced per service -- `platform:`, `helix:`, `agentcore:` -- but a
# revocation key behind one of those prefixes is a key the other two will look
# for and never find, forever, without raising anything. The failure is silent
# and it is a security failure, so this vocabulary is fixed and shared.
#
# Any change here must be made in all three services in the same commit.
# `contextlayer/core/app/redis_support.py` carries the same two functions and
# `tests/test_revocation_keys.py` asserts the strings still agree.
REVOKED_AFTER_PERSON = "auth:revoked_after:person:{person_id}"
REVOKED_SESSION = "auth:revoked:sid:{sid}"

# ---------------------------------------------------------------------------
#  CLUSTER SAFETY -- why there is no MGET, no multi-key DEL, and no MULTI here
# ---------------------------------------------------------------------------
# Azure Managed Redis is clustered. Its proxy routes SINGLE-key commands to the
# right shard transparently, but it cannot split a command that names several
# keys at once, so it refuses those outright:
#
#     CROSSSLOT Keys in request don't hash to the same slot
#
# None of the key pairs in this module ever share a slot: person vs session,
# credential-counter vs IP-counter. So `MGET a b`, `DEL a b` and a default
# `pipeline()` (which wraps the batch in MULTI/EXEC, single-slot only) all fail
# on every call. `pipeline(transaction=False)` is fine -- each command routes
# independently.
#
# THE FAILURES ARE SILENT, which is why this note exists. Every call site here
# catches and fails open: revocation checks would pass everyone, and login
# throttling would never fire, with nothing but a log line per request to say
# so. Verified against the live endpoint, not assumed.
#
# Hash tags (`auth:{revocation}:...`) would force one slot, but they would
# change the shared vocabulary above that Helix and AgentFabric read, and would
# herd every revocation in the estate onto one node. Extra round trips on
# two-key lookups is the cheaper half of that trade, and behaves identically on
# a standalone Redis.

#: A refresh token that has already been spent. Platform-only -- the products
#: never see refresh tokens -- so this one stays inside the control plane's
#: own namespace rather than the shared `auth:` vocabulary above.
REFRESH_USED = "platform:auth:refresh:used:{jti}"

#: Failed sign-in counters. Two of them, because they answer different
#: questions: one address under attack, and one source attacking many.
FAIL_CRED = "platform:auth:fail:cred:{email}"
FAIL_IP = "platform:auth:fail:ip:{ip}"


def person_key(person_id: str | UUID) -> str:
    """Every token for this human, issued at or before the stored timestamp."""
    return REVOKED_AFTER_PERSON.format(person_id=str(person_id))


def session_key(sid: str | UUID) -> str:
    """One session, for 'sign out this device' without ending the others."""
    return REVOKED_SESSION.format(sid=str(sid))


# --------------------------------------------------------------------------
#  Configuration
# --------------------------------------------------------------------------
_TRUE = {"1", "true", "yes", "on"}


def _env(name: str, default: str = "") -> str:
    return (os.environ.get(name) or default).strip()


def auth_mode() -> str:
    """`password` | `entra` | `none`. Anything unrecognised is `password`."""
    mode = _env("PLATFORM_REDIS_AUTH_MODE", "password").lower()
    return mode if mode in {"password", "entra", "none"} else "password"


def is_enabled() -> bool:
    """Redis off by default until a host is named.

    An unset host means the control plane runs exactly as it does today rather
    than failing to start, which keeps this change deployable in one step
    instead of requiring Redis to exist first.
    """
    return bool(_env("PLATFORM_REDIS_HOST"))


def is_required() -> bool:
    """Whether an unreachable Redis should REFUSE requests rather than allow.

    THE DELIBERATE CHOICE, stated rather than defaulted by accident.

    False (the default) fails OPEN: if Redis cannot be reached, the revocation
    check cannot run and the request proceeds on its signature alone. That is
    the pre-Redis behaviour, so a Redis outage degrades to what the platform
    does today rather than locking every user out of every product at once --
    Redis here is a single node, not a replicated tier.

    Set true where a missed revocation is worse than an outage. Then an
    unreachable Redis is a 503 and nothing authenticates.

    Either way the failure is logged at ERROR. The failure mode that hurts is
    the one nobody chose.
    """
    return _env("PLATFORM_REDIS_REQUIRED", "false").lower() in _TRUE


# --------------------------------------------------------------------------
#  The client
# --------------------------------------------------------------------------
_client: Any = None
_client_signature: tuple[Any, ...] | None = None


def _credential_provider() -> Any:
    """The Entra provider, or None for password/none mode.

    `azure-identity` is imported HERE rather than at module scope so that
    `password` mode never pays for it and the control plane does not gain a
    hard Azure dependency to run on a laptop.
    """
    if auth_mode() != "entra":
        return None
    try:
        from azure.identity import DefaultAzureCredential
        from redis.credentials import CredentialProvider
    except ImportError as exc:  # noqa: BLE001
        raise RuntimeError(
            "PLATFORM_REDIS_AUTH_MODE=entra needs azure-identity installed. "
            "Install it, or set PLATFORM_REDIS_AUTH_MODE=password."
        ) from exc

    scope = _env("PLATFORM_REDIS_ENTRA_SCOPE", "https://redis.azure.com/.default")
    object_id = _env("PLATFORM_REDIS_ENTRA_OBJECT_ID")

    class _EntraProvider(CredentialProvider):
        """Username is the object id; password is a freshly-minted token.

        Deliberately simpler than AgentFabric's streaming provider: this client
        issues short single commands, so fetching on connect is enough.
        `DefaultAzureCredential` caches the token itself and returns the same
        one until it nears expiry, so this is not a token request per call.
        """

        def __init__(self) -> None:
            self._cred = DefaultAzureCredential(exclude_interactive_browser_credential=True)

        def get_credentials(self) -> tuple[str, str]:
            token = self._cred.get_token(scope).token
            return (object_id, token)

    return _EntraProvider()


def client() -> Any:
    """The shared client, or None when Redis is not configured.

    Cached on the resolved configuration rather than created per call, and
    rebuilt when that configuration changes -- so a test can repoint it without
    a process restart.
    """
    global _client, _client_signature

    if not is_enabled():
        return None

    mode = auth_mode()
    signature = (
        mode,
        _env("PLATFORM_REDIS_HOST"),
        _env("PLATFORM_REDIS_PORT", "6379"),
        _env("PLATFORM_REDIS_DB", "0"),
        _env("PLATFORM_REDIS_SSL", "false"),
    )
    if _client is not None and _client_signature == signature:
        return _client

    from redis.asyncio import Redis

    kwargs: dict[str, Any] = {
        "host": _env("PLATFORM_REDIS_HOST"),
        "port": int(_env("PLATFORM_REDIS_PORT", "6379")),
        "db": int(_env("PLATFORM_REDIS_DB", "0")),
        "ssl": _env("PLATFORM_REDIS_SSL", "false").lower() in _TRUE,
        # Bounded, because this sits on the authentication path. A Redis that
        # hangs must not hang every request behind it; it must fail fast enough
        # for the is_required() decision to be the thing that decides.
        "socket_connect_timeout": 2,
        "socket_timeout": 2,
        "decode_responses": True,
    }

    if mode == "entra":
        kwargs["credential_provider"] = _credential_provider()
    elif mode == "password":
        password = _env("PLATFORM_REDIS_PASSWORD")
        if password:
            kwargs["password"] = password
        else:
            logger.warning(
                "PLATFORM_REDIS_AUTH_MODE=password but PLATFORM_REDIS_PASSWORD "
                "is empty -- connecting unauthenticated."
            )
    else:
        logger.warning("PLATFORM_REDIS_AUTH_MODE=none -- connecting unauthenticated.")

    _client = Redis(**kwargs)
    _client_signature = signature
    logger.info(
        "Redis configured: host=%s mode=%s ssl=%s",
        kwargs["host"], mode, kwargs["ssl"],
    )
    return _client


async def ping() -> bool:
    """For the readiness probe and for saying so at boot."""
    conn = client()
    if conn is None:
        return False
    try:
        return bool(await conn.ping())
    except Exception as exc:  # noqa: BLE001
        logger.error("Redis ping failed: %s", exc)
        return False


# --------------------------------------------------------------------------
#  Revocation
# --------------------------------------------------------------------------
class RedisUnavailable(RuntimeError):
    """Raised only when PLATFORM_REDIS_REQUIRED=true and Redis cannot answer."""


async def revoke_person(person_id: str | UUID, ttl_seconds: int) -> bool:
    """Every token issued to this person at or before now stops working.

    The stored value is a UNIX SECOND, and the comparison downstream is
    `iat <= revoked_after`. Storing "now" rather than a token id is what makes
    one write cover every token the person holds -- including the ones on other
    devices, which is what signing out is usually taken to mean.

    `ttl_seconds` should be the REFRESH lifetime, not the access lifetime: the
    key has to outlive the longest-lived credential it invalidates, or an
    expired key silently un-revokes a refresh token that is still valid.

    Returns False when Redis is not configured or not reachable, so the caller
    can decide whether that is acceptable. Never raises for an outage -- the
    sign-out path must still clear cookies.
    """
    conn = client()
    if conn is None:
        return False
    try:
        await conn.setex(person_key(person_id), max(1, int(ttl_seconds)), str(int(time.time())))
        return True
    except Exception as exc:  # noqa: BLE001
        # A logout that could not be recorded is a REAL failure, not a warning:
        # the person believes they are signed out and their token still works.
        logger.error("Could not record revocation for person %s: %s", person_id, exc)
        return False


async def revoke_session(sid: str | UUID, ttl_seconds: int) -> bool:
    """One session, leaving the person's other sessions alone."""
    conn = client()
    if conn is None:
        return False
    try:
        await conn.setex(session_key(sid), max(1, int(ttl_seconds)), "1")
        return True
    except Exception as exc:  # noqa: BLE001
        logger.error("Could not record revocation for session %s: %s", sid, exc)
        return False


# --------------------------------------------------------------------------
#  Refresh-token rotation
# --------------------------------------------------------------------------
async def consume_refresh(jti: str, ttl_seconds: int) -> bool:
    """Spend this refresh token. False means it was ALREADY spent.

    `SET NX` is the whole mechanism, and it is atomic on purpose: two requests
    arriving with the same token in the same millisecond must not both succeed,
    or a race is a way to launder a stolen token past the check. Exactly one
    gets the key; the other is told it is a replay.

    ROTATION WITHOUT REUSE DETECTION IS NOT ROTATION. `refresh` already minted
    a new pair each time, but the old token stayed valid, so a stolen refresh
    token could be replayed forever alongside the victim's and nothing would
    ever notice. What makes rotation a security control is that spending a
    token twice is DETECTABLE -- and the second attempt tells you a copy
    exists, which is the only signal you get.

    Returns True when Redis is not configured: without a store there is no way
    to tell a replay from a first use, and refusing every refresh would sign
    everybody out rather than protect them.
    """
    conn = client()
    if conn is None or not jti:
        return True
    try:
        # nx=True -> only sets if absent. The return value IS the answer.
        return bool(await conn.set(REFRESH_USED.format(jti=jti), "1",
                                   ex=max(1, int(ttl_seconds)), nx=True))
    except Exception as exc:  # noqa: BLE001
        logger.error("Refresh reuse check failed for jti %s: %s", jti, exc)
        return True


# --------------------------------------------------------------------------
#  Sign-in throttling
# --------------------------------------------------------------------------
def _int(name: str, default: int) -> int:
    try:
        return int(_env(name, str(default)))
    except ValueError:
        return default


def throttle_window() -> int:
    return _int("PLATFORM_LOGIN_FAIL_WINDOW", 900)


def throttle_max_cred() -> int:
    return _int("PLATFORM_LOGIN_FAIL_MAX", 10)


def throttle_max_ip() -> int:
    return _int("PLATFORM_LOGIN_FAIL_MAX_IP", 50)


async def is_throttled(email: str, ip: str | None) -> int:
    """Seconds to wait, or 0 to proceed.

    TWO COUNTERS, because they catch different attacks. The per-credential one
    stops a password being guessed; the per-IP one stops one source working
    through many addresses, which the first would never see because each
    address stays under its own limit.

    `platform_credentials.failed_attempts` cannot do this. It is incremented
    and reset and never read, and being a column it has no window -- ten
    failures spread over a year look identical to ten in a minute. A counter
    with a TTL is the difference between a lockout and a rate limit.

    Fails OPEN. A Redis outage must not become an inability to sign in.
    """
    conn = client()
    if conn is None:
        return 0
    keys = [FAIL_CRED.format(email=(email or "").lower())]
    if ip:
        keys.append(FAIL_IP.format(ip=ip))
    try:
        # One GET per key, not MGET -- see CLUSTER SAFETY at the top. Failing
        # that here returns 0, i.e. throttling silently off.
        values = [await conn.get(key) for key in keys]
    except Exception as exc:  # noqa: BLE001
        logger.error("Throttle read failed: %s", exc)
        return 0

    limits = [throttle_max_cred(), throttle_max_ip()]
    for key, value, limit in zip(keys, values, limits):
        if value is not None and int(value) >= limit:
            try:
                ttl = await conn.ttl(key)
            except Exception:  # noqa: BLE001
                ttl = throttle_window()
            return max(1, int(ttl))
    return 0


async def record_failure(email: str, ip: str | None) -> None:
    """One more failed attempt against this address and this source.

    The expiry is set only when the counter is created (`== 1`), which makes
    the window SLIDING FROM THE FIRST failure rather than the last. Refreshing
    the TTL on every attempt would let a patient attacker hold a victim locked
    out indefinitely by failing once per window -- turning a protection into
    the denial of service it was meant to prevent.
    """
    conn = client()
    if conn is None:
        return
    window = throttle_window()
    try:
        # `transaction=False` is load-bearing: MULTI/EXEC is single-slot only,
        # so the default silently records nothing. See CLUSTER SAFETY at the
        # top. Nothing here needs atomicity -- the counters are independent and
        # `EXPIRE NX` is idempotent.
        pipe = conn.pipeline(transaction=False)
        for key in (FAIL_CRED.format(email=(email or "").lower()),
                    *( [FAIL_IP.format(ip=ip)] if ip else [] )):
            pipe.incr(key)
            pipe.expire(key, window, nx=True)
        await pipe.execute()
    except Exception as exc:  # noqa: BLE001
        logger.error("Could not record a failed sign-in: %s", exc)


async def clear_failures(email: str, ip: str | None) -> None:
    """A correct password ends the streak for that address.

    The IP counter is cleared too: a shared office address would otherwise
    accumulate other people's typos until everybody behind it is throttled.
    """
    conn = client()
    if conn is None:
        return
    keys = [FAIL_CRED.format(email=(email or "").lower())]
    if ip:
        keys.append(FAIL_IP.format(ip=ip))
    try:
        # One DEL per key -- `DEL a b` is multi-key. See CLUSTER SAFETY at the
        # top; failing here throttles a user who just signed in correctly.
        for key in keys:
            await conn.delete(key)
    except Exception as exc:  # noqa: BLE001
        logger.error("Could not clear sign-in failures: %s", exc)


#: HOW MANY REVOCATION CHECKS DID NOT RUN. The audit's remediation for the
#: fail-open default is "monitor the ERROR", and a log line is only monitorable
#: if somebody is already grepping for it. A counter can be scraped, alerted on,
#: and read from a health endpoint -- and it answers the question that matters
#: after an incident: for how many requests was revocation not actually
#: enforced? A log that rotated away cannot answer that.
#:
#: Deliberately NOT reset by a successful check. It is a cumulative count of
#: requests served without the guarantee, which is what an operator needs; a
#: gauge that clears itself would hide a Redis that flaps.
_unchecked_revocations = 0
_unchecked_last_reason: str | None = None
_unchecked_last_log = 0.0

#: One line per minute, not one per request. On a busy deployment the honest
#: signal drowns in its own repetition, and a log that costs more than the
#: request it describes gets switched off.
_UNCHECKED_LOG_EVERY_S = 60.0


def _revocation_unchecked(reason: str) -> None:
    """Record that a revocation check could not run. Never raises."""
    global _unchecked_revocations, _unchecked_last_reason, _unchecked_last_log
    _unchecked_revocations += 1
    _unchecked_last_reason = reason
    now = time.monotonic()
    if now - _unchecked_last_log >= _UNCHECKED_LOG_EVERY_S:
        _unchecked_last_log = now
        logger.error(
            "REVOCATION NOT ENFORCED (%s). %d request(s) so far have been "
            "served without checking whether the token was recalled. Set "
            "PLATFORM_REDIS_REQUIRED=true to refuse instead, once Redis is "
            "replicated enough that refusing is the smaller outage.",
            reason, _unchecked_revocations)


def revocation_health() -> dict[str, object]:
    """What a monitor should look at. Cheap enough to call per scrape."""
    return {
        "redis_configured": client() is not None,
        "fail_closed": is_required(),
        "unchecked_revocations": _unchecked_revocations,
        "last_reason": _unchecked_last_reason,
    }


async def is_revoked(person_id: str | None, sid: str | None, issued_at: int | None) -> bool:
    """Whether this token has been recalled. One round trip, no scan.

    Both checks are pipelined into a single call because this runs on every
    authenticated request and two sequential round trips would double the cost
    of the whole authentication path.

    `issued_at` missing means the token predates the `iat` claim; such a token
    cannot be compared and is treated as REVOKED whenever a revocation exists
    for the person. Failing the other way would let an old token shape opt out
    of revocation entirely.
    """
    conn = client()
    if conn is None:
        # NOT CONFIGURED IS NOT THE SAME AS NOT REVOKED, and this branch used
        # to say it was -- silently, with no log and without consulting
        # `is_required()`. That made `PLATFORM_REDIS_REQUIRED=true` a promise
        # the code did not keep: an operator who set it believed every request
        # was checked, and turning Redis OFF (rather than breaking it) walked
        # past the requirement without a single line anywhere. The `except`
        # below has always honoured the flag; this path never reached it,
        # because it returns before the try.
        #
        # Same rule as the failure below, for the same reason: if the
        # deployment says revocation is required, a check that cannot run is a
        # refusal, not a pass.
        _revocation_unchecked("redis is not configured")
        if is_required():
            raise RedisUnavailable(
                "PLATFORM_REDIS_REQUIRED=true but Redis is not configured, so "
                "revocation cannot be checked")
        return False

    keys = []
    if person_id:
        keys.append(person_key(person_id))
    if sid:
        keys.append(session_key(sid))
    if not keys:
        return False

    try:
        # One GET per key, not MGET -- see CLUSTER SAFETY at the top.
        values = [await conn.get(key) for key in keys]
    except Exception as exc:  # noqa: BLE001
        _revocation_unchecked(f"redis did not answer: {exc}")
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
