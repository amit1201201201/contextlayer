"""Grants for coded apps, issued to Agent Fabric (SDK plan, Phase 2; app_grant_routes).

Only Agent Fabric's key opens the route, and Helix still decides for the developer named as the acting person: they
need Helix access in the product's organisation and must reach the product's workspace through their own scope
paths. No database: the session, the control plane and the share are stand-ins.
"""
from __future__ import annotations

import uuid
from contextlib import contextmanager
from types import SimpleNamespace

import pytest

ORG, PRODUCT, PERSON, PRINCIPAL = (uuid.uuid4() for _ in range(4))
KEY = "af-app-grant-key"


@pytest.fixture
def client(monkeypatch):
    from fastapi import FastAPI
    from fastapi.responses import JSONResponse
    from fastapi.testclient import TestClient

    from app.api import app_grant_routes
    from app.errors import HelixError

    issued = []

    class _Scoped:
        session = SimpleNamespace(execute=lambda *_a, **_k: SimpleNamespace(scalar=lambda: PRODUCT))

    @contextmanager
    def session(principal):
        _Scoped.principal = principal
        yield _Scoped

    def share(_scoped, product_id, body, by, description=None):
        issued.append((product_id, body.stage, sorted(body.scopes), by, body.never_expires))
        from datetime import datetime, timezone
        return {"grant_id": uuid.uuid4(), "account_id": uuid.uuid4(), "name": body.name,
                "expires": None if body.never_expires else datetime.now(timezone.utc), "client_id": "hlx_app", "secret": "hlx_cs_secret",
                "served": uuid.uuid4(), "served_version": "1.2", "product_name": "HR Policy"}

    import app.autopilot.governance as governance

    monkeypatch.setattr(app_grant_routes, "request_session", session)
    monkeypatch.setattr(app_grant_routes, "issue_share", share)
    monkeypatch.setattr(app_grant_routes, "get_capabilities", lambda: None)
    monkeypatch.setattr(governance, "resolve", lambda principal, capabilities_client: principal)
    monkeypatch.setattr(governance, "require_capability", lambda _acting, _action: None)
    monkeypatch.setattr(app_grant_routes, "_share_scope", lambda _s, _p: "org_a.ws_hr")
    monkeypatch.setattr(app_grant_routes, "helix_orgs_for", lambda _person: [
        {"org_id": str(ORG), "principal_id": str(PRINCIPAL), "scope_paths": ["org_a.ws_hr"]}])

    from app import config
    monkeypatch.setattr(config.get_settings(), "app_grant_service_key", KEY)

    api = FastAPI()
    api.include_router(app_grant_routes.router)

    @api.exception_handler(HelixError)
    async def _helix(_r, exc):  # noqa: ANN001
        return JSONResponse(status_code=exc.status, content={"code": exc.code})

    return SimpleNamespace(http=TestClient(api), issued=issued, routes=app_grant_routes)


BODY = {"org_id": str(ORG), "product": "HR Policy", "stage": "uat", "acting_person_id": str(PERSON),
        "app_name": "hr-bot"}


def test_only_agent_fabrics_key_opens_it(client, monkeypatch):
    assert client.http.post("/helix/api/v1/app-grants", json=BODY).status_code == 401
    assert client.http.post("/helix/api/v1/app-grants", json=BODY,
                            headers={"X-Service-Key": "guess"}).status_code == 401
    from app import config
    monkeypatch.setattr(config.get_settings(), "app_grant_service_key", "")
    assert client.http.post("/helix/api/v1/app-grants", json=BODY,
                            headers={"X-Service-Key": KEY}).status_code == 503
    assert client.issued == []


def test_it_issues_a_pinned_grant_as_the_developer(client):
    r = client.http.post("/helix/api/v1/app-grants", json=BODY, headers={"X-Service-Key": KEY})
    assert r.status_code == 201
    out = r.json()
    assert out["client_id"] == "hlx_app" and out["product_version"] == "1.2" and out["product_id"] == str(PRODUCT)
    # made by the developer, with every read scope: an MCP client opens with initialize and tools/list (index:read)
    assert client.issued == [(PRODUCT, "uat", ["answer:read", "concept:read", "index:read", "search:read",
                                               "traverse:read"], PRINCIPAL, True)]   # no expiry: lives with the binding


def test_a_developer_outside_the_organisation_or_the_workspace_is_refused(client, monkeypatch):
    monkeypatch.setattr(client.routes, "helix_orgs_for", lambda _p: [])
    r = client.http.post("/helix/api/v1/app-grants", json=BODY, headers={"X-Service-Key": KEY})
    assert r.status_code == 403 and r.json()["code"] == "consumption.not_visible"
    monkeypatch.setattr(client.routes, "helix_orgs_for", lambda _p: [
        {"org_id": str(ORG), "principal_id": str(PRINCIPAL), "scope_paths": ["org_a.ws_finance"]}])
    r = client.http.post("/helix/api/v1/app-grants", json=BODY, headers={"X-Service-Key": KEY})
    assert r.status_code == 403 and client.issued == []
