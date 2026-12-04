"""What every runtime call shares: where the platform's gateway is, the app's key, and retries with back-off.

Standard library only, so an app adds no dependencies by using `agenthelix.llm` and friends. The platform (or
`helix dev`) sets HELIX_LLM_BASE_URL and HELIX_API_KEY; nothing here needs configuring.
"""
from __future__ import annotations

import json
import os
import random
import time
import urllib.error
import urllib.request

RETRY = {429, 500, 502, 503, 504}   # throttled, or the platform/model briefly unavailable


class HelixError(Exception):
    """A refused or failed platform call. `status` is the HTTP status (0 when the gateway could not be reached)."""

    def __init__(self, status: int, message: str, code: str | None = None):
        super().__init__(message)
        self.status, self.code = status, code


def _managed_identity() -> bool:
    """Running in Container Apps with HELIX_TOKEN_AUDIENCE set: trade the app's identity for a short app token."""
    return bool(os.environ.get("HELIX_TOKEN_AUDIENCE") and os.environ.get("IDENTITY_ENDPOINT")
                and os.environ.get("IDENTITY_HEADER"))


def configured() -> bool:
    return bool(os.environ.get("HELIX_LLM_BASE_URL") and (os.environ.get("HELIX_API_KEY") or _managed_identity()))


_app_token: dict = {}


def _exchanged(base: str) -> str:
    """A 15-minute app token for this app's managed identity, reused until a minute before it expires (Phase 4)."""
    if _app_token.get("until", 0) > time.monotonic():
        return _app_token["value"]
    query = {"resource": os.environ["HELIX_TOKEN_AUDIENCE"], "api-version": "2019-08-01"} | (
        {"client_id": os.environ["AZURE_CLIENT_ID"]} if os.environ.get("AZURE_CLIENT_ID") else {})
    from urllib.parse import urlencode

    req = urllib.request.Request(f"{os.environ['IDENTITY_ENDPOINT']}?{urlencode(query)}",
                                 headers={"X-IDENTITY-HEADER": os.environ["IDENTITY_HEADER"]})
    with urllib.request.urlopen(req, timeout=30) as r:  # noqa: S310 -- Container Apps' own identity endpoint
        identity_token = json.loads(r.read())["access_token"]
    got = request("POST", "/token", {"grant_type": "urn:ietf:params:oauth:grant-type:token-exchange",
                                     "subject_token": identity_token}, base=base, key="")
    _app_token.update(value=got["access_token"], until=time.monotonic() + max(60, int(got["expires_in"]) - 60))
    return _app_token["value"]


def _config() -> tuple[str, str]:
    if not configured():
        raise HelixError(0, "HELIX_LLM_BASE_URL and HELIX_API_KEY are not set: run the app with `helix dev`, or "
                            "deploy it (the platform sets both)")
    base = os.environ["HELIX_LLM_BASE_URL"].rstrip("/")
    # The managed identity wins when there is one: no long-lived secret is used even where one is still injected.
    return base, _exchanged(base) if _managed_identity() else os.environ["HELIX_API_KEY"]


def _refusal(exc: urllib.error.HTTPError) -> HelixError:
    try:
        error = json.loads(exc.read() or b"{}").get("error") or {}
    except ValueError:
        error = {}
    return HelixError(exc.code, error.get("message") or f"HTTP {exc.code}", error.get("code"))


def _wait(attempt: int, retry_after: str | None) -> float:
    if retry_after and retry_after.isdigit():
        return min(float(retry_after), 30.0)
    return min(8.0, 0.5 * 2 ** attempt) * (0.5 + random.random())   # 0.5, 1, 2, 4 s, with jitter


def request(method: str, path: str, body: dict | None = None, *, stream: bool = False, attempts: int = 4,
            timeout: float = 120, base: str | None = None, key: str | None = None):
    """JSON in, JSON out (or the open response when `stream`). Retries throttling, 5xx and connection errors;
    any other refusal raises HelixError at once with the platform's own message. `base`/`key` call another
    Helix service that answers in the same shape (Context Helix) instead of the gateway."""
    base, key = (base.rstrip("/"), key) if base else _config()
    data = json.dumps(body).encode() if body is not None else None
    for attempt in range(attempts):
        headers = {"Content-Type": "application/json", "User-Agent": "agenthelix-sdk"}
        if key:
            headers["Authorization"] = f"Bearer {key}"
        req = urllib.request.Request(f"{base}{path}", data=data, method=method, headers=headers)
        try:
            response = urllib.request.urlopen(req, timeout=timeout)  # noqa: S310 -- the platform's own URL
            return response if stream else json.loads(response.read() or b"{}")
        except urllib.error.HTTPError as exc:
            refusal = _refusal(exc)
            # A used-up daily quota resets at midnight: waiting and retrying would only hold the caller up.
            if exc.code not in RETRY or refusal.code == "quota_exceeded" or attempt == attempts - 1:
                raise refusal from None
            delay = _wait(attempt, exc.headers.get("Retry-After"))
        except (urllib.error.URLError, TimeoutError, ConnectionError) as exc:
            if attempt == attempts - 1:
                raise HelixError(0, f"cannot reach the platform at {base}: {exc}") from None
            delay = _wait(attempt, None)
        time.sleep(delay)
    raise AssertionError("unreachable")
