"""In a container, AZURE_CLIENT_ID / AZURE_TENANT_ID name the workload's own identity (Container Apps managed identity,
AKS workload identity). The sign-in app is read from PLATFORM_SSO_* first, so the two never collide; the laptop keeps
working through the old names."""
from app.api.auth import sso_app

NAMES = ("PLATFORM_SSO_TENANT_ID", "PLATFORM_SSO_CLIENT_ID", "AZURE_TENANT_ID", "AZURE_CLIENT_ID",
         "AGENTCORE_AZURE_TENANT_ID", "AGENTCORE_AZURE_CLIENT_ID")


def _env(monkeypatch, **values):
    for name in NAMES:
        monkeypatch.delenv(name, raising=False)
    for name, value in values.items():
        monkeypatch.setenv(name, value)


def test_in_a_container_the_sign_in_app_wins_over_the_identity(monkeypatch):
    _env(monkeypatch, PLATFORM_SSO_TENANT_ID="sso-tenant", PLATFORM_SSO_CLIENT_ID="sso-app",
         AZURE_TENANT_ID="identity-tenant", AZURE_CLIENT_ID="managed-identity")
    assert sso_app() == ("sso-tenant", "sso-app")


def test_on_the_laptop_the_old_names_still_work(monkeypatch):
    _env(monkeypatch, AZURE_TENANT_ID="t", AZURE_CLIENT_ID="c")
    assert sso_app() == ("t", "c")
    _env(monkeypatch, AGENTCORE_AZURE_TENANT_ID="t2", AGENTCORE_AZURE_CLIENT_ID="c2")
    assert sso_app() == ("t2", "c2")


def test_nothing_set_means_sso_is_off(monkeypatch):
    _env(monkeypatch)
    assert sso_app() == (None, None)
