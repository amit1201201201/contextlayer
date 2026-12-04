"""`cloud-iam` — sign in to Azure PostgreSQL with a short-lived Entra token instead of a
password, via a service principal (tenant id + client id + client secret).

A client secret is never sent to PostgreSQL: it is exchanged with Entra ID for an access
token, and the TOKEN is used in the password position.

    tenant + client id + client secret --> Entra ID --> access token (~60 min)
                 (stored, encrypted)                          |
                                                                v  as the password
                                                        Azure PostgreSQL

Two properties this file holds:

* The authority is chosen from a fixed table, never free text — a free-text authority host
  would let a request forge a POST of the client secret to an attacker-chosen host.
* `tenant_id` is matched against a strict pattern and percent-encoded, so it cannot escape
  its URL path segment.
"""
from __future__ import annotations

import re
import threading
import time
from typing import Any
from urllib.parse import quote

import httpx

from .errors import AuthFailed, NotSupported

#: Fixed set. `azure` is the public cloud; the others are the documented Microsoft
#: sovereign-cloud endpoints. Sovereign clouds get a table entry, not a text box.
AUTHORITIES = {
    "azure": "https://login.microsoftonline.com",
    "azure-us-gov": "https://login.microsoftonline.us",
    "azure-china": "https://login.chinacloudapi.cn",
}

#: The resource Azure Database for PostgreSQL accepts tokens for. Not configurable: a wrong
#: scope yields a token the database rejects with an opaque authentication failure.
AZURE_PG_SCOPE = "https://ossrdbms-aad.database.windows.net/.default"

#: The resource Azure SQL Database / SQL Managed Instance accepts tokens for. Also used by
#: on-prem SQL Server once it is registered with Entra (Azure Arc), which is the only other
#: case an Entra token can be presented to a SQL Server connection at all.
AZURE_SQL_SCOPE = "https://database.windows.net/.default"

#: A GUID or a verified-domain tenant name. Deliberately excludes `/`, `:` and `@`.
TENANT_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}")

#: Refresh this long before the token actually expires, so a token does not expire mid-call.
EXPIRY_MARGIN_SECONDS = 300

_CACHE: dict[tuple[str, str, str, str], tuple[str, float]] = {}
_LOCK = threading.Lock()


def _now() -> float:
    return time.monotonic()


def clear_cache() -> None:
    """For tests, and for a connection whose secret has just been rotated."""
    with _LOCK:
        _CACHE.clear()


def _require(values: dict[str, Any], key: str) -> str:
    v = str(values.get(key) or "").strip()
    if not v:
        raise AuthFailed(
            f"cloud-iam needs {key!r}. Azure Database for PostgreSQL with Microsoft Entra "
            "ID requires a tenant id, a client id and a client secret."
        )
    return v


def fetch_azure_token(
    values: dict[str, Any], *, client: httpx.Client | None = None, scope: str = AZURE_PG_SCOPE
) -> str:
    """Client-credentials grant against Entra ID. Returns the access token.

    Cached per (authority, tenant, client id, scope) until `EXPIRY_MARGIN_SECONDS` before
    expiry. The cache key excludes the secret on purpose: a rotated secret must not be keyed
    separately and quietly leave the old token in play — `clear_cache()` is the rotation path.
    Scope is part of the key because a token minted for one resource (Postgres) is not valid
    for another (SQL Database) even from the same tenant and client id — reusing it would not
    fail loudly here, it would fail opaquely at the database, minutes later.
    """
    cloud = str(values.get("cloud") or "azure").strip().lower()
    if cloud not in AUTHORITIES:
        raise NotSupported(
            "cloud_iam", f"unknown cloud {cloud!r}; expected one of {sorted(AUTHORITIES)}."
        )

    tenant = _require(values, "tenant_id")
    if not TENANT_RE.fullmatch(tenant):
        raise AuthFailed(
            f"{tenant!r} is not a tenant id. Expected a GUID or a verified domain name; a "
            "value containing '/' or ':' would rewrite the token request URL."
        )
    client_id = _require(values, "client_id")
    secret = _require(values, "client_secret")

    key = (cloud, tenant, client_id, scope)
    with _LOCK:
        hit = _CACHE.get(key)
        if hit and hit[1] > _now():
            return hit[0]

    url = f"{AUTHORITIES[cloud]}/{quote(tenant, safe='')}/oauth2/v2.0/token"
    owned = client is None
    http = client or httpx.Client(timeout=15.0)
    try:
        resp = http.post(url, data={
            "grant_type": "client_credentials",
            "client_id": client_id,
            "client_secret": secret,
            "scope": scope,
        })
    except httpx.HTTPError as exc:
        raise AuthFailed(f"could not reach {AUTHORITIES[cloud]}: {exc}") from exc
    finally:
        if owned:
            http.close()

    if resp.status_code != 200:
        try:
            body = resp.json()
            detail = body.get("error_description") or body.get("error") or ""
        except Exception:  # noqa: BLE001
            detail = ""
        raise AuthFailed(
            f"Entra ID refused the client credentials (HTTP {resp.status_code}). "
            f"{str(detail)[:300]}"
        )

    body = resp.json()
    token = body.get("access_token")
    if not token:
        raise AuthFailed("Entra ID returned no access_token.")

    ttl = int(body.get("expires_in") or 3600)
    with _LOCK:
        _CACHE[key] = (token, _now() + max(ttl - EXPIRY_MARGIN_SECONDS, 30))
    return token
