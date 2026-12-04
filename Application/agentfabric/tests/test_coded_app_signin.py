"""Agent Helix sign-in for coded apps: whoever is on an app's access list opens it with their Agent Helix account.

- signed out: sent to the Agent Helix sign-in page, which brings them back (and a second miss says so, never loops);
- signed in and listed: back to the app's own callback with a code; the app's sign-in trades it, with its client
  secret, for an id_token that verifies against the published keys;
- signed in but not listed: refused with a page saying whom to ask;
- a callback other than the app's own never receives anything.
"""
from types import SimpleNamespace
from urllib.parse import parse_qs, unquote, urlsplit
from uuid import uuid4

import pytest

from conftest import requires_agentcore_api, run_async

ISSUER = "https://ah.example/api/app-signin"
CALLBACK = "https://shop-dev.green.example/.auth/login/agenthelix/callback"


@pytest.fixture
def provider(monkeypatch):
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa

    from agentcore.api import coded_app_signin as api
    from agentcore.services.coded_apps import azure, signin
    from agentcore.services.database.models.coded_app.model import CodedApp, CodedAppAccess, CodedAppDeployment

    pem = rsa.generate_private_key(public_exponent=65537, key_size=2048).private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()).decode()

    async def get_secret(_name):
        return pem

    monkeypatch.setenv("CODED_APPS_SIGNIN_URL", ISSUER)
    monkeypatch.setattr(signin, "_keys", None)
    monkeypatch.setattr(azure, "get_secret", get_secret)

    alice = SimpleNamespace(id=uuid4(), email="Alice@Dummy.test", username="alice", display_name="Alice",
                            is_active=True, deleted_at=None)
    listed: set[str] = set()

    async def user_by_jwt(token, _session):
        if token != "good":
            raise api.HTTPException(status_code=401)
        return alice

    class _S:
        async def exec(self, q):
            model = q.column_descriptions[0]["entity"]
            row = {CodedApp: SimpleNamespace(id=uuid4(), name="shop"),
                   CodedAppDeployment: SimpleNamespace(url="https://shop-dev.green.example"),
                   CodedAppAccess: SimpleNamespace() if str(alice.id) in listed else None}[model]
            return SimpleNamespace(first=lambda: row)

    monkeypatch.setattr(api, "get_current_user_by_jwt", user_by_jwt)
    return SimpleNamespace(api=api, signin=signin, alice=alice, listed=listed, session=_S())


def _authorize(p, query, cookie=None):
    req = SimpleNamespace(query_params=query, cookies={"access_token_ag": cookie} if cookie else {})
    return run_async(p.api.authorize(req, p.session))


def _token(p, form, headers=None):
    async def read_form():
        return form

    return run_async(p.api.token(SimpleNamespace(form=read_form, headers=headers or {})))


ASK = {"response_type": "code", "client_id": "shop-dev", "redirect_uri": CALLBACK, "state": "redir=%2F",
       "nonce": "n-1", "scope": "openid email profile"}


@requires_agentcore_api
def test_listed_person_signs_in_and_the_id_token_verifies(provider):
    import json

    from jose import jwt

    p = provider
    # Signed out: to the sign-in page, which returns to a link no decoding can change (it decodes twice).
    first = _authorize(p, dict(ASK))
    assert first.status_code == 302 and first.headers["location"].startswith("/#/signin?next=")
    back = unquote(parse_qs(urlsplit(first.headers["location"][2:]).query)["next"][0])
    assert back.startswith("/api/app-signin/authorize?q=") and back.endswith("&again=1")
    query = {k: v[0] for k, v in parse_qs(urlsplit(back).query).items()}
    assert _authorize(p, dict(query)).status_code == 401   # still signed out: say so, never loop

    assert _authorize(p, dict(query), cookie="good").status_code == 403   # signed in, not on the list
    p.listed.add(str(p.alice.id))
    ok = _authorize(p, dict(query), cookie="good")
    to = urlsplit(ok.headers["location"])
    assert ok.status_code == 302 and f"{to.scheme}://{to.netloc}{to.path}" == CALLBACK
    got = parse_qs(to.query)
    assert got["state"] == ["redir=%2F"]

    secret = run_async(p.signin.client_secret("shop-dev"))
    form = {"grant_type": "authorization_code", "code": got["code"][0], "redirect_uri": CALLBACK}
    assert _token(p, {**form, "client_id": "shop-dev", "client_secret": "wrong"}).status_code == 401
    assert _token(p, {**form, "client_id": "other-dev",
                      "client_secret": run_async(p.signin.client_secret("other-dev"))}).status_code == 400
    import base64
    basic = "Basic " + base64.b64encode(f"shop-dev:{secret}".encode()).decode()
    answer = _token(p, form, headers={"authorization": basic})
    assert answer.status_code == 200
    id_token = json.loads(answer.body)["id_token"]
    jwks = run_async(p.api.jwks())
    claims = jwt.decode(id_token, jwks["keys"][0], algorithms=["RS256"], audience="shop-dev", issuer=ISSUER)
    assert claims["sub"] == str(p.alice.id) and claims["email"] == "alice@dummy.test" and claims["nonce"] == "n-1"
    assert run_async(p.api.discovery())["jwks_uri"] == f"{ISSUER}/jwks"


@requires_agentcore_api
def test_a_foreign_callback_gets_nothing(provider):
    p = provider
    p.listed.add(str(p.alice.id))
    bad = _authorize(p, {**ASK, "redirect_uri": "https://evil.example/.auth/login/agenthelix/callback"}, cookie="good")
    assert bad.status_code == 400 and "location" not in bad.headers
