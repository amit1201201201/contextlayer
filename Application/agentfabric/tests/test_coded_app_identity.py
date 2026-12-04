"""SDK plan, Phase 4: app identity. A deployed app trades its managed-identity token for a 15-minute app token (no
long-lived secret), and a call made on behalf of a person is narrowed to what that person may use too.

Entra and the front door are stand-ins: a locally generated RSA key signs the tokens.
"""
import time
from types import SimpleNamespace
from uuid import uuid4

import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from conftest import requires_agentcore_api, run_async

TENANT, AUDIENCE, RG = "tenant-1", "api://agenthelix-gateway", "rg-coded-apps"
KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
PUBLIC_PEM = KEY.public_key().public_bytes(serialization.Encoding.PEM,
                                           serialization.PublicFormat.SubjectPublicKeyInfo).decode()


class _Keys:   # stands in for Entra's key set
    def get_signing_key_from_jwt(self, _token):
        return SimpleNamespace(key=KEY.public_key())


def _mi_token(app_id, env="uat", rg=RG, aud=AUDIENCE, **extra):
    now = int(time.time())
    mirid = (f"/subscriptions/s/resourcegroups/{rg}/providers/Microsoft.ManagedIdentity/"
             f"userAssignedIdentities/id-ca-{app_id.hex}-{env}")
    return jwt.encode({"iss": f"https://login.microsoftonline.com/{TENANT}/v2.0", "aud": aud, "iat": now,
                       "exp": now + 600, "xms_mirid": mirid} | extra, KEY, algorithm="RS256")


@pytest.fixture
def configured(monkeypatch):
    monkeypatch.setenv("CODED_APPS_TOKEN_TENANT_ID", TENANT)
    monkeypatch.setenv("CODED_APPS_TOKEN_AUDIENCE", AUDIENCE)
    monkeypatch.setenv("CODED_APPS_TOKEN_SECRET", "test-signing-secret")


@requires_agentcore_api
def test_an_app_token_names_its_app_and_expires(configured, monkeypatch):
    from agentcore.services.coded_apps import identity

    app_id = uuid4()
    token, ttl = identity.mint_app_token(app_id, "prod")
    assert token.startswith("hxt_") and ttl == 900 and identity.read_app_token(token) == (app_id, "prod")
    assert identity.read_app_token(token[:-2] + "xx") is None                          # tampered
    monkeypatch.setattr(identity, "APP_TOKEN_TTL", -1)
    expired, _ = identity.mint_app_token(app_id, "prod")
    assert identity.read_app_token(expired) is None


@requires_agentcore_api
def test_the_managed_identity_names_the_app_and_stage(configured):
    from agentcore.services.coded_apps import identity

    app_id = uuid4()
    assert identity.app_from_identity_token(_mi_token(app_id, "prod"), resource_group=RG, keys=_Keys()) == (app_id, "prod")
    for bad, status in ((_mi_token(app_id, rg="someone-elses-rg"), 403), (_mi_token(app_id, aud="api://other"), 401)):
        with pytest.raises(identity.IdentityRefused) as refused:
            identity.app_from_identity_token(bad, resource_group=RG, keys=_Keys())
        assert refused.value.status == status


@requires_agentcore_api
def test_without_configuration_the_exchange_is_off(monkeypatch):
    from agentcore.services.coded_apps import identity

    monkeypatch.delenv("CODED_APPS_TOKEN_TENANT_ID", raising=False)
    monkeypatch.delenv("CODED_APPS_TOKEN_AUDIENCE", raising=False)
    monkeypatch.delenv("AZURE_TENANT_ID", raising=False)
    with pytest.raises(identity.IdentityRefused) as refused:
        identity.app_from_identity_token("x", resource_group=RG)
    assert refused.value.status == 503


def _assertion(app_id, person, lifetime=120, **extra):
    now = int(time.time())
    return jwt.encode({"sub": person, "app": str(app_id), "aud": "agenthelix-gateway", "iat": now,
                       "exp": now + lifetime} | extra, KEY, algorithm="RS256")


@requires_agentcore_api
def test_a_user_assertion_is_for_one_app_and_short_lived():
    from agentcore.services.coded_apps import identity

    app_id, person = uuid4(), str(uuid4())
    assert identity.read_assertion(_assertion(app_id, person), app_id, public_key=PUBLIC_PEM) == person
    for bad in (_assertion(uuid4(), person), _assertion(app_id, person, lifetime=3600)):
        with pytest.raises(identity.IdentityRefused):
            identity.read_assertion(bad, app_id, public_key=PUBLIC_PEM)


class _Req:
    def __init__(self, headers):
        self.headers = headers


@requires_agentcore_api
def test_the_gateway_accepts_an_app_token_like_a_key(configured, monkeypatch):
    from agentcore.api import coded_app_llm
    from agentcore.services.auth import org_status
    from agentcore.services.coded_apps import identity

    app = SimpleNamespace(id=uuid4(), org_id=uuid4(), status="active")

    async def active(_org):
        return True

    class _S:
        async def get(self, _cls, key):
            return app if key == app.id else None

    monkeypatch.setattr(org_status, "org_is_active", active)
    token, _ = identity.mint_app_token(app.id, "uat")
    assert run_async(coded_app_llm._caller(_Req({"authorization": f"Bearer {token}"}), _S())) == (app, "uat")
    assert run_async(coded_app_llm._caller(_Req({"authorization": "Bearer hxt_garbage"}), _S())).status_code == 401


@requires_agentcore_api
def test_on_behalf_of_narrows_to_the_persons_rights(monkeypatch):
    from agentcore.api import coded_app_llm
    from agentcore.services.coded_apps import identity

    app, person = SimpleNamespace(id=uuid4()), str(uuid4())
    allowed = {"hr-db"}

    async def user(_s, _p):
        return SimpleNamespace(id=uuid4())

    async def may(_s, _u, _kind, row):
        return row.name in allowed

    monkeypatch.setattr(identity, "person_user", user)
    monkeypatch.setattr(identity, "user_may", may)
    monkeypatch.setenv("CODED_APPS_ASSERTION_PUBLIC_KEY", PUBLIC_PEM)
    header = {"x-helix-user-assertion": _assertion(app.id, person)}
    check = lambda name, h=header: run_async(  # noqa: E731
        coded_app_llm.obo_refusal(_Req(h), None, app, "connector", SimpleNamespace(name=name)))
    assert check("hr-db") is None                                     # the person may use it too
    assert check("finance-db").status_code == 403                     # the app may, the person may not
    assert check("finance-db", {}) is None                            # no assertion: the app's own rights
    assert check("hr-db", {"x-helix-user-assertion": "forged"}).status_code == 401


# ----------------------------------------------------------------------------- key rotation (G8, Phase 4)
@requires_agentcore_api
def test_rotating_a_key_replaces_it_and_restarts_the_services(monkeypatch):
    from fastapi import HTTPException

    from agentcore.api import coded_app_llm, coded_apps
    from agentcore.services.coded_apps import azure, pipeline

    app = SimpleNamespace(id=uuid4(), name="hr-bot", org_id=uuid4())
    live = SimpleNamespace(version_id=uuid4())
    stored, restarted = {}, []

    async def allowed(*_a):
        return None

    async def the_app(*_a):
        return app

    async def deployment(*_a):
        return live

    async def key(*_a):
        return "hxa_new"

    async def set_secret(name, value):
        stored[name] = value

    async def restart(_app, env, services):
        restarted.append((env, services))
        return services

    async def admin(_s, user, _app):
        return user.role == "department_admin"

    class _S:
        async def get(self, _cls, _id):
            return SimpleNamespace(manifest={"services": {"api": {}, "web": {}}})

        async def commit(self):
            pass

    for name, fn in (("_require", allowed), ("_app", the_app), ("_live_deployment", deployment),
                     ("_prod_direct", admin)):
        monkeypatch.setattr(coded_apps, name, fn)
    monkeypatch.setattr(coded_apps, "_audit", lambda *a, **k: None)
    monkeypatch.setattr(coded_app_llm, "issue_key", key)
    monkeypatch.setattr(azure, "set_secret", set_secret)
    monkeypatch.setattr(pipeline, "restart_services", restart)
    out = run_async(coded_apps.rotate_key(app.id, "uat", _S(), SimpleNamespace(id=uuid4(), role="developer")))
    assert out == {"rotated": "uat", "restarted": ["api", "web"], "running": True}
    assert stored == {pipeline.vault_secret_name(app.id, "uat", pipeline.PLATFORM_KEY): "hxa_new"}
    with pytest.raises(HTTPException) as refused:                                   # PROD: an admin's call
        run_async(coded_apps.rotate_key(app.id, "prod", _S(), SimpleNamespace(id=uuid4(), role="developer")))
    assert refused.value.status_code == 403
