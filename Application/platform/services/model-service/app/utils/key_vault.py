"""Azure Key Vault secret client for model-service."""

from __future__ import annotations
from pathlib import Path
import json
import contextlib

import re
from dataclasses import dataclass, field
from uuid import UUID

from cachetools import TTLCache
from pydantic import BaseModel


class KeyVaultConfig(BaseModel):
    vault_url: str | None = None
    secret_prefix: str = "agentcore-model"


@dataclass(slots=True)
class KeyVaultSecretStore:
    """Thin wrapper around Azure Key Vault SecretClient."""

    _client: object
    secret_prefix: str
    _cache: TTLCache = field(default_factory=lambda: TTLCache(maxsize=512, ttl=600))

    @classmethod
    def from_config(cls, config: KeyVaultConfig) -> "KeyVaultSecretStore | None":
        if not config.vault_url:
            return None

        from azure.identity import DefaultAzureCredential
        from azure.keyvault.secrets import SecretClient

        credential = DefaultAzureCredential(
            exclude_environment_credential=True,
            exclude_interactive_browser_credential=True,
        )

        client = SecretClient(
            vault_url=config.vault_url,
            credential=credential,
            retry_total=5,
            retry_connect=3,
            retry_read=3,
            retry_backoff_factor=0.8,
        )
        return cls(_client=client, secret_prefix=config.secret_prefix)

    def set_secret(self, name: str, value: str, *, tags: dict[str, str] | None = None) -> None:
        self._client.set_secret(name=name, value=value, tags=tags)
        self._cache[name] = value

    def get_secret(self, name: str) -> str | None:
        from azure.core.exceptions import ResourceNotFoundError

        try:
            cached = self._cache.get(name)
            if cached is not None:
                return cached
            value = self._client.get_secret(name).value
            if value is not None:
                self._cache[name] = value
            return value
        except ResourceNotFoundError:
            return None

    def delete_secret(self, name: str) -> None:
        self._client.begin_delete_secret(name)


def sanitize_secret_name(name: str) -> str:
    """Normalize to Key Vault supported secret-name characters."""
    normalized = re.sub(r"[^0-9a-zA-Z-]", "-", name).strip("-").lower()
    if not normalized:
        raise ValueError("Secret name is empty after sanitization")
    return normalized[:127]


def _token(value: str | None, *, fallback: str) -> str:
    normalized = re.sub(r"[^0-9a-zA-Z-]", "-", (value or "")).strip("-").lower()
    return normalized or fallback


def model_api_key_secret_name(
    secret_prefix: str,
    model_id: UUID,
    *,
    model_type: str,
    provider: str,
) -> str:
    """Build a compact enterprise-style secret name for model registry API keys."""
    model_type_token = _token(model_type, fallback="llm")
    provider_token = _token(provider, fallback="provider")
    return sanitize_secret_name(f"{secret_prefix}-{model_type_token}-{provider_token}-{model_id.hex}-api-key")


class LocalSecretStore:
    """A file-backed stand-in for Key Vault, for bring-up without Azure.

    WHY THIS EXISTS. `MODEL_SERVICE_KEY_VAULT_URL` is unset in local
    development, so registering a model raised
    "Azure Key Vault is required for model registry secrets" and the registry
    could not be exercised at all. AgentCore already solves this with
    USE_KEY_VAULT=false, which reads its secrets from the environment instead;
    this is the same flag, for a service whose secrets cannot come from the
    environment because they are per-model keys somebody types in.

    WHY A FILE AND NOT A DATABASE COLUMN. `platform_model_registry` stores
    `api_key_secret_ref` -- a NAME, never a value -- and every read path
    already resolves that name through a store. Adding a column for the value
    would put provider credentials in a database three products share and two
    of them can read. A file keeps the blast radius at this host, and the
    reference column keeps working unchanged.

    IT IS NOT A VAULT, and nothing here pretends otherwise: the values are
    written in clear, protected only by file permissions. It is selected only
    by an explicit USE_KEY_VAULT=false and says so loudly at startup.
    """

    def __init__(self, path: Path) -> None:
        self._path = path
        self._path.parent.mkdir(parents=True, exist_ok=True)

    def _read(self) -> dict[str, str]:
        if not self._path.exists():
            return {}
        try:
            return json.loads(self._path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            # A corrupt file must not take the service down: an unreadable
            # store behaves as an empty one, and the missing secret surfaces
            # as the model having no key rather than as a 500 on boot.
            return {}

    def _write(self, data: dict[str, str]) -> None:
        self._path.write_text(json.dumps(data, indent=2), encoding="utf-8")
        with contextlib.suppress(OSError, NotImplementedError):
            # Owner-only. No effect on Windows, which is why it is suppressed
            # rather than relied upon.
            self._path.chmod(0o600)

    def set_secret(self, name: str, value: str,
                   *, tags: dict[str, str] | None = None) -> None:
        if value is None:
            return
        data = self._read()
        data[name] = value
        self._write(data)

    def get_secret(self, name: str) -> str | None:
        return self._read().get(name)

    def delete_secret(self, name: str) -> None:
        data = self._read()
        if data.pop(name, None) is not None:
            self._write(data)
