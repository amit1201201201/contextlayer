"""A share's lifetime is chosen, bounded, and renewable without changing the credential.

UAT shares lasted 14 days and Prod shares 365, with no way to choose from the Share dialog and no way to renew: an
expired share meant a new client id and secret pasted into every agent. Now the issuer picks days within the
stage's limit, or never; and `:renew` moves the expiry while the same credential keeps working.

Runs against the developer's database with the first product it finds, in that product's own org, and removes the
rows it creates. The grant is raised through the Consumers API, which needs no released version.
"""
from __future__ import annotations

import os
import uuid
from datetime import datetime, timedelta, timezone

import pytest

_URL = os.environ.get("HELIX_DATABASE_URL") or os.environ.get("HELIX_MIGRATION_DATABASE_URL")
needs_db = pytest.mark.skipif(not _URL, reason="HELIX_DATABASE_URL is not set.")

ADMIN = uuid.UUID("33333333-3333-4333-8333-333333333333")


def test_the_lifetime_rule():
    from app.api.consumer_routes import MAX_TTL_DAYS, grant_expiry
    from app.errors import HelixError

    now = datetime.now(timezone.utc)
    assert grant_expiry("uat", None) - now > timedelta(days=13)          # the stage's default
    assert abs(grant_expiry("prod", 30) - now - timedelta(days=30)) < timedelta(minutes=1)
    assert grant_expiry("uat", None, never_expires=True) is None          # never
    for stage, days, never in (("uat", 0, False), ("uat", MAX_TTL_DAYS["uat"] + 1, False),
                               ("prod", MAX_TTL_DAYS["prod"] + 1, False), ("uat", 5, True)):
        with pytest.raises(HelixError) as refused:
            grant_expiry(stage, days, never_expires=never)
        assert refused.value.code == "consumption.bad_expiry"


@pytest.fixture
def client(monkeypatch):
    from fastapi.testclient import TestClient

    from app import config

    monkeypatch.setenv("HELIX_APP_ENV", "dev")
    monkeypatch.setenv("HELIX_PLATFORM_BASE_URL", "")
    monkeypatch.setenv("HELIX_PLATFORM_SERVICE_KEY", "")
    config.get_settings.cache_clear()

    from app.main import app

    yield TestClient(app, raise_server_exceptions=False)
    config.get_settings.cache_clear()


@pytest.fixture
def product():
    import sqlalchemy as sa

    eng = sa.create_engine(_URL, future=True)
    with eng.connect() as con:
        row = con.execute(sa.text(
            "SELECT p.id, p.org_id, u.scope_path::text AS scope FROM helix_context_products p "
            "  JOIN platform_org_units u ON u.id = p.workspace_id LIMIT 1")).mappings().first()
    if row is None:
        pytest.skip("no context product in this database")

    def run(sql, **p):
        with eng.connect() as con:
            con.execute(sa.text("SELECT set_config('app.org_id', :o, true)"), {"o": str(row["org_id"])})
            out = con.execute(sa.text(sql), p)
            con.commit()
            return out

    return dict(row) | {"run": run,
                        "headers": {"X-Helix-Org": str(row["org_id"]), "X-Helix-User": str(ADMIN),
                                    "X-Helix-Role": "super_admin", "X-Helix-Scopes": row["scope"]}}


def _cleanup(product, account_id) -> None:
    for sql in ("DELETE FROM helix_consumption_grants WHERE service_account_id = :a",
                "DELETE FROM helix_consumers WHERE service_account_id = :a",
                "DELETE FROM helix_service_accounts WHERE id = :a"):
        product["run"](sql, a=account_id)


def _days_left(iso: str | None) -> float | None:
    return None if iso is None else (datetime.fromisoformat(iso) - datetime.now(timezone.utc)).total_seconds() / 86400


@needs_db
def test_a_grant_takes_the_days_chosen_or_never(client, product):
    h = product["headers"]
    account = client.post("/helix/api/v1/consumers", json={"name": f"expiry probe {uuid.uuid4().hex[:6]}"},
                          headers=h)
    assert account.status_code == 200, account.text
    account_id = account.json()["id"]
    try:
        url = f"/helix/api/v1/consumers/{account_id}/grants"
        base = {"product_id": str(product["id"]), "stage": "uat", "scopes": ["answer:read"]}
        thirty = client.post(url, json=base | {"ttl_days": 30}, headers=h)
        assert thirty.status_code == 200, thirty.text
        assert 29.9 < _days_left(thirty.json()["expires_at"]) <= 30
        never = client.post(url, json=base | {"never_expires": True}, headers=h)
        assert never.status_code == 200 and never.json()["expires_at"] is None, never.text
        # ...and a credential holding only a never-expiring grant mints a token (`expires_at > now()` alone is never
        # true for NULL, so it used to be refused with "holds no active grant").
        product["run"]("UPDATE helix_consumption_grants SET state = 'revoked' WHERE service_account_id = :a "
                       "AND expires_at IS NOT NULL", a=account_id)
        assert client.post(f"/helix/api/v1/consumers/{account_id}:approve", headers=h).status_code == 200
        token = client.post("/v2/oauth/token", json={"grant_type": "client_credentials",
                                                     "client_id": account.json()["client_id"],
                                                     "client_secret": account.json()["client_secret"]})
        assert token.status_code == 200, token.text
        for bad in ({"ttl_days": 0}, {"ttl_days": 366}, {"ttl_days": 5, "never_expires": True}):
            refused = client.post(url, json=base | bad, headers=h)
            assert refused.status_code == 400, (bad, refused.text)
    finally:
        _cleanup(product, account_id)


@needs_db
def test_renewing_moves_the_expiry_and_keeps_the_credential(client, product):
    h = product["headers"]
    account = client.post("/helix/api/v1/consumers", json={"name": f"renew probe {uuid.uuid4().hex[:6]}"},
                          headers=h)
    account_id = account.json()["id"]
    try:
        grant = client.post(f"/helix/api/v1/consumers/{account_id}/grants", headers=h, json={
            "product_id": str(product["id"]), "stage": "uat", "scopes": ["answer:read"]})
        assert grant.status_code == 200, grant.text
        if grant.json()["state"] != "active":
            pytest.skip("this caller's grants wait for approval here")
        grant_id = grant.json()["id"]
        product["run"]("UPDATE helix_consumption_grants SET expires_at = now() - interval '1 day' WHERE id = :g",
                       g=grant_id)                                                 # it has expired

        renewed = client.post(f"/helix/api/v1/shares/{grant_id}:renew", json={"ttl_days": 60}, headers=h)
        assert renewed.status_code == 200, renewed.text
        assert 59.9 < _days_left(renewed.json()["expires_at"]) <= 60
        forever = client.post(f"/helix/api/v1/shares/{grant_id}:renew", json={"never_expires": True}, headers=h)
        assert forever.status_code == 200 and forever.json()["expires_at"] is None, forever.text
        stored = product["run"]("SELECT expires_at, service_account_id FROM helix_consumption_grants "
                                "WHERE id = :g", g=grant_id).first()
        assert stored.expires_at is None and str(stored.service_account_id) == account_id   # same credential
        too_long = client.post(f"/helix/api/v1/shares/{grant_id}:renew", json={"ttl_days": 400}, headers=h)
        assert too_long.status_code == 400, too_long.text

        assert client.post(f"/helix/api/v1/shares/{grant_id}:revoke", headers=h).status_code == 200
        dead = client.post(f"/helix/api/v1/shares/{grant_id}:renew", json={}, headers=h)
        assert dead.status_code == 409, dead.text                                 # revoked stays revoked
    finally:
        _cleanup(product, account_id)
