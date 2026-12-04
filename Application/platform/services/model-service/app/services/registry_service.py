"""CRUD operations for the model registry."""

from __future__ import annotations

import os
from pathlib import Path

import asyncio
import logging
from datetime import datetime, timezone
from functools import lru_cache
from uuid import UUID

from cachetools import TTLCache
from fastapi import HTTPException
from sqlalchemy import cast, func, or_, select
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.models.registry import (
    ModelRegistry,
    ModelRegistryCreate,
    ModelRegistryRead,
    ModelRegistryUpdate,
    provider_from_storage,
    provider_to_storage,
)
from app.utils.key_vault import LocalSecretStore, KeyVaultConfig, KeyVaultSecretStore, model_api_key_secret_name

logger = logging.getLogger(__name__)


# Hot-path cache for the rate-limit lookup. The registry row is read on every
# inference call to enforce limits, but RPM/TPM rarely change, so a short-TTL
# in-process cache absorbs the load. Invalidated on update_model / delete_model
# so a UI edit takes effect immediately on the replica that served the edit;
# other replicas pick up the change within the TTL.
_RATE_LIMIT_CACHE: TTLCache[UUID, tuple[int | None, int | None]] | None = None


def _get_rate_limit_cache() -> TTLCache[UUID, tuple[int | None, int | None]]:
    global _RATE_LIMIT_CACHE  # noqa: PLW0603
    if _RATE_LIMIT_CACHE is None:
        settings = get_settings()
        _RATE_LIMIT_CACHE = TTLCache(
            maxsize=settings.rate_limit_cache_size,
            ttl=settings.rate_limit_cache_ttl_seconds,
        )
    return _RATE_LIMIT_CACHE


def _invalidate_rate_limit_cache(model_id: UUID) -> None:
    cache = _get_rate_limit_cache()
    cache.pop(model_id, None)

API_KEY_REQUIRED_PROVIDERS = {
    "openai",
    "azure",
    "azure_openai",
    "openai_compatible",
    "groq",
    "openrouter",
    "anthropic",
    "google",
}


@lru_cache(maxsize=1)
def _build_key_vault_store() -> KeyVaultSecretStore | None:
    settings = get_settings()
    config = KeyVaultConfig(
        vault_url=settings.key_vault_url,
        secret_prefix=settings.key_vault_secret_prefix,
    )
    return KeyVaultSecretStore.from_config(config)


def _get_secret_name(row: ModelRegistry) -> str | None:
    return row.api_key_secret_ref


def _use_key_vault() -> bool | None:
    """True / False / None for "decide from the URL".

    THE SAME FLAG AGENTCORE USES, read the same way
    (services/settings/key_vault.py:use_key_vault), so one variable governs the
    deployment rather than each service inventing its own switch.

    None rather than a default is deliberate: an unset flag must keep today's
    behaviour EXACTLY, and today's behaviour is "require the vault".
    """
    raw = os.getenv("USE_KEY_VAULT", "").strip().lower()
    if raw in {"1", "true", "yes", "on"}:
        return True
    if raw in {"0", "false", "no", "off"}:
        return False
    return None


def _local_store_path() -> Path:
    return Path(os.getenv("MODEL_SERVICE_LOCAL_SECRETS_PATH")
                or Path.home() / ".agenthelix" / "model-service-secrets.json")


def _require_key_vault_store() -> KeyVaultSecretStore | LocalSecretStore:
    """The secret store, or a loud refusal.

    USE_KEY_VAULT=false swaps in a file-backed store so the registry can be
    exercised with no Azure dependency -- the same escape hatch AgentCore has,
    for the same reason: without it, registering any model raised
    "Azure Key Vault is required" and the feature could not be used locally at
    all.

    THE DEFAULT IS UNCHANGED. An unset flag still requires the vault, so no
    existing deployment silently starts writing provider keys to disk. Only an
    explicit opt-out does, and it says so at WARNING every time a secret is
    stored -- a service keeping credentials in a file instead of a managed
    vault must not be something you have to infer.
    """
    wanted = _use_key_vault()

    if wanted is False:
        logger.warning(
            "USE_KEY_VAULT=false - model provider API keys are being stored in "
            "%s, in clear, protected only by file permissions. Intended for "
            "local development; NOT a vault.", _local_store_path())
        return LocalSecretStore(_local_store_path())

    key_vault = _build_key_vault_store()
    if key_vault is None:
        msg = (
            "Azure Key Vault is required for model registry secrets. "
            "Set MODEL_SERVICE_KEY_VAULT_URL, or set USE_KEY_VAULT=false to "
            "store them in a local file for development."
        )
        raise RuntimeError(msg)
    return key_vault


async def create_model(
    session: AsyncSession,
    data: ModelRegistryCreate,
) -> ModelRegistryRead:
    """Insert a new model into the registry."""
    settings = get_settings()
    key_vault = _require_key_vault_store()
    provider = (data.provider or "").strip().lower()

    if provider in API_KEY_REQUIRED_PROVIDERS and not data.api_key:
        raise HTTPException(status_code=400, detail="API key is required for this provider.")

    # THE NATURAL KEY, WHICH THIS INSERT NEVER WROTE.
    #
    # `platform_model_registry` is unique on
    # (org_id, provider, model_id, provider_snapshot_id, region), and all
    # three of those columns default to the literal 'unspecified'. Because
    # this insert names its fields one by one -- the same shape that silently
    # dropped `products` above -- every model registered through this service
    # landed with the SAME key: (org, provider, 'unspecified', 'unspecified',
    # 'unspecified'). So an organisation could hold exactly ONE model per
    # provider, and the second one was refused as a duplicate however
    # differently it was named. The 409 blamed "this provider and model name",
    # which was doubly wrong: `model_name` is not in the index at all.
    #
    # `model_id` IS the provider's identifier -- that is what the column
    # means, and it is what Helix already writes. `provider_snapshot_id` is
    # what tells two registrations of one model apart (two accounts, two
    # quotas, two configurations); Helix puts its own key there, and the
    # display name is this side's equivalent. Both are derived here rather
    # than accepted from the caller so the two products cannot disagree about
    # what makes a registration distinct.
    snapshot = "".join(
        ch if ch.isalnum() else "_" for ch in (data.display_name or "").lower()
    ).strip("_")[:60]

    row = ModelRegistry(
        display_name=data.display_name,
        description=data.description,
        provider=provider_to_storage(data.provider),
        model_name=data.model_name,
        model_id=(data.model_name or "unspecified"),
        provider_snapshot_id=(snapshot or "unspecified"),
        model_type=data.model_type,
        base_url=data.base_url,
        environment=data.environment,
        provider_config=data.provider_config,
        capabilities=data.capabilities,
        default_params=data.default_params,
        show_in=data.show_in,
        # WAS MISSING, and the omission was silent: `products` is on
        # `ModelRegistryCreate` and was accepted by the API, then dropped here
        # because this insert names its fields one by one. Every model created
        # through this service landed with `products` unset -- so the "Available
        # in these products" choice had no effect on any model ever onboarded,
        # and `update_model` (which uses `model_dump`, not a field list) was the
        # only way the column could be written at all.
        products=data.products,
        is_active=data.is_active,
        # THE SAME OMISSION AS `products` ABOVE, one column over, and with the
        # same silent shape: `status` is not on `ModelRegistryCreate` at all,
        # so no caller could set it and this insert never named it. Every row
        # created through this service landed at the table default `proposed`.
        #
        # That is invisible in Agent Fabric and fatal in Helix, because the two
        # products spell "usable" differently: Agent Fabric's readers filter on
        # `is_active`, Helix's on `status`. A model a super admin onboarded
        # showed `Active` in Agent Fabric and `inactive` in Helix, for every
        # role in the org, because `is_active` was written and `status` was not.
        #
        # DERIVED, NOT ACCEPTED, for the reason `model_id` and
        # `provider_snapshot_id` are derived above: the two products must not
        # be able to disagree. `approved` is the only approval state that may
        # activate, so a pending model stays `proposed` and stays invisible in
        # Helix -- which is the gate working, not the bug.
        status=(
            "active"
            if data.is_active and data.approval_status == "approved"
            else "proposed"
        ),
        created_by=data.created_by,
        rate_limit_rpm=data.rate_limit_rpm,
        rate_limit_tpm=data.rate_limit_tpm,
        # Tenancy / RBAC fields
        org_id=data.org_id,
        dept_id=data.dept_id,
        public_dept_ids=data.public_dept_ids,
        created_by_id=data.created_by_id,
        visibility_scope=data.visibility_scope,
        approval_status=data.approval_status,
        requested_by=data.requested_by,
        request_to=data.request_to,
    )

    provider_config = dict(data.provider_config or {})
    row.provider_config = provider_config
    session.add(row)

    if data.api_key:
        await session.flush()
        secret_name = model_api_key_secret_name(
            settings.key_vault_secret_prefix,
            row.id,
            model_type=data.model_type,
            provider=data.provider,
        )
        await asyncio.to_thread(
            key_vault.set_secret,
            secret_name,
            data.api_key,
            tags={"service": "model-service", "type": "provider-api-key"},
        )
        row.provider_config = {
            **provider_config,
            "api_key_source": "azure_key_vault",
        }
        row.api_key_secret_ref = secret_name

    await session.commit()
    await session.refresh(row)
    return ModelRegistryRead.from_orm_model(row)


#: The catalogue's exact-match filters, made forgiving about spelling.
#:
#: `provider=OpenAI` returned NOTHING while `provider=openai` returned
#: everything, and an empty list is not an error: the caller gets a working
#: response describing an empty catalogue. That is worse than a 400, because
#: nobody goes looking for a bug in a request that succeeded. The canvas only
#: escaped it by mapping its display label to a key before calling.
#:
#: Folded on BOTH sides, and the two sides are needed for different reasons.
#:
#: `provider` is held to a canonical vocabulary by
#: `ck_platform_model_registry_provider`, so no row can be stored as
#: `Azure OpenAI` and folding the ARGUMENT is what fixes that column.
#: `environment` and `model_type` carry no such constraint -- `UAT` and `LLM`
#: are storable today, and Agent Fabric displays them in exactly that case --
#: so those need the COLUMN folded as well. One rule for all three rather than
#: two, because which columns happen to have a CHECK today is not something a
#: reader of this filter should have to know, and a constraint that is relaxed
#: later should not quietly reintroduce the bug.
#:
#: Separators fold too, so `Azure OpenAI` and `azure-openai` both reach
#: `azure_openai`. This handles spelling, NOT vocabulary: no folding turns
#: `Custom Model` into `openai_compatible`, and that mapping stays where it
#: belongs, with the product that chose the label.
def _spelled(value: str) -> str:
    return value.strip().lower().replace(" ", "_").replace("-", "_")


#: Two spellings of one provider that are NOT a spelling difference.
#:
#: This service's own `ProviderEnum.AZURE` is `"azure"`, and
#: `ck_platform_model_registry_provider` does not permit that value -- the
#: storable one is `azure_openai`. So a caller using the enum this service
#: publishes filters for a provider no row can ever have and gets an empty
#: catalogue. `API_KEY_REQUIRED_PROVIDERS` above already lists both, which is
#: the codebase acknowledging the split rather than resolving it.
#:
#: Aliased in this direction only. The Agent Fabric form DOES send `azure`;
#: `provider_to_storage` (app/models/registry.py) stores it as `azure_openai`,
#: so no row holds `azure` and mapping it here cannot mis-file a row. The real fix is one vocabulary across the schema,
#: the enum and the UI labels -- a rename with migrations behind it, not
#: something a query filter should decide.
_PROVIDER_ALIASES = {"azure": "azure_openai"}


def _matches(column, value: str):
    """`column` equals `value`, allowing for case and separator differences.

    The exact comparison is kept as the first branch of the OR so an index on
    the column is still usable for the spelling everybody actually sends; the
    folded branch is the safety net, not the fast path.
    """
    folded = func.replace(
        func.replace(func.lower(func.trim(column)), " ", "_"), "-", "_"
    )
    return or_(column == value, folded == _spelled(value))


async def get_models(
    session: AsyncSession,
    *,
    provider: str | None = None,
    environment: str | None = None,
    model_type: str | None = None,
    active_only: bool = True,
    products: str | None = None,
) -> list[ModelRegistryRead]:
    """Return all registry entries, optionally filtered.

    **`products` is the product filter, and it is not cosmetic.**

    NOT `show_in` -- that column already means *where inside Agent Fabric* a
    model appears (`orchestrator` / `agent`), and every Agent Fabric row carries
    those values. Filtering it for `agentfabric` would have emptied Agent
    Fabric's own catalogue. Both products
    now register into this one table. Without this clause, a model onboarded in
    Context Helix -- with a Helix vault credential Agent Fabric cannot resolve --
    appears in Agent Fabric's picker, is selectable in a flow, and fails at the
    first inference with a credential error that names nothing useful.

    A row with no `show_in` counts as every product: those predate the column,
    registered when there was only one place to appear, and hiding them would be
    a silent regression for every one of them.
    """
    stmt = select(ModelRegistry)
    if active_only:
        stmt = stmt.where(ModelRegistry.is_active.is_(True))
    if products:
        stmt = stmt.where(
            or_(
                # A row with no products counts as every product -- and "no
                # products" has TWO spellings in this column, which is what
                # `ModelRegistry.products.is_(None)` alone got wrong.
                #
                # SQL NULL is one, from rows predating the column. The other is
                # the JSON literal `null`, and it is the common one: the column
                # is `Column(JSON)` with a Python default of `None`, and
                # SQLAlchemy's JSON type persists None as the four characters
                # `null` unless `none_as_null=True`. For those rows `IS NULL`
                # is FALSE and `@> '["agentfabric"]'` is FALSE, so BOTH former
                # branches missed and the model vanished from the registry --
                # while Review & Approval, which applies no product filter,
                # still showed it sitting there approved.
                #
                # `jsonb_typeof` answers for both: it returns the string
                # 'null' for the JSON literal, and SQL NULL for a SQL NULL,
                # which the coalesce folds into the same answer.
                #
                # `products` is a JSON column, not JSONB, so the containment
                # operator is unavailable -- cast, or PostgreSQL refuses the
                # statement outright rather than merely running it slowly.
                func.coalesce(
                    func.jsonb_typeof(cast(ModelRegistry.products, JSONB)),
                    "null",
                ) == "null",
                cast(ModelRegistry.products, JSONB).contains([products]),
            )
        )
    if provider:
        canonical = _PROVIDER_ALIASES.get(_spelled(provider), provider)
        stmt = stmt.where(_matches(ModelRegistry.provider, canonical))
    if environment:
        stmt = stmt.where(_matches(ModelRegistry.environment, environment))
    if model_type:
        stmt = stmt.where(_matches(ModelRegistry.model_type, model_type))
    stmt = stmt.order_by(ModelRegistry.provider, ModelRegistry.display_name)

    result = await session.execute(stmt)
    rows = result.scalars().all()
    return [ModelRegistryRead.from_orm_model(r) for r in rows]


async def get_model(session: AsyncSession, model_id: UUID) -> ModelRegistryRead | None:
    """Return a single registry entry by ID."""
    row = await session.get(ModelRegistry, model_id)
    if row is None:
        return None
    return ModelRegistryRead.from_orm_model(row)


async def update_model(
    session: AsyncSession,
    model_id: UUID,
    data: ModelRegistryUpdate,
) -> ModelRegistryRead | None:
    """Update an existing registry entry."""
    settings = get_settings()
    key_vault = _require_key_vault_store()

    row = await session.get(ModelRegistry, model_id)
    if row is None:
        return None

    update_fields = data.model_dump(exclude_unset=True)

    # Handle API key separately
    plain_key = update_fields.pop("api_key", None)
    if (row.provider or "").strip().lower() in API_KEY_REQUIRED_PROVIDERS:
        if not plain_key and not row.api_key_secret_ref:
            raise HTTPException(status_code=400, detail="API key is required for this provider.")
    if plain_key:
        provider_config = dict(row.provider_config or {})
        secret_name = row.api_key_secret_ref or model_api_key_secret_name(
            settings.key_vault_secret_prefix,
            row.id,
            model_type=row.model_type,
            provider=row.provider,
        )
        await asyncio.to_thread(
            key_vault.set_secret,
            secret_name,
            plain_key,
            tags={"service": "model-service", "type": "provider-api-key"},
        )
        provider_config["api_key_source"] = "azure_key_vault"
        row.provider_config = provider_config
        row.api_key_secret_ref = secret_name

    if "provider" in update_fields:
        update_fields["provider"] = provider_to_storage(update_fields["provider"])
    for field, value in update_fields.items():
        setattr(row, field, value)

    row.updated_at = datetime.utcnow()
    session.add(row)
    await session.commit()
    await session.refresh(row)
    _invalidate_rate_limit_cache(row.id)
    return ModelRegistryRead.from_orm_model(row)


async def delete_model(session: AsyncSession, model_id: UUID) -> bool:
    """Hard-delete a registry entry. Returns True if the row existed."""
    key_vault = _require_key_vault_store()
    row = await session.get(ModelRegistry, model_id)
    if row is None:
        return False
    secret_name = _get_secret_name(row)
    await session.delete(row)
    await session.commit()
    _invalidate_rate_limit_cache(model_id)
    if key_vault and secret_name:
        try:
            await asyncio.to_thread(key_vault.delete_secret, secret_name)
        except Exception:
            logger.warning("Failed to delete Key Vault secret '%s' for model %s", secret_name, model_id)
    return True


def _decode_helix_envelope(envelope: bytes | None, credential_ref: str) -> str:
    """Unwrap the envelope Helix stored for this model and return its api_key.

    A MIRROR OF `contextlayer/core/app/connect/vault.py::_unwrap`, deliberately
    and only for reading. The envelope is self-describing -- it carries its own
    prefix -- so the format is decided by what was WRITTEN, never by what this
    service is currently configured to use. That is the property that kept
    Helix working across the Key Vault switch while this service broke, and
    copying the switch without it would reproduce the outage here.

    `fernet:` is refused rather than guessed at: the key-encryption key is
    Helix's (`HELIX_VAULT_KEK`) and this service has no business holding it.
    Saying so is better than an empty api_key and a confusing provider error,
    which is the failure this whole function exists to end.
    """
    import base64
    import json as _json

    if envelope is None:
        msg = (f"Model credential '{credential_ref}' has no stored envelope. "
               "The key must be supplied again in the Model Registry.")
        raise RuntimeError(msg)
    envelope = bytes(envelope)

    if envelope.startswith(b"azure:"):
        name = envelope[len(b"azure:"):].decode("utf-8")
        value = _require_key_vault_store().get_secret(name)
        if not value:
            msg = (f"Model credential '{credential_ref}' points at Key Vault "
                   f"secret '{name}', which the vault does not have.")
            raise RuntimeError(msg)
        payload = _json.loads(value)
    elif envelope.startswith(b"dev:"):
        payload = _json.loads(base64.urlsafe_b64decode(envelope[4:]))
    elif envelope.startswith(b"fernet:"):
        msg = ("This model's key was wrapped with Helix's key-encryption key, "
               "which this service does not hold. Re-register the model here, "
               "or store its key in Key Vault.")
        raise RuntimeError(msg)
    else:
        msg = f"Unrecognised credential envelope for '{credential_ref}'."
        raise RuntimeError(msg)

    api_key = payload.get("api_key") or ""
    if not api_key:
        msg = f"Model credential '{credential_ref}' carries no api_key."
        raise RuntimeError(msg)
    return api_key


async def get_decrypted_config(
    session: AsyncSession,
    model_id: UUID,
) -> dict | None:
    """Return the full config with decrypted API key.  Internal use only (chat completions)."""
    row = await session.get(ModelRegistry, model_id)
    if row is None:
        return None

    config: dict = {
        "provider": provider_from_storage(row.provider),
        "model_name": row.model_name,
        "model_type": row.model_type,
        "base_url": row.base_url,
        "environment": row.environment,
        "provider_config": row.provider_config or {},
        "capabilities": row.capabilities or {},
        "default_params": row.default_params or {},
    }

    secret_name = row.api_key_secret_ref

    # A HELIX-REGISTERED MODEL KEEPS ITS KEY SOMEWHERE ELSE.
    #
    # One registry table, two key columns: this service and AgentCore write
    # `api_key_secret_ref`, Helix writes `credential_ref`. Only the first was
    # ever read here, so every model added through Helix resolved to an empty
    # api_key and failed at the provider with "Missing credentials", while the
    # same model answered perfectly inside Helix. Resolved here rather than in
    # each caller because AgentCore already falls back to this endpoint, so one
    # branch fixes both consumers.
    if not secret_name and getattr(row, "credential_ref", None):
        from sqlalchemy import text as _sqltext  # noqa: PLC0415

        envelope = (await session.execute(
            _sqltext("SELECT envelope FROM helix_connection_credentials "
                     " WHERE credential_ref = :r"),
            {"r": row.credential_ref},
        )).scalar()
        # The read is awaited on the session; only the DECODE goes to a thread,
        # because its `azure:` branch makes a blocking vault call. Handing
        # `session.get_bind()` to a thread instead raises MissingGreenlet -- the
        # bind is an async engine and cannot be driven synchronously.
        config["api_key"] = await asyncio.to_thread(
            _decode_helix_envelope, envelope, row.credential_ref,
        )
        return config

    # The vault is required WHEN A SECRET MUST BE FETCHED, not before. This
    # was _require_key_vault_store() at the top of the function, so a model
    # with no api_key_secret_ref -- one whose endpoint needs no key at all,
    # which is the openai_compatible provider's own documented case (Ollama,
    # vLLM, NVIDIA NIM) -- could not serve a single completion without Azure
    # Key Vault, despite never reading a secret. Nothing is weakened: a row
    # that HAS a secret ref still requires the vault, on the line below.
    if secret_name:
        key_vault = _require_key_vault_store()
        secret_value = await asyncio.to_thread(key_vault.get_secret, secret_name)
        if not secret_value:
            msg = f"API key secret '{secret_name}' not found in Azure Key Vault for model {model_id}."
            raise RuntimeError(msg)
        config["api_key"] = secret_value
    else:
        config["api_key"] = ""

    return config


async def get_rate_limits(
    session: AsyncSession,
    model_id: UUID,
) -> tuple[int | None, int | None]:
    """Return ``(rate_limit_rpm, rate_limit_tpm)`` for a model.

    Cache-first; a miss reads the registry row and stores ``(rpm, tpm)`` for
    ``rate_limit_cache_ttl_seconds``. Returns ``(None, None)`` for an unknown
    model -- callers treat that as "unlimited" so a deleted/missing model
    doesn't block inference (the downstream config lookup will surface the
    real error).

    The values returned are normalized: 0 in the column is coerced to None to
    match the "0 means unlimited" contract documented on the schema.
    """
    cache = _get_rate_limit_cache()
    cached = cache.get(model_id)
    if cached is not None:
        return cached

    row = await session.get(ModelRegistry, model_id)
    if row is None:
        return (None, None)

    rpm = row.rate_limit_rpm if row.rate_limit_rpm and row.rate_limit_rpm > 0 else None
    tpm = row.rate_limit_tpm if row.rate_limit_tpm and row.rate_limit_tpm > 0 else None
    cache[model_id] = (rpm, tpm)
    return (rpm, tpm)
