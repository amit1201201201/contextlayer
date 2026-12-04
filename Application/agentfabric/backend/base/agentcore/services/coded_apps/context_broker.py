"""Context Helix credentials for coded apps (SDK plan, Phase 2; decided 2026-10-30).

When an app binds a context product, Agent Fabric asks Helix (`/helix/api/v1/app-grants`, with its own key) for a
service account and a grant pinned to the version the stage serves. The secret goes to the coded-apps Key Vault, and
the gateway uses it to reach the product for the app (`/context/{product}`). The app never holds it.

Versions move only when Agent Fabric asks again: binding (UAT) and each PROD promotion (decision 5).
"""
from __future__ import annotations

import os
import time
import uuid

import httpx
from fastapi import HTTPException

from agentcore.services.coded_apps import azure, pipeline

#: client_id -> (access token, monotonic expiry). ponytail: per process; a token is cheap to mint again.
_tokens: dict[str, tuple[str, float]] = {}


def helix_url() -> str:
    return os.getenv("CODED_APPS_HELIX_URL", "http://localhost:8100").rstrip("/")


def _refusal(r: httpx.Response) -> HTTPException:
    try:
        error = (r.json() or {}).get("error") or {}
    except ValueError:
        error = {}
    return HTTPException(status_code=r.status_code if r.status_code < 500 else 502, detail={
        "code": error.get("code") or "context_helix_refused",
        "message": f"Context Helix refused: {error.get('message') or r.text[:200]}",
        "remediation": error.get("remediation")})


async def provision(app, stage: str, product: str, scopes: list[str], person_id) -> dict:
    """A pinned credential for (app, stage, product by name or id): the binding's product_id, pinned_version,
    client_id and secret_ref."""
    body = {"org_id": str(app.org_id), "product": product, "stage": stage, "app_name": app.name,
            "acting_person_id": str(person_id)} | ({"scopes": scopes} if scopes else {})
    async with httpx.AsyncClient(timeout=30) as client:
        r = await client.post(f"{helix_url()}/helix/api/v1/app-grants", json=body,
                              headers={"X-Service-Key": os.getenv("HELIX_APP_GRANT_SERVICE_KEY", "")})
    if r.status_code != 201:
        raise _refusal(r)
    out = r.json()
    secret_ref = pipeline.vault_secret_name(app.id, stage,
                                            f"ctx-{uuid.UUID(out['product_id']).hex[:12]}-{uuid.uuid4().hex[:6]}")
    await azure.set_secret(secret_ref, out["client_secret"])
    return {"product_id": out["product_id"], "product_name": out["product_name"],
            "pinned_version": out["product_version_id"], "client_id": out["client_id"], "secret_ref": secret_ref}


async def release(binding) -> None:
    """Revoke the binding's credential in Helix and drop its secret. Safe to repeat."""
    if not binding.client_id:
        return
    async with httpx.AsyncClient(timeout=30) as client:
        r = await client.delete(f"{helix_url()}/helix/api/v1/app-grants/{binding.client_id}",
                                params={"org_id": str(binding.org_id)},
                                headers={"X-Service-Key": os.getenv("HELIX_APP_GRANT_SERVICE_KEY", "")})
    if r.status_code >= 400:
        raise _refusal(r)
    _tokens.pop(binding.client_id, None)
    if binding.secret_ref:
        await azure.delete_secret(binding.secret_ref)


async def token(binding, *, fresh: bool = False) -> str:
    """An access token for the binding's credential, reused until a minute before it expires."""
    cached = _tokens.get(binding.client_id)
    if cached and cached[1] > time.monotonic() and not fresh:
        return cached[0]
    secret = await azure.get_secret(binding.secret_ref)
    async with httpx.AsyncClient(timeout=30) as client:
        r = await client.post(f"{helix_url()}/v2/oauth/token", data={
            "grant_type": "client_credentials", "client_id": binding.client_id, "client_secret": secret,
            "stage": binding.stage})
    if r.status_code != 200:
        raise _refusal(r)
    got = r.json()
    _tokens[binding.client_id] = (got["access_token"], time.monotonic() + max(60, int(got.get("expires_in", 3600)) - 60))
    return got["access_token"]
