"""Consumers read RELEASED versions only, get the stage they should, and can use standard OAuth (G7).

  * an unpinned grant used to read the live Dev lake; now it follows its stage's release pointer, and nothing is
    served when nothing is released there;
  * a credential holding UAT and PROD grants took grants[0]'s stage but kept every grant; now PROD is preferred and
    the token carries only that stage's grants;
  * the token endpoint accepted only JSON although discovery advertises form posts and HTTP Basic.

No database: the session is a stand-in that answers the few statements these paths run.
"""
from __future__ import annotations

import base64
import json
import uuid
from types import SimpleNamespace

import pytest


class _Result:
    def __init__(self, value=None, row=None):
        self.value, self.row = value, row

    def scalar(self):
        return self.value

    def first(self):
        return self.row


class _Session:
    """Answers: the account lookup, the release pointer, and records the token INSERT."""

    def __init__(self, release=None, account=None):
        self.release, self.account, self.inserted = release, account, None

    def execute(self, statement, params=None):
        sql = str(statement)
        if "INSERT INTO helix_access_tokens" in sql:
            self.inserted = params
            return _Result()
        if "FROM helix_service_accounts" in sql:
            return _Result(row=self.account)
        if "current_prod_version_id" in sql:
            return _Result(value=self.release)
        return _Result()


def _scoped(session):
    return SimpleNamespace(session=session, org_id=uuid.uuid4())


# ----------------------------------------------------------------------------- released versions only
def test_an_unpinned_grant_reads_the_release_never_the_live_lake(monkeypatch):
    from app.gateway import modes
    from app.gateway.pep import Grant

    released = uuid.uuid4()
    seen = {}
    monkeypatch.setattr(modes, "coordinate_from_request",
                        lambda _s, product_version_id: seen.setdefault("version", product_version_id))
    grant = Grant(id=uuid.uuid4(), product_id=uuid.uuid4(), lake_id=uuid.uuid4(), stage="prod")
    modes._coord_for(_scoped(_Session(release=released)), grant)
    assert seen["version"] == released


def test_with_nothing_released_nothing_is_served():
    from app.errors import HelixError
    from app.gateway import modes
    from app.gateway.pep import Grant

    grant = Grant(id=uuid.uuid4(), product_id=uuid.uuid4(), lake_id=uuid.uuid4(), stage="uat")
    with pytest.raises(HelixError):
        modes._coord_for(_scoped(_Session(release=None)), grant)


def test_a_pinned_grant_keeps_its_version(monkeypatch):
    from app.gateway import modes
    from app.gateway.pep import Grant

    pinned = uuid.uuid4()
    seen = {}
    monkeypatch.setattr(modes, "coordinate_from_request",
                        lambda _s, product_version_id: seen.setdefault("version", product_version_id))
    grant = Grant(id=uuid.uuid4(), product_id=uuid.uuid4(), lake_id=uuid.uuid4(), product_version_id=pinned)
    modes._coord_for(_scoped(_Session(release=uuid.uuid4())), grant)
    assert seen["version"] == pinned


# ----------------------------------------------------------------------------- the stage a token gets
def _mint(monkeypatch, grants, stage=None):
    from app import org_status
    from app.gateway import identity

    account = SimpleNamespace(id=uuid.uuid4(), org_id=uuid.uuid4(), secret_hash=identity._hash("s3cret-value"),
                              status="active", name="probe")
    monkeypatch.setattr(org_status, "org_is_active", lambda *_a: True)
    monkeypatch.setattr(identity, "_active_grants", lambda *_a, **_k: grants)
    session = _Session(account=account)
    out = identity.mint_token(_scoped(session), client_id="hlx_probe", client_secret="s3cret-value", stage=stage)
    return out, session.inserted


def test_a_credential_with_both_stages_gets_prod_and_only_prods_grants(monkeypatch):
    uat = {"id": uuid.uuid4(), "stage": "uat", "scopes": ["answer:read", "search:read"]}
    prod = {"id": uuid.uuid4(), "stage": "prod", "scopes": ["answer:read"]}
    out, row = _mint(monkeypatch, [uat, prod])
    assert out["stage"] == "prod" and row["stage"] == "prod"
    assert json.loads(row["grants"]) == [str(prod["id"])]
    assert out["scope"] == "answer:read"            # UAT's extra scope does not leak into the PROD token


def test_asking_for_a_stage_still_works(monkeypatch):
    uat = {"id": uuid.uuid4(), "stage": "uat", "scopes": ["answer:read"]}
    out, row = _mint(monkeypatch, [uat], stage="uat")
    assert out["stage"] == "uat" and json.loads(row["grants"]) == [str(uat["id"])]


# ----------------------------------------------------------------------------- standard OAuth requests
@pytest.fixture
def token_client(monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from app.api import gateway_routes
    from app.errors import HelixError

    app = FastAPI()
    app.include_router(gateway_routes.router)

    @app.exception_handler(HelixError)
    async def _helix(_r, exc):  # noqa: ANN001
        from fastapi.responses import JSONResponse
        return JSONResponse(status_code=exc.status, content={"code": exc.code})

    monkeypatch.setattr(gateway_routes, "_mint_for",
                        lambda body: {"client_id": body.client_id, "secret_len": len(body.client_secret),
                                      "stage": body.stage, "expires_in": body.expires_in})
    return TestClient(app)


TOKEN_URL = "/v2/oauth/token"


def test_a_form_post_is_accepted(token_client):
    r = token_client.post(TOKEN_URL, data={"grant_type": "client_credentials", "client_id": "hlx_abcdefgh",
                                           "client_secret": "secret-123456", "stage": "uat", "expires_in": "600"})
    assert r.status_code == 200 and r.json() == {"client_id": "hlx_abcdefgh", "secret_len": 13, "stage": "uat",
                                                 "expires_in": 600}


def test_http_basic_client_authentication_is_accepted(token_client):
    basic = base64.b64encode(b"hlx_abcdefgh:secret-123456").decode()
    r = token_client.post(TOKEN_URL, data={"grant_type": "client_credentials"},
                          headers={"Authorization": f"Basic {basic}"})
    assert r.status_code == 200 and r.json()["client_id"] == "hlx_abcdefgh"


def test_json_still_works_and_nonsense_is_a_clear_400(token_client):
    r = token_client.post(TOKEN_URL, json={"grant_type": "client_credentials", "client_id": "hlx_abcdefgh",
                                           "client_secret": "secret-123456"})
    assert r.status_code == 200
    assert token_client.post(TOKEN_URL, data={"grant_type": "client_credentials"}).status_code == 400
