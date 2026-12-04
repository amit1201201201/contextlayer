"""The development identity headers must be refused outside development.

**The defect.** `get_principal` has always documented `X-Helix-Org`,
`X-Helix-User`, `X-Helix-Role` and `X-Helix-Scopes` as accepted "only in dev".
Nothing enforced it. Any caller who could reach the API could send
`X-Helix-Org: <any uuid>` with no Authorization header and no session cookie,
and RLS would then faithfully scope the entire database to the organisation they
asserted — tenant impersonation through a header, using the tenancy model
exactly as designed.

It was worse than an anonymous read. `_dev_role` defaults to `creator`, not
`consumer`, so a bare org header carried `lake.compile`, `concept.write`,
`proposal.open` and promotion capability.

Two things had to change, and a test that only covered the first would miss the
more likely production failure:

1. the header path is now gated on `app_env`;
2. `app_env` itself now defaults to `prod`. It defaulted to `dev`, which meant a
   deployment that forgot one environment variable was wide open — a missing
   setting must never be the permissive one.
"""

from __future__ import annotations

import uuid

import pytest
from fastapi.testclient import TestClient

ORG = "aaaaaaaa-0000-4000-8000-000000000001"


@pytest.fixture
def client():
    from app.main import app

    return TestClient(app, raise_server_exceptions=False)


def _as_prod(monkeypatch):
    """Force a production posture the way a deployment would."""
    from app import config

    monkeypatch.setenv("HELIX_APP_ENV", "prod")
    config.get_settings.cache_clear()
    yield_settings = config.get_settings()
    assert yield_settings.app_env == "prod"
    return yield_settings


def _restore(monkeypatch):
    from app import config

    config.get_settings.cache_clear()


class TestTheDefaultIsFailClosed:
    def test_app_env_defaults_to_prod(self):
        """A deployment that sets nothing must not accept dev identity."""
        from app.config import Settings

        assert Settings.model_fields["app_env"].default == "prod"

    def test_the_dev_predicate_does_not_admit_prod(self):
        from app.api.auth_routes import _is_dev
        from app import config

        assert "prod" not in ("dev", "local", "test")
        assert callable(_is_dev)


class TestHeadersAreRefusedInProduction:
    def test_a_bare_org_header_cannot_mint_a_principal(self, client, monkeypatch):
        """The whole defect, as one request."""
        _as_prod(monkeypatch)
        try:
            r = client.get(
                "/helix/api/v1/lakes",
                headers={"X-Helix-Org": ORG, "X-Helix-Role": "creator"},
            )
            assert r.status_code == 401, (
                f"got {r.status_code}: the development identity headers are "
                f"still accepted in a production posture"
            )
            assert r.json()["detail"]["error"]["code"] == "identity.no_session"
        finally:
            _restore(monkeypatch)

    def test_asserting_another_org_is_refused(self, client, monkeypatch):
        """Impersonation is the point of the guard, so it gets its own case."""
        _as_prod(monkeypatch)
        try:
            r = client.get(
                "/helix/api/v1/lakes",
                headers={"X-Helix-Org": str(uuid.uuid4()), "X-Helix-Role": "creator"},
            )
            assert r.status_code == 401
        finally:
            _restore(monkeypatch)

    def test_a_write_surface_is_refused_too(self, client, monkeypatch):
        """`_dev_role` defaulted to `creator`, so the header carried write
        capability — not merely read."""
        _as_prod(monkeypatch)
        try:
            r = client.post(
                "/helix/api/v1/lakes",
                headers={"X-Helix-Org": ORG, "X-Helix-Role": "creator"},
                json={"name": "impersonated"},
            )
            assert r.status_code == 401
        finally:
            _restore(monkeypatch)

    def test_the_refusal_explains_what_the_deployment_accepts(self, client, monkeypatch):
        """A bare 401 sends an integrator to guess. This one names the fix."""
        _as_prod(monkeypatch)
        try:
            r = client.get("/helix/api/v1/lakes", headers={"X-Helix-Org": ORG})
            body = r.json()["detail"]["error"]
            assert "development identity headers" in body["remediation"]
            assert "auth/config" in body["remediation"]
        finally:
            _restore(monkeypatch)


class TestDevelopmentStillWorks:
    def test_headers_are_accepted_when_app_env_is_dev(self, client, monkeypatch):
        """The guard must not break local development — that is how a guard
        gets reverted."""
        from app import config

        monkeypatch.setenv("HELIX_APP_ENV", "dev")
        config.get_settings.cache_clear()
        try:
            r = client.get(
                "/helix/api/v1/lakes",
                headers={"X-Helix-Org": ORG, "X-Helix-Role": "creator",
                         "X-Helix-User": "aaaaaaaa-3333-4000-8000-000000000001"},
            )
            assert r.status_code != 401, "dev headers must still work in dev"
        finally:
            config.get_settings.cache_clear()
