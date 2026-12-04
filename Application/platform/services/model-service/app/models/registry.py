"""ModelRegistry SQLModel table and Pydantic request/response schemas."""

from __future__ import annotations

from datetime import datetime, timezone
from enum import Enum
from uuid import UUID, uuid4

from pydantic import BaseModel, computed_field
from sqlalchemy import JSON, Column, Text
from sqlmodel import Field, SQLModel


# ---------------------------------------------------------------------------
# Provider spelling at the table edge
# ---------------------------------------------------------------------------
# `ck_platform_model_registry_provider` (platform's migrations) only stores
# `azure_openai`, and Helix reads that spelling. This service -- ProviderEnum,
# the adapters, the Agent Fabric form -- says `azure`. Translate on the way
# in and out of the table so neither side has to know the other's word;
# without it no Azure model could be saved at all.
_STORED_PROVIDER = {"azure": "azure_openai"}
_SERVICE_PROVIDER = {stored: service for service, stored in _STORED_PROVIDER.items()}


def provider_to_storage(provider: str | None) -> str | None:
    """The value the provider CHECK accepts for what this service calls `provider`."""
    if provider is None:
        return None
    return _STORED_PROVIDER.get(provider.strip().lower(), provider)


def provider_from_storage(provider: str | None) -> str | None:
    """The value ProviderEnum and the adapters expect for a stored `provider`."""
    if provider is None:
        return None
    return _SERVICE_PROVIDER.get(provider.strip().lower(), provider)


# ---------------------------------------------------------------------------
# Enums
# ---------------------------------------------------------------------------


class ModelEnvironment(str, Enum):
    """Environment where the model is deployed / available."""

    # DECO-08 · `TEST = "test"` REMOVED. The backend's enum for this same table
    # is {uat, prod}; this one carried a third value AND defaulted to it, so a
    # row this service inserted without an explicit environment was a row the
    # monolith's own model does not admit.
    #
    # No microservice runs migrations, so nothing in the database enforced the
    # agreement -- the Python default was the whole contract, and the copies
    # disagreed.
    #
    # Nothing selected, filtered or validated on TEST: its only three uses were
    # the defaults below. Removing it is a default change, not an API change.
    UAT = "uat"
    PROD = "prod"


# ---------------------------------------------------------------------------
# SQLModel table
# ---------------------------------------------------------------------------


class ModelRegistry(SQLModel, table=True):
    """Persisted model configuration in the registry."""

    # ONE REGISTRY, BOTH PRODUCTS. This wrote `agentcore_model_registry`
    # until 0013/0014 -- an AgentCore-prefixed table, from a service that
    # lives in platform/services/. Decision 009 R1 had already folded
    # Helix's registry into platform_model_registry; AgentCore's was the
    # half never carried across, so the same model list existed three
    # times. It exists once now.
    __tablename__ = "platform_model_registry"

    id: UUID = Field(default_factory=uuid4, primary_key=True)
    display_name: str = Field(nullable=False)
    description: str | None = Field(default=None, sa_column=Column(Text, nullable=True))
    provider: str = Field(nullable=False, index=True)
    model_name: str = Field(nullable=False)
    # THE NATURAL KEY, AND IT WAS NOT DECLARED HERE AT ALL.
    #
    # `platform_model_registry` is unique on
    # (org_id, provider, model_id, provider_snapshot_id, region) and all three
    # of these columns are NOT NULL DEFAULT 'unspecified'. Undeclared, they
    # could not be written: `ModelRegistry(model_id=...)` was accepted and
    # silently dropped, exactly as `products` was dropped by the field-by-field
    # insert and as `products` was dropped by AgentCore's Pydantic model
    # (ee6ad4b7). Every row this service wrote therefore took the defaults and
    # shared ONE key, so an organisation could hold exactly one model per
    # provider and the second was refused as a duplicate however it was named.
    #
    # `model_id` is the provider's own identifier; `provider_snapshot_id` tells
    # two registrations of that same model apart (two accounts, two quotas).
    # Both are set in `registry_service.create_model`; the defaults here match
    # the database's so a row written by any other path is unchanged.
    model_id: str = Field(default="unspecified", nullable=False)
    provider_snapshot_id: str = Field(default="unspecified", nullable=False)
    region: str = Field(default="unspecified", nullable=False)
    model_type: str = Field(default="llm", index=True)  # "llm" or "embedding"
    base_url: str | None = Field(default=None)
    # Stores the Azure Key Vault secret reference/name for provider API keys.
    api_key_secret_ref: str | None = Field(default=None, sa_column=Column(Text, nullable=True))
    # THE OTHER PLACE A KEY CAN LIVE, and it is not optional to know about.
    #
    # `platform_model_registry` is one table three products write. Registering
    # through this service or AgentCore fills `api_key_secret_ref` (a Key Vault
    # NAME); registering through Helix fills `credential_ref` instead, pointing
    # at a wrapped envelope in `helix_connection_credentials`. Nothing here
    # mapped this column, so `get_decrypted_config` saw a null secret ref on a
    # perfectly well-provisioned Helix model, returned an empty api_key, and
    # the provider SDK reported "Missing credentials -- set OPENAI_API_KEY".
    # Seven of the estate's thirteen models were unusable outside Helix for
    # that reason alone.
    credential_ref: str | None = Field(default=None, sa_column=Column(Text, nullable=True))
    # The platform's own lifecycle word. Rows written through the catalogue
    # (or by Helix) set `status` and leave `is_active` null, so without this
    # column the read model has no way to tell an active model from a
    # decommissioned one and would report every foreign row inactive.
    #
    # DEFECT-3. THIS WAS `str | None = None, nullable=True` AND IT BROKE EVERY
    # REGISTRATION. The database declares
    #
    #     status text NOT NULL DEFAULT 'proposed'
    #
    # and a Python-side default of `None` does not mean "let the database
    # decide" -- SQLAlchemy puts the column in the INSERT with an explicit
    # NULL, which OVERRIDES the DEFAULT and violates the NOT NULL. Omitting
    # the column entirely would have worked; declaring it nullable with a None
    # default is the one combination that cannot. Every
    # `POST /api/models/registry/` answered 500 NotNullViolation, so no model
    # could be registered, no agent configured and no inference run -- in
    # BOTH products, because this catalogue is shared.
    #
    # The declaration now matches the schema: NOT NULL, same default. Keeping
    # them in step is not optional -- no microservice runs migrations, so a
    # Python-side default is all that stands between an INSERT and a
    # constraint violation. `scripts/check_duplicate_models.py` baselines this
    # class of divergence rather than failing on it, which is why it stayed
    # green while the capability was entirely broken.
    # A literal, not an enum: the database CHECK is the authority here --
    #   status IN ('proposed','approved','active','deprecated','decommissioned')
    # -- and there is no lifecycle enum in this service to import. Inventing
    # one that could drift from that CHECK would recreate the very problem
    # this line is fixing.
    status: str = Field(default="proposed",
                        sa_column=Column(Text, nullable=False,
                                         server_default="proposed"))

    # Environment tag: uat (default), prod -- must match the monolith's enum
    environment: str = Field(default=ModelEnvironment.UAT.value, index=True)

    # Provider-specific connection fields (azure_deployment, api_version, organization, custom_headers, etc.)
    provider_config: dict | None = Field(default=None, sa_column=Column(JSON, nullable=True))

    # Model capabilities flags
    capabilities: dict | None = Field(default=None, sa_column=Column(JSON, nullable=True))

    # Default inference parameters (temperature, max_tokens, top_p, top_k, thinking_budget, model_kwargs, etc.)
    default_params: dict | None = Field(default=None, sa_column=Column(JSON, nullable=True))

    # Where this model should appear WITHIN Agent Fabric: ["orchestrator"],
    # ["agent"], or both. NULL = both (backward compatible).
    show_in: list[str] | None = Field(default=None, sa_column=Column(JSON, nullable=True))

    # Which SUB-PRODUCT this model appears in: ["helix"], ["agentfabric"], or
    # both. NULL = every product.
    #
    # A separate column from `show_in` because they answer different questions,
    # and collapsing them breaks the older one: every Agent Fabric row carries
    # `show_in = ["orchestrator","agent"]`, so filtering that column for
    # "agentfabric" would empty Agent Fabric's own catalogue. Two axes, two
    # columns.
    products: list[str] | None = Field(default=None, sa_column=Column(JSON, nullable=True))

    is_active: bool = Field(default=True)
    created_by: str | None = Field(default=None, nullable=True)

    # Per-model rate limits. None or 0 -> unlimited.
    # rate_limit_rpm: max inference requests per minute, atomic Redis check.
    # rate_limit_tpm: max provider tokens per minute, post-flight debit (a single
    #   large request can overshoot once per window; subsequent requests blocked).
    rate_limit_rpm: int | None = Field(default=None, nullable=True)
    rate_limit_tpm: int | None = Field(default=None, nullable=True)

    # Tenancy / RBAC columns (shared DB — no FK constraints in microservice)
    source_model_id: UUID | None = Field(default=None, nullable=True, index=True)
    org_id: UUID | None = Field(default=None, nullable=True, index=True)
    dept_id: UUID | None = Field(default=None, nullable=True, index=True)
    public_dept_ids: list[str] | None = Field(default=None, sa_column=Column(JSON, nullable=True))
    created_by_id: UUID | None = Field(default=None, nullable=True, index=True)
    visibility_scope: str = Field(default="private", nullable=False)
    approval_status: str = Field(default="approved", nullable=False)
    requested_by: UUID | None = Field(default=None, nullable=True, index=True)
    request_to: UUID | None = Field(default=None, nullable=True, index=True)

    created_at: datetime = Field(default_factory=datetime.utcnow)
    updated_at: datetime = Field(default_factory=datetime.utcnow)


# ---------------------------------------------------------------------------
# Request schemas
# ---------------------------------------------------------------------------


class ModelRegistryCreate(BaseModel):
    """Payload for creating a new registry entry."""

    display_name: str
    description: str | None = None
    provider: str
    model_name: str
    model_type: str = "llm"  # "llm" or "embedding"
    base_url: str | None = None
    api_key: str | None = None  # plain-text; stored in Azure Key Vault
    environment: str = ModelEnvironment.UAT.value
    provider_config: dict | None = None
    capabilities: dict | None = None
    default_params: dict | None = None
    show_in: list[str] | None = None
    products: list[str] | None = None
    is_active: bool = True
    created_by: str | None = None
    rate_limit_rpm: int | None = None
    rate_limit_tpm: int | None = None
    org_id: UUID | None = None
    dept_id: UUID | None = None
    public_dept_ids: list[str] | None = None
    created_by_id: UUID | None = None
    visibility_scope: str = "private"
    approval_status: str = "approved"
    requested_by: UUID | None = None
    request_to: UUID | None = None


class ModelRegistryUpdate(BaseModel):
    """Payload for updating an existing registry entry.  All fields optional."""

    display_name: str | None = None
    description: str | None = None
    provider: str | None = None
    model_name: str | None = None
    model_type: str | None = None
    base_url: str | None = None
    api_key: str | None = None  # plain-text; updated in Azure Key Vault if provided
    environment: str | None = None
    provider_config: dict | None = None
    capabilities: dict | None = None
    default_params: dict | None = None
    show_in: list[str] | None = None
    products: list[str] | None = None
    is_active: bool | None = None
    rate_limit_rpm: int | None = None
    rate_limit_tpm: int | None = None
    org_id: UUID | None = None
    dept_id: UUID | None = None
    public_dept_ids: list[str] | None = None
    visibility_scope: str | None = None
    approval_status: str | None = None
    requested_by: UUID | None = None
    request_to: UUID | None = None


# ---------------------------------------------------------------------------
# Response schema
# ---------------------------------------------------------------------------


class ModelRegistryRead(BaseModel):
    """Safe representation returned to callers - never includes secret values."""

    id: UUID
    display_name: str
    description: str | None = None
    provider: str
    model_name: str
    model_type: str = "llm"
    base_url: str | None = None
    environment: str = ModelEnvironment.UAT.value
    provider_config: dict | None = None
    capabilities: dict | None = None
    default_params: dict | None = None
    show_in: list[str] | None = None
    products: list[str] | None = None
    is_active: bool
    created_by: str | None = None
    rate_limit_rpm: int | None = None
    rate_limit_tpm: int | None = None
    org_id: UUID | None = None
    dept_id: UUID | None = None
    public_dept_ids: list[str] | None = None
    created_by_id: UUID | None = None
    visibility_scope: str = "private"
    approval_status: str = "approved"
    requested_by: UUID | None = None
    request_to: UUID | None = None
    created_at: datetime
    updated_at: datetime

    _has_api_key: bool = False

    @computed_field  # type: ignore[prop-decorator]
    @property
    def has_api_key(self) -> bool:
        return self._has_api_key

    model_config = {"from_attributes": True}

    @classmethod
    def from_orm_model(cls, row: ModelRegistry) -> "ModelRegistryRead":
        """Read a row this service may not have written.

        `platform_model_registry` is now the ONE registry for both products
        (decision 009 R1, merged in 0013/0014). A row created through the
        platform catalogue -- or by Helix -- carries the governance columns and
        NONE of the product ones: no model_name, no model_type, no
        environment, no is_active. Those are nullable precisely so the other
        product is not forced to invent them.

        Validating such a row against this schema raised seven
        `Input should be a valid string` errors and the whole list endpoint
        returned 500 -- one foreign row made every model unreadable. So the
        gaps are filled here, from facts the row does have:

          * model_name  <- display_name. Every registration is named.
          * is_active   <- status == 'active'. The platform's own word for it.
          * updated_at  <- created_at. A row never updated was last changed
                           when it was made; a null datetime is not a truer
                           answer than that.

        The rest fall back to this schema's existing defaults. NOTHING here
        invents a provider or a URL -- a field with no honest source stays
        empty rather than being guessed at.
        """
        data = {
            "id": row.id,
            "display_name": row.display_name,
            "description": row.description,
            "provider": provider_from_storage(row.provider),
            "model_name": row.model_name or row.display_name,
            "model_type": row.model_type or "llm",
            "base_url": row.base_url,
            "environment": row.environment or ModelEnvironment.UAT.value,
            "provider_config": row.provider_config,
            "capabilities": row.capabilities,
            "default_params": row.default_params,
            "show_in": row.show_in,
            "products": row.products,
            "is_active": row.is_active if row.is_active is not None
                         else (getattr(row, "status", None) == "active"),
            "created_by": row.created_by,
            "rate_limit_rpm": row.rate_limit_rpm,
            "rate_limit_tpm": row.rate_limit_tpm,
            "org_id": row.org_id,
            "dept_id": row.dept_id,
            "public_dept_ids": row.public_dept_ids,
            "created_by_id": row.created_by_id,
            "visibility_scope": row.visibility_scope or "private",
            "approval_status": row.approval_status or "approved",
            "requested_by": row.requested_by,
            "request_to": row.request_to,
            "created_at": row.created_at,
            "updated_at": row.updated_at or row.created_at,
        }
        obj = cls.model_validate(data)
        object.__setattr__(obj, "_has_api_key", bool(row.api_key_secret_ref))
        return obj


# ---------------------------------------------------------------------------
# Test-connection schemas
# ---------------------------------------------------------------------------


class TestConnectionRequest(BaseModel):
    provider: str
    model_name: str
    base_url: str | None = None
    api_key: str | None = None
    provider_config: dict | None = None


class TestConnectionResponse(BaseModel):
    success: bool
    message: str
    latency_ms: float | None = None
