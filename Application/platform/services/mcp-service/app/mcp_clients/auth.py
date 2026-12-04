"""Minting the bearer, instead of storing one.

**Why a stored token is the wrong shape.** The obvious way to register a
governed MCP server is to paste a bearer token into the `headers` map, which is
already Key Vault backed. It works for an hour. Helix issues
client-credentials tokens with a TTL, and every other governed server does too —
so a registration made on Monday is a server that has been silently returning
`401` since Monday afternoon, and the failure surfaces as "the MCP server stopped
working" with nothing in the registry to explain it.

Worse, it is a credential frozen at registration time: revoking the grant behind
that token does not revoke the row, so the catalogue keeps advertising a server
whose access was withdrawn.

**So the registry stores the client credentials and this mints the token.** Each
connection gets a fresh one; a revoked or expired grant fails at the next mint,
which is where an operator can see it. The credentials themselves live in Key
Vault like every other secret here — this module never writes them anywhere and
never logs them.

**Cached, with a margin.** A token is reused until shortly before it expires, so
listing twelve tools does not mint twelve tokens. The margin matters: minting a
token that expires in four seconds and then spending six on a governed answer
produces a `401` on a request that was authorised when it started.
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any

import httpx

logger = logging.getLogger(__name__)

#: Refresh this long before expiry. A governed answer can take a minute; a token
#: that expires mid-call fails a request that was valid when it was made.
EXPIRY_MARGIN_SECONDS = 120

#: Assumed lifetime when a token endpoint does not say. Deliberately short: a
#: wrong guess that is too long produces intermittent 401s that look like a
#: flaky server, and a wrong guess that is too short costs one extra mint.
DEFAULT_TTL_SECONDS = 900

_cache: dict[str, tuple[str, float]] = {}
_lock = asyncio.Lock()


def _key(auth: dict[str, Any]) -> str:
    """Cache key. Includes the client id and the endpoint, NEVER the secret.

    A secret in a dictionary key is a secret in every stack trace and every heap
    dump that dictionary appears in.
    """
    return f"{auth.get('token_url')}|{auth.get('client_id')}|{auth.get('scope', '')}"


async def bearer_for(auth: dict[str, Any]) -> str | None:
    """A live access token for this auth block, minted or cached.

    Returns `None` when the block is not something we can mint from — an unknown
    `type`, or missing credentials — so the caller connects without an
    `Authorization` header and the server's own refusal explains the problem.
    Raising here would report an auth misconfiguration as a transport failure.
    """
    if not isinstance(auth, dict):
        return None
    kind = str(auth.get("type") or "").strip().lower()
    if kind not in ("oauth_client_credentials", "client_credentials"):
        if kind in ("bearer", "static"):
            # Still supported, and still a bad idea — but a server that only
            # issues long-lived tokens should not be unregisterable.
            return str(auth.get("token") or "") or None
        return None

    token_url = str(auth.get("token_url") or "")
    client_id = str(auth.get("client_id") or "")
    client_secret = str(auth.get("client_secret") or "")
    if not (token_url and client_id and client_secret):
        return None

    key = _key(auth)
    now = time.time()

    cached = _cache.get(key)
    if cached and cached[1] > now:
        return cached[0]

    async with _lock:
        # Re-checked under the lock: twelve concurrent tool listings would
        # otherwise all miss the cache and mint twelve tokens, which some
        # providers rate-limit and all of them audit.
        cached = _cache.get(key)
        if cached and cached[1] > now:
            return cached[0]

        payload = {
            "grant_type": "client_credentials",
            "client_id": client_id,
            "client_secret": client_secret,
        }
        if auth.get("scope"):
            payload["scope"] = auth["scope"]

        try:
            async with httpx.AsyncClient(timeout=20.0) as client:
                response = await client.post(token_url, json=payload)
                if response.status_code >= 400:
                    # Form encoding is what RFC 6749 specifies; JSON is what
                    # several platforms (Helix included) accept. Trying both
                    # rather than picking one means a registration does not fail
                    # over a body format the operator cannot see.
                    response = await client.post(token_url, data=payload)
                response.raise_for_status()
                body = response.json()
        except httpx.HTTPError as exc:
            # No secret in the message, deliberately: this string reaches logs
            # and, through the connection error, a user-facing surface.
            logger.warning(
                "Could not mint a token from %s for client %s: %s",
                token_url, client_id, exc)
            return None

        token = str(body.get("access_token") or "")
        if not token:
            logger.warning("Token endpoint %s returned no access_token.", token_url)
            return None

        try:
            ttl = int(body.get("expires_in") or DEFAULT_TTL_SECONDS)
        except (TypeError, ValueError):
            ttl = DEFAULT_TTL_SECONDS
        _cache[key] = (token, now + max(30, ttl - EXPIRY_MARGIN_SECONDS))
        return token


async def apply(headers: dict[str, str], auth: dict[str, Any] | None) -> dict[str, str]:
    """Return `headers` with an `Authorization` added, when one can be minted.

    An explicit `Authorization` already in `headers` WINS. Somebody who set one
    by hand meant it, and silently replacing it would make a deliberate override
    look like a broken mint.
    """
    if not auth:
        return headers
    if any(k.lower() == "authorization" for k in headers):
        return headers
    token = await bearer_for(auth)
    if not token:
        return headers
    return {**headers, "Authorization": f"Bearer {token}"}


def forget(auth: dict[str, Any]) -> None:
    """Drop a cached token — called when a call comes back `401`.

    Without this a rotated secret keeps failing until the cached token's own
    expiry, which is exactly the window in which somebody is trying to fix it.
    """
    _cache.pop(_key(auth), None)
