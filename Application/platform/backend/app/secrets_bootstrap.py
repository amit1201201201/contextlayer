"""Resolve the control plane's OWN bootstrap secrets from Azure Key Vault.

Platform/backend has no `pydantic-settings` `Settings` class -- every module
reads its own `os.environ.get("PLATFORM_...")` directly, on its own schedule.
That makes the safe insertion point simpler than Helix's (see
`contextlayer/core/app/secrets_bootstrap.py` for the harder case) but the
rule is the same: this must run before ANYTHING reads one of the five names
below, so it is called from `main.py` immediately after `load_dotenv()` and
before every `app.api.*` router import (all of which are deliberately late,
`# noqa: E402`, in that file already).

Ported from `agentfabric/backend/base/agentcore/services/settings/key_vault.py`
-- the source of truth for this pattern (`USE_KEY_VAULT` tri-state,
declared-name-means-required, loud failure over silent fallback).
"""
from __future__ import annotations

import logging
import os

logger = logging.getLogger(__name__)


def use_key_vault() -> bool | None:
    """Is Key Vault wanted? True / False / None for "decide from the URL".

    `None` preserves today's behaviour for anyone who has not set the flag
    explicitly: use the vault if `PLATFORM_KEY_VAULT_URL` happens to be set,
    plaintext `.env` otherwise. An explicit `true` with no URL is refused
    rather than silently falling back -- a deployment that believes its
    secrets are vaulted must never end up quietly running on plaintext with
    nothing saying so.
    """
    raw = os.getenv("PLATFORM_USE_KEY_VAULT", "").strip().lower()
    if raw in {"1", "true", "yes", "on"}:
        return True
    if raw in {"0", "false", "no", "off"}:
        return False
    return None


def resolve_backend_secrets_from_key_vault() -> None:
    """Load the control plane's own bootstrap secrets from Key Vault into the environment.

    `PLATFORM_USE_KEY_VAULT=false` reads them from the process environment
    instead -- what `.env` populates -- so the control plane can be brought
    up and exercised with no Azure dependency at all.
    """
    wanted = use_key_vault()
    vault_url = os.getenv("PLATFORM_KEY_VAULT_URL", "").strip()

    if wanted is False:
        logger.info(
            "PLATFORM_USE_KEY_VAULT=false - reading secrets from the "
            "environment (.env) and NOT from Azure Key Vault. Intended for "
            "local development and offline bring-up."
        )
        return

    if wanted is True and not vault_url:
        msg = (
            "PLATFORM_USE_KEY_VAULT=true but PLATFORM_KEY_VAULT_URL is not "
            "set. Refusing to fall back to environment secrets -- that is "
            "how a deployment ends up serving with development credentials "
            "and nothing says so."
        )
        raise RuntimeError(msg)

    if not vault_url:
        return

    from azure.identity import DefaultAzureCredential
    from azure.keyvault.secrets import SecretClient

    # BOUNDED. Same reasoning as the Helix copy of this module: this runs
    # before anything else reads its environment, and an unbounded call to a
    # vault that is not answering wedges the whole process with no error to
    # look at. A few seconds, then fail loudly naming the secret.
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

    # PLATFORM_DATABASE_URL is the floor: without it `_dsn()` in main.py
    # refuses to start (deliberately, no default -- see its own comment).
    # Everything else here is required only if this deployment has declared
    # a vault secret name for it; an unset name means the feature is not in
    # use (there is no OIDC client configured, for instance).
    always_required = {"PLATFORM_DATABASE_URL"}

    mappings = {
        "PLATFORM_DATABASE_URL": "PLATFORM_KEY_VAULT_DATABASE_URL_SECRET_NAME",
        "PLATFORM_SERVICE_KEY": "PLATFORM_KEY_VAULT_SERVICE_KEY_SECRET_NAME",
        # One key per calling service, each held to its own routes (G6; app/deps/auth.py CALLER_ROUTES).
        "PLATFORM_SERVICE_KEY_AGENTCORE": "PLATFORM_KEY_VAULT_SERVICE_KEY_AGENTCORE_SECRET_NAME",
        "PLATFORM_SERVICE_KEY_HELIX": "PLATFORM_KEY_VAULT_SERVICE_KEY_HELIX_SECRET_NAME",
        "PLATFORM_SERVICE_KEY_REPORTER": "PLATFORM_KEY_VAULT_SERVICE_KEY_REPORTER_SECRET_NAME",
        "PLATFORM_SIGNING_KEY_PEM": "PLATFORM_KEY_VAULT_SIGNING_KEY_PEM_SECRET_NAME",
        "PLATFORM_OIDC_CLIENT_SECRET": "PLATFORM_KEY_VAULT_OIDC_CLIENT_SECRET_SECRET_NAME",
        "PLATFORM_REDIS_PASSWORD": "PLATFORM_KEY_VAULT_REDIS_PASSWORD_SECRET_NAME",
    }

    for env_name, secret_name_env in mappings.items():
        secret_name = (os.getenv(secret_name_env) or "").strip()
        if not secret_name:
            if env_name in always_required:
                msg = (
                    f"{secret_name_env} is required: {env_name} has no vault "
                    f"secret name and the control plane cannot start without it."
                )
                raise RuntimeError(msg)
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
