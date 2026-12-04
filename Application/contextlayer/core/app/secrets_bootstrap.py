"""Resolve Helix's OWN bootstrap secrets from Azure Key Vault, before `Settings` exists.

This is deliberately separate from `app/connect/vault.py`. That module stores
credentials a USER enters through the product -- a connection's database
password -- keyed by a UUID reference in `helix_connection_credentials`. This
module resolves credentials the DEPLOYMENT itself needs before it can even
start: `HELIX_DATABASE_URL`, `HELIX_MIGRATION_DATABASE_URL`, and the rest of
what today sits in `.env` as plaintext. Same vault, same identity, two
different lifecycles -- one is "read when a connector runs", the other is
"read once, at boot, before `Settings` is constructed".

Ported from `agentfabric/backend/base/agentcore/services/settings/key_vault.py`,
which is the source of truth for this pattern (`USE_KEY_VAULT` tri-state,
declared-name-means-required, loud failure over silent fallback). Adapted to
Helix's `HELIX_`-prefixed environment and its two-DSN database model.

CALLED FROM `config.py`, AT MODULE LEVEL, BEFORE THE `Settings` CLASS BODY.
Not from `main.py`'s lifespan: Helix does `settings = get_settings()` at
IMPORT time (`main.py:83`), and several route modules imported before that
line could, in principle, import `config` and call `get_settings()` even
earlier. The only place guaranteed to run before every possible caller is
`config.py`'s own module body -- Python executes it exactly once, on first
import, before returning the module to anyone, `get_settings()` included.
"""
from __future__ import annotations

import logging
import os

logger = logging.getLogger(__name__)


def use_key_vault() -> bool | None:
    """Is Key Vault wanted? True / False / None for "decide from the URL".

    Same tri-state as AgentCore's `use_key_vault()`. `None` preserves today's
    behaviour for anyone who has not set the flag explicitly: use the vault
    if `HELIX_KEY_VAULT_URL` happens to be set, plaintext `.env` otherwise. An
    explicit `true` with no URL is refused rather than silently falling back
    -- a deployment that believes its secrets are vaulted must never end up
    quietly running on plaintext with nothing saying so.
    """
    raw = os.getenv("HELIX_USE_KEY_VAULT", "").strip().lower()
    if raw in {"1", "true", "yes", "on"}:
        return True
    if raw in {"0", "false", "no", "off"}:
        return False
    return None


def resolve_backend_secrets_from_key_vault() -> None:
    """Load Helix's own bootstrap secrets from Azure Key Vault into the environment.

    `HELIX_USE_KEY_VAULT=false` reads them from the process environment
    instead -- what `.env` populates -- so Helix can be brought up and
    exercised with no Azure dependency at all, exactly like the connector
    vault's `local` provider degrades for the same reason.
    """
    wanted = use_key_vault()
    vault_url = os.getenv("HELIX_KEY_VAULT_URL", "").strip()

    if wanted is False:
        logger.info(
            "HELIX_USE_KEY_VAULT=false - reading secrets from the environment "
            "(.env) and NOT from Azure Key Vault. Intended for local "
            "development and offline bring-up."
        )
        return

    if wanted is True and not vault_url:
        msg = (
            "HELIX_USE_KEY_VAULT=true but HELIX_KEY_VAULT_URL is not set. "
            "Refusing to fall back to environment secrets -- that is how a "
            "deployment ends up serving with development credentials and "
            "nothing says so."
        )
        raise RuntimeError(msg)

    if not vault_url:
        return

    from azure.identity import DefaultAzureCredential
    from azure.keyvault.secrets import SecretClient

    # Same construction `app/connect/vault.py` uses for the connector vault,
    # so one identity and one set of vault permissions serve both purposes.
    # BOUNDED, because this runs at IMPORT time and a hang here is a hang with
    # no error anywhere. Without explicit timeouts the SDK will wait on a
    # stalled socket indefinitely: `uvicorn --reload` re-imports this module on
    # every file change, so one unresponsive call left the reload child alive,
    # holding no database connection, never binding its port, printing nothing.
    # A vault that cannot answer in a few seconds must fail loudly, not wedge
    # the process -- `resolve_backend_secrets_from_key_vault` raises on failure
    # and the caller reports which secret it was.
    credential = DefaultAzureCredential(exclude_interactive_browser_credential=True)
    client = SecretClient(
        vault_url=vault_url,
        credential=credential,
        retry_total=2,
        retry_connect=2,
        retry_read=2,
        retry_backoff_factor=0.5,
        connection_timeout=5,
        read_timeout=10,
    )

    # DATABASE_URL is the floor -- Helix cannot start without it. MIGRATION_
    # DATABASE_URL is deliberately NOT here: `config.py` defaults it to `""`
    # with no validator that requires it, and the alembic DSN-resolution
    # chain (`_upgrade_schema()`) falls back to `database_url` when it is
    # empty. Demanding a vault entry for it unconditionally would refuse to
    # boot a deployment that runs perfectly well today on one connection.
    always_required = {"HELIX_DATABASE_URL"}

    # HELIX_<X> -> the env var naming the Key Vault secret that holds it.
    # Unset means "not used by this deployment" for everything outside
    # `always_required` -- the object-store and evidence-export keys are
    # blank on any deployment that has not configured that feature at all.
    mappings = {
        "HELIX_DATABASE_URL": "HELIX_KEY_VAULT_DATABASE_URL_SECRET_NAME",
        "HELIX_MIGRATION_DATABASE_URL": "HELIX_KEY_VAULT_MIGRATION_DATABASE_URL_SECRET_NAME",
        "HELIX_PLATFORM_SERVICE_KEY": "HELIX_KEY_VAULT_PLATFORM_SERVICE_KEY_SECRET_NAME",
        "HELIX_APP_GRANT_SERVICE_KEY": "HELIX_KEY_VAULT_APP_GRANT_SERVICE_KEY_SECRET_NAME",
        "HELIX_MCP_SERVICE_API_KEY": "HELIX_KEY_VAULT_MCP_SERVICE_API_KEY_SECRET_NAME",
        "HELIX_REDIS_PASSWORD": "HELIX_KEY_VAULT_REDIS_PASSWORD_SECRET_NAME",
        "HELIX_EVIDENCE_AZURE_ACCOUNT_KEY": "HELIX_KEY_VAULT_EVIDENCE_AZURE_ACCOUNT_KEY_SECRET_NAME",
        "HELIX_EVIDENCE_AZURE_SAS_TOKEN": "HELIX_KEY_VAULT_EVIDENCE_AZURE_SAS_TOKEN_SECRET_NAME",
        "HELIX_OBJECT_STORE_ACCESS_KEY": "HELIX_KEY_VAULT_OBJECT_STORE_ACCESS_KEY_SECRET_NAME",
        "HELIX_OBJECT_STORE_SECRET_KEY": "HELIX_KEY_VAULT_OBJECT_STORE_SECRET_KEY_SECRET_NAME",
    }

    for env_name, secret_name_env in mappings.items():
        secret_name = (os.getenv(secret_name_env) or "").strip()
        if not secret_name:
            if env_name in always_required:
                msg = (
                    f"{secret_name_env} is required: {env_name} has no vault "
                    f"secret name and Helix cannot start without it."
                )
                raise RuntimeError(msg)
            # Not declared, so not used by this deployment.
            continue
        try:
            secret_value = client.get_secret(secret_name).value
        except Exception as exc:  # noqa: BLE001
            msg = f"Key Vault secret '{secret_name}' for {env_name} could not be read: {exc}"
            raise RuntimeError(msg) from exc
        if not secret_value:
            msg = f"Key Vault secret '{secret_name}' for {env_name} was not found or is empty."
            raise RuntimeError(msg)
        os.environ[env_name] = secret_value
