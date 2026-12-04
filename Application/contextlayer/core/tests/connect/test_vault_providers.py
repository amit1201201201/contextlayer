"""The vault seam, and the promise its docstring made for a year.

`connect/vault.py` has always said that swapping to Key Vault "is a
configuration change because every call site already goes through `put`/`get`".
The call sites were indeed ready. The module was not: there was no Key Vault
provider to swap to, and the `settings.vault_provider` the docstring named did
not exist. A deployment that read that paragraph and went looking for the switch
would not have found one.

These tests hold the provider honest without an Azure subscription, by standing a
fake SecretClient in the one place the real one is built. What they check is not
that Azure works — that is Azure's problem — but the four properties that decide
whether switching providers is safe to do on a live system:

* the material leaves Postgres entirely, so a database dump discloses a name;
* a credential written under the OLD provider still reads after the switch;
* destroying a credential destroys it IN THE VAULT, not just the pointer;
* a deployment configured for Key Vault with no URL refuses, rather than quietly
  writing secrets to Postgres while its operators believe otherwise.
"""

from __future__ import annotations

import json

import pytest

from app.connect import vault


class FakeSecretClient:
    """Enough of `azure.keyvault.secrets.SecretClient` to exercise the seam."""

    def __init__(self):
        self.secrets: dict[str, str] = {}
        self.deleted: list[str] = []
        self.tags: dict[str, dict] = {}

    def set_secret(self, name, value, tags=None):
        self.secrets[name] = value
        self.tags[name] = tags or {}

    def get_secret(self, name):
        if name not in self.secrets:
            raise KeyError(name)
        return type("Secret", (), {"value": self.secrets[name]})()

    def begin_delete_secret(self, name):
        self.deleted.append(name)
        self.secrets.pop(name, None)


@pytest.fixture
def key_vault(monkeypatch):
    """Put the module on the Key Vault provider, with a fake client behind it."""
    fake = FakeSecretClient()
    vault._KeyVault.reset()
    monkeypatch.setattr(vault._KeyVault, "_client", fake, raising=False)
    monkeypatch.setattr(vault._KeyVault, "_prefix", "helix", raising=False)
    monkeypatch.setattr(vault, "_using_key_vault", lambda: True)
    yield fake
    vault._KeyVault.reset()


class FakeSession:
    """A stand-in for the one statement each of `put`/`get` runs."""

    def __init__(self):
        self.rows: dict[str, bytes] = {}
        self.providers: dict[str, str] = {}

    class _Scoped:
        def __init__(self, outer):
            self.session = outer

    def execute(self, statement, params=None):
        sql = " ".join(str(statement).split())
        params = params or {}
        if sql.startswith("INSERT INTO helix_connection_credentials"):
            self.rows[params["ref"]] = params["env"]
            self.providers[params["ref"]] = params["prov"]
            return type("R", (), {"rowcount": 1})()
        if sql.startswith("SELECT envelope"):
            # A RESULT object, not the row. The code under test calls
            # `.execute(...).first()`, and a fake that returns the row directly
            # tests a different shape of call than the one production makes.
            ref = params["ref"]
            env = self.rows.get(ref)
            row = None if env is None else type("Row", (), {"envelope": env})()
            return type("Result", (), {"first": staticmethod(lambda: row)})()
        if sql.startswith("UPDATE helix_connection_credentials"):
            if params["ref"] in self.rows:
                self.rows[params["ref"]] = params["env"]
                return type("R", (), {"rowcount": 1})()
            return type("R", (), {"rowcount": 0})()
        raise AssertionError(f"unexpected statement: {sql[:80]}")


@pytest.fixture
def scoped():
    session = FakeSession()
    return type("Scoped", (), {"session": session})()


class TestTheMaterialLeavesPostgres:
    def test_the_row_holds_a_pointer_and_not_the_secret(self, key_vault, scoped):
        """The whole reason to make the swap. With the local provider a database
        dump yields ciphertext; with this one it yields a name."""
        ref = vault.put(scoped, scope="model:demo", material={"api_key": "sk-SECRET"})
        stored = scoped.session.rows[ref]

        assert stored.startswith(b"azure:")
        assert b"sk-SECRET" not in stored
        assert "sk-SECRET" not in stored.decode("utf-8", "ignore")
        assert scoped.session.providers[ref] == "azure_key_vault"

    def test_the_material_is_in_the_vault_and_reads_back(self, key_vault, scoped):
        ref = vault.put(scoped, scope="model:demo", material={"api_key": "sk-SECRET"})
        assert vault.get(scoped, ref) == {"api_key": "sk-SECRET"}
        assert any("sk-SECRET" in v for v in key_vault.secrets.values())

    def test_the_secret_name_is_one_key_vault_accepts(self, key_vault, scoped):
        """Key Vault admits letters, digits and hyphens only. A scope like
        `model:openai_gpt_5_mini` would be rejected at write time — a failure
        that arrives only when somebody registers a credential, long after the
        deployment looked healthy."""
        vault.put(scoped, scope="model:openai_gpt_5_mini", material={"k": "v"})
        name = next(iter(key_vault.secrets))
        assert name.replace("-", "").isalnum()
        assert len(name) <= 127


class TestTheSwitchIsSafeOnALiveSystem:
    def test_a_locally_wrapped_credential_still_reads_after_the_switch(
        self, key_vault, scoped, monkeypatch
    ):
        """The property that makes this deployable without a migration window.
        A switch that orphaned yesterday's credentials could not be run on a
        live system at all."""
        monkeypatch.setattr(vault, "_using_key_vault", lambda: False)
        ref = vault.put(scoped, scope="db:old", material={"password": "legacy"})

        monkeypatch.setattr(vault, "_using_key_vault", lambda: True)
        assert vault.get(scoped, ref) == {"password": "legacy"}

    def test_an_azure_credential_still_reads_after_switching_back(
        self, key_vault, scoped, monkeypatch
    ):
        """The mirror. Switching back must not destroy access to everything
        written while Key Vault was on."""
        ref = vault.put(scoped, scope="model:x", material={"api_key": "k"})
        monkeypatch.setattr(vault, "_using_key_vault", lambda: False)
        assert vault.get(scoped, ref) == {"api_key": "k"}


class TestDestruction:
    def test_forgetting_removes_the_secret_from_the_vault(self, key_vault, scoped):
        """Overwriting the pointer destroys nothing. The material would sit in
        the vault with nothing pointing at it — unreachable through the product
        and fully present to anyone with vault access, which is worse than
        before the delete: the record that it exists is gone and the secret is
        not."""
        ref = vault.put(scoped, scope="model:x", material={"api_key": "k"})
        name = next(iter(key_vault.secrets))

        assert vault.forget(scoped, ref, reason="test") is True
        assert name in key_vault.deleted
        assert key_vault.secrets == {}

    def test_the_tombstone_is_not_written_into_the_vault(self, key_vault, scoped):
        """Writing "this was destroyed" into Key Vault would leave a secret
        behind at the exact moment one was being removed."""
        ref = vault.put(scoped, scope="model:x", material={"api_key": "k"})
        vault.forget(scoped, ref, reason="test")

        assert key_vault.secrets == {}
        assert scoped.session.rows[ref].startswith((b"dev:", b"fernet:"))


class TestItRefusesRatherThanDowngrading:
    def test_key_vault_without_a_url_refuses(self, monkeypatch):
        """A deployment that asked for Key Vault and silently got Postgres is a
        deployment whose operators believe their secrets are in Azure. That must
        be a refusal, never a fallback."""
        vault._KeyVault.reset()
        monkeypatch.setattr(vault, "_using_key_vault", lambda: True)

        from app.config import get_settings

        settings = get_settings()
        monkeypatch.setattr(settings, "key_vault_url", "", raising=False)

        with pytest.raises(vault.VaultUnavailable, match="no vault URL"):
            vault._KeyVault.client()
        vault._KeyVault.reset()

    def test_rekey_refuses_when_the_deployment_is_not_on_key_vault(self, monkeypatch):
        """Re-wrapping into a vault the deployment will not then read from would
        move every credential out of reach.

        The provider is FORCED off here rather than assumed off. This test read
        the ambient configuration, so it passed on a machine with no vault
        configured and failed the moment one was — reporting a defect in the code
        when the only thing that had changed was an `.env` file. A test whose
        result depends on the machine's configuration is testing the machine.
        """
        monkeypatch.setattr(vault, "_using_key_vault", lambda: False)
        with pytest.raises(vault.VaultUnavailable, match="not configured"):
            vault.rekey_to_key_vault(None)
