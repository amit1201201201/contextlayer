"""`gcp-iam` — sign in to Google Cloud SQL with a short-lived OAuth2 access
token instead of a password, via Cloud SQL IAM database authentication.

Google's mechanism accepts a Cloud IAM identity's OAuth2 access token, scoped
to `sqlservice.login`, in the password position — the database username is a
separate, ordinary config field naming the IAM identity being connected as
(the operator's own service account email), not something this module derives
on the identity's behalf. Credentials come from an explicit service account
key (a JSON blob, the GCP analogue of Azure's client secret) or from
Application Default Credentials — a GKE Workload Identity binding, a Cloud Run
service identity — when no key is supplied. That single call already covers
both cases, the same reason `aws_iam.py` is one auth method rather than
Azure's `cloud_iam`/`managed_identity` split.
"""
from __future__ import annotations

import json
import threading
import time
from typing import Any

from .errors import AuthFailed

#: The scope Cloud SQL IAM database authentication actually checks. Not
#: `sqlservice.admin` or `cloud-platform` — a token minted for either of those
#: is valid for the Cloud SQL Admin API but rejected by the database itself,
#: which is the failure that looks exactly like a wrong password.
SCOPE = "https://www.googleapis.com/auth/sqlservice.login"

#: Google access tokens are conventionally valid one hour. A fixed,
#: conservative estimate is used rather than reading `credentials.expiry`
#: precisely — that field's timezone-awareness has changed between
#: google-auth versions, and a naive/aware datetime subtraction bug here would
#: raise on every token fetch rather than merely refreshing a little early.
ASSUMED_TOKEN_TTL_SECONDS = 3600
EXPIRY_MARGIN_SECONDS = 300

_CACHE: dict[str, tuple[str, float]] = {}
_LOCK = threading.Lock()


def _now() -> float:
    return time.monotonic()


def clear_cache() -> None:
    """For tests, and for a connection whose service account key has just been rotated."""
    with _LOCK:
        _CACHE.clear()


def _cache_key(values: dict[str, Any]) -> str:
    raw = values.get("service_account_json")
    if not raw:
        return "ambient"
    try:
        return str(json.loads(raw).get("client_email") or "explicit")
    except (TypeError, ValueError):
        return "explicit"


def fetch_gcp_token(values: dict[str, Any]) -> str:
    """Mint (or reuse a cached) OAuth2 access token for Cloud SQL IAM DB auth."""
    key = _cache_key(values)
    with _LOCK:
        hit = _CACHE.get(key)
        if hit and hit[1] > _now():
            return hit[0]

    try:
        import google.auth
        import google.auth.transport.requests
    except ImportError as exc:  # pragma: no cover - deployment dependent
        raise AuthFailed(
            "GCP IAM authentication requires google-auth. Install the connectors extra."
        ) from exc

    raw = values.get("service_account_json")
    if raw:
        from google.oauth2 import service_account

        try:
            info = json.loads(raw)
        except (TypeError, ValueError) as exc:
            raise AuthFailed("service_account_json is not valid JSON.") from exc
        credentials = service_account.Credentials.from_service_account_info(
            info, scopes=[SCOPE]
        )
    else:
        credentials, _project = google.auth.default(scopes=[SCOPE])

    try:
        credentials.refresh(google.auth.transport.requests.Request())
    except Exception as exc:  # noqa: BLE001
        raise AuthFailed(f"Google could not mint an access token: {exc}") from exc

    token = credentials.token
    if not token:
        raise AuthFailed("Google returned no access token.")

    with _LOCK:
        _CACHE[key] = (token, _now() + ASSUMED_TOKEN_TTL_SECONDS - EXPIRY_MARGIN_SECONDS)
    return token
