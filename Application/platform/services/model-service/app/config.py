import base64
import hashlib
import os
from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

from app.utils.key_vault import KeyVaultConfig, KeyVaultSecretStore

# Locate the project root .env so we can read WEBUI_SECRET_KEY even when
# this microservice is started as an independent process.
_ROOT_ENV = Path(__file__).resolve().parents[1] / ".env"


def _read_root_env_key(name: str) -> str:
    """Read a single key from the project-root .env file (no shell expansion)."""
    if not _ROOT_ENV.exists():
        return ""
    try:
        for line in _ROOT_ENV.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            if "=" not in line:
                continue
            k, _, v = line.partition("=")
            if k.strip() == name:
                v = v.strip().strip("'\"")
                return v
    except Exception:
        pass
    return ""


def _derive_encryption_key() -> str:
    """Derive a Fernet-compatible encryption key.

    Resolution order (matches the main backend):
      1. MODEL_SERVICE_ENCRYPTION_KEY  (explicit, set in .env)
      2. MODEL_REGISTRY_ENCRYPTION_KEY (shared with the main backend)
      3. Derive from WEBUI_SECRET_KEY via SHA-256 → base64url
      4. Derive from a built-in default (dev only)
    """
    key = os.getenv("MODEL_SERVICE_ENCRYPTION_KEY", "").strip()
    if key and key != "your-secret-key-here" and key != "your-fernet-key-here":
        return key

    key = os.getenv("MODEL_REGISTRY_ENCRYPTION_KEY", "").strip()
    if key:
        return key

    # Try OS env first, then fall back to reading the root .env file directly.
    raw = os.getenv("WEBUI_SECRET_KEY", "").strip()
    if not raw:
        raw = _read_root_env_key("WEBUI_SECRET_KEY")
    if not raw:
        raw = "default-agentcore-registry-key"

    derived = hashlib.sha256(raw.encode()).digest()
    return base64.urlsafe_b64encode(derived).decode()


class Settings(BaseSettings):
    api_key: str = ""
    host: str = "0.0.0.0"
    port: int = 8001
    log_level: str = "info"
    cors_origins: str = "*"
    default_timeout: int = 300
    max_retries: int = 1
    database_url: str | None = None
    encryption_key: str = ""
    key_vault_url: str | None = None
    key_vault_secret_prefix: str = "agentcore-model"
    key_vault_api_key_secret_name: str | None = None
    key_vault_database_url_secret_name: str | None = None
    # A second key for GET /models/{id}/config, which returns decrypted provider keys (G2). Only Agent Fabric holds it,
    # so a leaked sidecar key alone exposes no credential.
    config_key: str = ""
    key_vault_config_key_secret_name: str | None = None

    # Rate limiting (per-model RPM + TPM, Redis-backed across replicas). The
    # actual Redis connection details (REDIS_HOST, REDIS_PORT, REDIS_SSL,
    # REDIS_ENTRA_SCOPE, etc.) are read unprefixed from the environment via
    # ``app.services.redis_client`` -- same convention as the main backend so
    # all services point at one managed Azure Cache instance.
    rate_limit_enabled: bool = True
    # Defaults applied when a registry row leaves the field NULL. None = unlimited.
    rate_limit_default_rpm: int | None = None
    rate_limit_default_tpm: int | None = None
    # "open": Redis outage degrades to allow-all (logged WARN).
    # "closed": Redis outage returns 503 to callers.
    rate_limit_fail_mode: str = "open"
    # In-process cache TTL for the (rpm, tpm) lookup off the registry row.
    rate_limit_cache_ttl_seconds: int = 30
    rate_limit_cache_size: int = 1024

    model_config = SettingsConfigDict(
        env_prefix="MODEL_SERVICE_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )


@lru_cache
def get_settings() -> Settings:
    settings = Settings()
    # If the .env placeholder was loaded, derive a real key instead
    if not settings.encryption_key or settings.encryption_key in (
        "your-secret-key-here",
        "your-fernet-key-here",
    ):
        settings.encryption_key = _derive_encryption_key()

    # Resolve required runtime secrets from Azure Key Vault (no fallback to plain .env values).
    if settings.key_vault_url:
        kv_store = KeyVaultSecretStore.from_config(
            KeyVaultConfig(
                vault_url=settings.key_vault_url,
                secret_prefix=settings.key_vault_secret_prefix,
            )
        )

        def _resolve_required_secret(secret_name: str, setting_name: str) -> str:
            if kv_store is None:
                msg = "Azure Key Vault client is not initialized. Check MODEL_SERVICE_KEY_VAULT_URL."
                raise RuntimeError(msg)
            secret_value = kv_store.get_secret(secret_name)
            if not secret_value:
                msg = f"Key Vault secret '{secret_name}' for {setting_name} was not found or is empty."
                raise RuntimeError(msg)
            return secret_value

        # THE DECLARED NAME IS THE SWITCH.
        #
        # Both names were demanded the moment a vault URL was present, so
        # pointing this service at a vault required every secret to be seeded
        # first -- and a deployment that had not seeded them could not start at
        # all. Worse, the trigger was the URL rather than USE_KEY_VAULT, so
        # "switch off, URL set" was vault mode with nothing in it.
        #
        # Naming a secret means "it is in the vault, fetch it, and fail if it is
        # not there". Leaving it unset means this deployment keeps the value it
        # already has in its environment. A missing DECLARED secret is still an
        # error: somebody named it on purpose, and starting with it silently
        # empty is the failure that finds you later.
        if (settings.key_vault_api_key_secret_name or "").strip():
            settings.api_key = _resolve_required_secret(
                settings.key_vault_api_key_secret_name.strip(),
                "MODEL_SERVICE_API_KEY",
            )
        if (settings.key_vault_config_key_secret_name or "").strip():
            settings.config_key = _resolve_required_secret(
                settings.key_vault_config_key_secret_name.strip(),
                "MODEL_SERVICE_CONFIG_KEY",
            )
        if (settings.key_vault_database_url_secret_name or "").strip():
            settings.database_url = _resolve_required_secret(
                settings.key_vault_database_url_secret_name.strip(),
                "MODEL_SERVICE_DATABASE_URL",
            )

    return settings
