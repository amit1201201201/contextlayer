"""Azure Key Vault helpers for backend runtime secrets."""

from __future__ import annotations

import os
from dataclasses import dataclass, field

from cachetools import TTLCache

from pydantic import BaseModel


class KeyVaultConfig(BaseModel):
    vault_url: str | None = None
    secret_prefix: str = "agentcore"


@dataclass(slots=True)
class KeyVaultSecretStore:
    """Thin wrapper around Azure Key Vault SecretClient."""

    _client: object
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
        return cls(_client=client)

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

    def set_secret(self, name: str, value: str) -> None:
        if value is None:
            return
        self._client.set_secret(name=name, value=value)
        self._cache[name] = value


def use_key_vault() -> bool | None:
    """Is Key Vault wanted? True / False / None for "decide from the URL".

    DECO-BRINGUP. `USE_KEY_VAULT` makes the intent EXPLICIT, which the previous
    arrangement did not: whether secrets came from Azure or from the process
    environment was decided by whether AGENTCORE_KEY_VAULT_URL happened to be
    a non-empty string.

    That is a silent switch. An empty or misspelled URL in production does not
    fail -- it quietly falls through to whatever the environment already holds,
    which is the exact shape of the last three defects found in this repository
    (the stamped migrations, the .env override, the pinned alembic URL).

    Returning None rather than defaulting to True or False is deliberate: an
    unset flag must keep today's behaviour EXACTLY, and today's behaviour is
    "use the vault if a URL is set".
    """
    raw = os.getenv("USE_KEY_VAULT", "").strip().lower()
    if raw in {"1", "true", "yes", "on"}:
        return True
    if raw in {"0", "false", "no", "off"}:
        return False
    return None


def resolve_backend_secrets_from_key_vault() -> None:
    """Load required backend secrets from Azure Key Vault into environment.

    USE_KEY_VAULT=false reads them from the process environment instead --
    which is what `.env` populates -- so AgentCore can be brought up and
    exercised with no Azure dependency at all.
    """
    from loguru import logger

    wanted = use_key_vault()
    vault_url = os.getenv("AGENTCORE_KEY_VAULT_URL", "").strip()

    if wanted is False:
        # Say so at INFO. A process reading its secrets from a file on disk
        # instead of a managed vault must not be a thing you have to infer
        # from the absence of a log line.
        logger.info(
            "USE_KEY_VAULT=false - reading secrets from the environment "
            "(.env) and NOT from Azure Key Vault. Intended for local "
            "development and offline bring-up.")
        return

    if wanted is True and not vault_url:
        # The case the old code handled silently, and the reason this flag
        # exists: asking for the vault and not getting it must be loud.
        msg = ("USE_KEY_VAULT=true but AGENTCORE_KEY_VAULT_URL is not set. "
               "Refusing to fall back to environment secrets -- that is how a "
               "deployment ends up serving with development credentials and "
               "nothing says so.")
        raise RuntimeError(msg)

    if not vault_url:
        return

    kv_store = KeyVaultSecretStore.from_config(
        KeyVaultConfig(
            vault_url=vault_url,
            secret_prefix=os.getenv("AGENTCORE_KEY_VAULT_SECRET_PREFIX", "agentcore").strip() or "agentcore",
        )
    )
    if kv_store is None:
        msg = "Azure Key Vault client is not initialized. Check AGENTCORE_KEY_VAULT_URL."
        raise RuntimeError(msg)

    mappings = {
        "DATABASE_URL": "AGENTCORE_KEY_VAULT_DATABASE_URL_SECRET_NAME",
        "AGENTCORE_SECRET_KEY": "AGENTCORE_KEY_VAULT_SECRET_KEY_SECRET_NAME",
        "AZURE_CLIENT_SECRET": "AGENTCORE_KEY_VAULT_AZURE_CLIENT_SECRET_SECRET_NAME",
        "MODEL_SERVICE_API_KEY": "AGENTCORE_KEY_VAULT_MODEL_SERVICE_API_KEY_SECRET_NAME",
        "MODEL_SERVICE_CONFIG_KEY": "AGENTCORE_KEY_VAULT_MODEL_SERVICE_CONFIG_KEY_SECRET_NAME",
        "HELIX_APP_GRANT_SERVICE_KEY": "AGENTCORE_KEY_VAULT_HELIX_APP_GRANT_SERVICE_KEY_SECRET_NAME",
        "MCP_SERVICE_API_KEY": "AGENTCORE_KEY_VAULT_MCP_SERVICE_API_KEY_SECRET_NAME",
        "GUARDRAILS_SERVICE_API_KEY": "AGENTCORE_KEY_VAULT_GUARDRAILS_SERVICE_API_KEY_SECRET_NAME",
        "PINECONE_SERVICE_API_KEY": "AGENTCORE_KEY_VAULT_PINECONE_SERVICE_API_KEY_SECRET_NAME",
        "GRAPH_RAG_SERVICE_API_KEY": "AGENTCORE_KEY_VAULT_GRAPH_RAG_SERVICE_API_KEY_SECRET_NAME",
        "GITHUB_TOKEN": "AGENTCORE_KEY_VAULT_GITHUB_TOKEN_SECRET_NAME",
        "ADO_TOKEN": "AGENTCORE_KEY_VAULT_ADO_TOKEN_SECRET_NAME",
        "NEO4J_PASSWORD": "AGENTCORE_KEY_VAULT_NEO4J_PASSWORD_SECRET_NAME",
        "LTM_EMBEDDING_API_KEY": "AGENTCORE_KEY_VAULT_LTM_EMBEDDING_API_KEY_SECRET_NAME",
        "LTM_PINECONE_API_KEY":"AGENTCORE_KEY_VAULT_LTM_PINECONE_API_KEY_SECRET_NAME",
        "AGENTCORE_INTERNAL_SECRET": "AGENTCORE_KEY_VAULT_INTERNAL_SECRET_SECRET_NAME",
    }

    # WHAT A DEPLOYMENT ACTUALLY USES, not what the platform can do.
    #
    # This demanded all fourteen names unconditionally, so turning Key Vault on
    # required a deployment to have a Neo4j password, a Pinecone key, a GitHub
    # token and an ADO token in the vault whether or not it ran any of those.
    # Measured on the local estate: two of the fourteen had values and twelve
    # were empty, so the switch could not be turned on at all without inventing
    # secrets -- and a NEO4J_PASSWORD of "unset" sitting in a vault is worse
    # than an absent one, because it reads as configured.
    #
    # THE NAME IS THE DECLARATION. Setting
    # `AGENTCORE_KEY_VAULT_NEO4J_PASSWORD_SECRET_NAME` says "this deployment
    # uses Neo4j and its password is in the vault under this name" -- and then
    # it must resolve, exactly as before. Leaving it unset says the deployment
    # does not use Neo4j. That is precisely the rule `optional_mappings` below
    # already states in its own comment; it was simply never applied to this
    # list.
    #
    # `ALWAYS_REQUIRED` is the floor: without a database URL the process cannot
    # start at all, so a missing one is a start-up refusal rather than a feature
    # this deployment has chosen not to configure.
    always_required = {"DATABASE_URL"}

    for env_name, secret_name_env in mappings.items():
        secret_name = (os.getenv(secret_name_env) or "").strip()
        if not secret_name:
            if env_name in always_required:
                msg = (
                    f"{secret_name_env} is required: {env_name} has no vault "
                    f"secret name and the service cannot start without it."
                )
                raise RuntimeError(msg)
            # Not declared, so not used by this deployment. Whatever is already
            # in the environment stands.
            continue
        secret_value = kv_store.get_secret(secret_name)
        if not secret_value:
            # DECLARED AND MISSING is still an error. Somebody named this secret
            # on purpose; resolving it to nothing and carrying on would start a
            # service whose Neo4j password is silently empty.
            msg = f"Key Vault secret '{secret_name}' for {env_name} was not found or is empty."
            raise RuntimeError(msg)
        os.environ[env_name] = secret_value

    # Optional secrets — only loaded if the env var pointing to the secret name is set.
    # These don't break startup if missing (e.g. BACKEND_SERVICE_API_KEY is only needed
    # on deployments that accept cross-region gateway calls).
    optional_mappings = {
        "BACKEND_SERVICE_API_KEY": "AGENTCORE_KEY_VAULT_BACKEND_SERVICE_API_KEY_SECRET_NAME",
        "AZURE_AI_SEARCH_ENDPOINT": "AGENTCORE_KEY_VAULT_AZURE_AI_SEARCH_ENDPOINT_SECRET_NAME",
        "AZURE_AI_SEARCH_API_KEY": "AGENTCORE_KEY_VAULT_AZURE_AI_SEARCH_API_KEY_SECRET_NAME",
        "GRAFANA_API_KEY": "AGENTCORE_KEY_VAULT_GRAFANA_API_KEY_SECRET_NAME",
        "AZURE_PROMETHEUS_CLIENT_SECRET": "AGENTCORE_KEY_VAULT_PROMETHEUS_CLIENT_SECRET_SECRET_NAME",
        "RABBITMQ_URL": "AGENTCORE_KEY_VAULT_RABBITMQ_URL_SECRET_NAME",
        # MiBuddy system LLM + Azure AI Project (company KB)
        "MIBUDDY_API_KEY": "AGENTCORE_KEY_VAULT_MIBUDDY_API_KEY_SECRET_NAME",
        "AZURE_AI_PROJECT_CLIENT_SECRET": "AGENTCORE_KEY_VAULT_AZURE_AI_PROJECT_CLIENT_SECRET_SECRET_NAME",
        # Azure Document Intelligence (`prebuilt-read`) for scanned-PDF OCR.
        # Endpoint stays as a plain env var (it's just a URL); only the key
        # is a secret.
        "AZURE_DOCUMENT_INTELLIGENCE_KEY": "AGENTCORE_KEY_VAULT_AZURE_DOCUMENT_INTELLIGENCE_KEY_SECRET_NAME",
        # Gemini, when LTM_EMBEDDING_PROVIDER (or another component) uses it.
        "GEMINI_API_KEY": "AGENTCORE_KEY_VAULT_GEMINI_API_KEY_SECRET_NAME",
        # THE UNPREFIXED NAME, NOT AGENTCORE_PLATFORM_SERVICE_KEY. This is the
        # one `services/auth/*.py` and `services/auth/invalidation.py` actually
        # read (`os.getenv("PLATFORM_SERVICE_KEY")`) to authenticate calls to
        # the control plane. `AGENTCORE_PLATFORM_SERVICE_KEY` is a second,
        # differently-named copy of the same shared secret used only for
        # package-inventory reporting (`services/packages.py`) -- vaulting
        # that one and not this one would leave every auth call site still
        # reading plaintext.
        "PLATFORM_SERVICE_KEY": "AGENTCORE_KEY_VAULT_PLATFORM_SERVICE_KEY_SECRET_NAME",
        "AGENTCORE_PLATFORM_SERVICE_KEY": "AGENTCORE_KEY_VAULT_AGENTCORE_PLATFORM_SERVICE_KEY_SECRET_NAME",
    }

    for env_name, secret_name_env in optional_mappings.items():
        secret_name = (os.getenv(secret_name_env) or "").strip()
        if not secret_name:
            continue
        secret_value = kv_store.get_secret(secret_name)
        if secret_value:
            os.environ[env_name] = secret_value
