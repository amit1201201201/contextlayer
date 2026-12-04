"""ModelRegistry SQLModel table and Pydantic request/response schemas."""

from __future__ import annotations

from datetime import datetime, timezone
from enum import Enum
from uuid import UUID, uuid4

from pydantic import BaseModel, computed_field
from sqlalchemy import JSON, Column, DateTime, String, Text, text
from sqlmodel import Field, SQLModel


# ---------------------------------------------------------------------------
# Enums
# ---------------------------------------------------------------------------

class ModelEnvironment(str, Enum):
    """Environment where the model is deployed / available."""

    UAT = "uat"
    PROD = "prod"


class ModelVisibilityScope(str, Enum):
    """Visibility scope for model consumption."""

    PRIVATE = "private"
    DEPARTMENT = "department"
    ORGANIZATION = "organization"


class ModelApprovalStatus(str, Enum):
    """Approval lifecycle for model records."""

    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"


# ---------------------------------------------------------------------------
# SQLModel table
# ---------------------------------------------------------------------------

class ModelRegistry(SQLModel, table=True):
    """Persisted model configuration in the registry."""

    __tablename__ = "platform_model_registry"

    id: UUID = Field(default_factory=uuid4, primary_key=True)
    display_name: str = Field(nullable=False)
    description: str | None = Field(default=None, sa_column=Column(Text, nullable=True))
    provider: str = Field(nullable=False, index=True)
    model_name: str = Field(nullable=False)
    model_type: str = Field(default="llm", index=True)  # "llm" or "embedding"
    base_url: str | None = Field(default=None)
    api_key_secret_ref: str | None = Field(default=None, sa_column=Column(Text, nullable=True))

    # Environment tag: uat (default), prod
    environment: str = Field(default=ModelEnvironment.UAT.value, index=True)
    environments: list[str] | None = Field(default=None, sa_column=Column(JSON, nullable=True))
    source_model_id: UUID | None = Field(default=None, foreign_key="platform_model_registry.id", nullable=True, index=True)
    org_id: UUID | None = Field(default=None, foreign_key="platform_organizations.id", nullable=True, index=True)
    dept_id: UUID | None = Field(default=None, foreign_key="platform_org_units.id", nullable=True, index=True)
    public_dept_ids: list[str] | None = Field(default=None, sa_column=Column(JSON, nullable=True))
    created_by_id: UUID | None = Field(default=None, foreign_key="agentcore_user.id", nullable=True, index=True)
    visibility_scope: str = Field(
        default=ModelVisibilityScope.PRIVATE.value,
        sa_column=Column(String(20), nullable=False, server_default=text("'private'")),
    )
    approval_status: str = Field(
        default=ModelApprovalStatus.APPROVED.value,
        sa_column=Column(String(20), nullable=False, server_default=text("'approved'")),
    )
    requested_by: UUID | None = Field(default=None, foreign_key="agentcore_user.id", nullable=True, index=True)
    request_to: UUID | None = Field(default=None, foreign_key="agentcore_user.id", nullable=True, index=True)
    requested_at: datetime | None = Field(default=None, sa_column=Column(DateTime(timezone=True), nullable=True))
    reviewed_at: datetime | None = Field(default=None, sa_column=Column(DateTime(timezone=True), nullable=True))
    reviewed_by: UUID | None = Field(default=None, foreign_key="agentcore_user.id", nullable=True, index=True)
    review_comments: str | None = Field(default=None, sa_column=Column(Text, nullable=True))
    review_attachments: dict | None = Field(default=None, sa_column=Column(JSON, nullable=True))

    # Provider-specific connection fields (azure_deployment, api_version, organization, custom_headers, etc.)
    provider_config: dict | None = Field(default=None, sa_column=Column(JSON, nullable=True))

    # Model capabilities flags
    capabilities: dict | None = Field(default=None, sa_column=Column(JSON, nullable=True))

    # Default inference parameters (temperature, max_tokens, top_p, top_k, thinking_budget, model_kwargs, etc.)
    default_params: dict | None = Field(default=None, sa_column=Column(JSON, nullable=True))

    # Where this model appears: ["orchestrator"], ["agent"], or ["orchestrator", "agent"]
    # NULL = both (backward compatible)
    show_in: list[str] | None = Field(default=None, sa_column=Column(JSON, nullable=True))

    # WHICH PRODUCT this model is offered to: ["helix"], ["agentfabric"], or
    # both. A DIFFERENT AXIS from `show_in`, which says where inside Agent
    # Fabric it appears -- every Agent Fabric row carries
    # show_in = ["orchestrator","agent"], so the two cannot be collapsed.
    #
    # The column has existed in `platform_model_registry` all along; this class
    # simply never declared it, so the value the UI sent was discarded here
    # before it could reach the database. NULL, and the JSON literal `null` the
    # JSON type writes for a Python None, both mean every product.
    products: list[str] | None = Field(default=None, sa_column=Column(JSON, nullable=True))

    is_active: bool = Field(default=True)
    # THE PLATFORM'S OWN LIFECYCLE WORD, AND THIS CLASS NEVER DECLARED IT.
    #
    # `platform_model_registry.status` is NOT NULL DEFAULT 'proposed' and is
    # what HELIX reads: its `helix_models` view calls a row active only when
    # `status = 'active' AND is_active`. Agent Fabric reads `is_active` alone,
    # so the two products disagreed about the same row -- a model approved
    # here stayed `proposed` for ever, invisible in Helix's picker, and
    # nothing raised because an undeclared field is silently unwritable
    # rather than an error. The same trap dropped `products` on this class
    # (ee6ad4b7) and `model_id` on model-service's.
    #
    # The default matches the database's, so a row written by any other path
    # is unchanged by declaring it here.
    status: str = Field(default="proposed", nullable=False)
    created_by: str | None = Field(default=None, nullable=True)

    # Per-model rate limits enforced by model-service / guardrails-service via
    # the shared agentcore_rate_limit module. NULL or 0 = unlimited.
    rate_limit_rpm: int | None = Field(default=None, nullable=True)
    rate_limit_tpm: int | None = Field(default=None, nullable=True)

    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    updated_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))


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
    api_key: str | None = None  # plain-text; encrypted before storage
    environment: str = ModelEnvironment.UAT.value  # defaults to uat
    environments: list[str] | None = None
    visibility_scope: str = ModelVisibilityScope.PRIVATE.value
    org_id: UUID | None = None
    dept_id: UUID | None = None
    public_dept_ids: list[UUID] | None = None
    provider_config: dict | None = None
    capabilities: dict | None = None
    default_params: dict | None = None
    show_in: list[str] | None = None
    products: list[str] | None = None
    is_active: bool = True
    created_by: str | None = None
    created_by_id: UUID | None = None
    rate_limit_rpm: int | None = None
    rate_limit_tpm: int | None = None
    approval_status: str = ModelApprovalStatus.APPROVED.value
    requested_by: UUID | None = None
    request_to: UUID | None = None
    requested_at: datetime | None = None
    reviewed_at: datetime | None = None
    reviewed_by: UUID | None = None
    review_comments: str | None = None
    review_attachments: dict | None = None


class ModelRegistryUpdate(BaseModel):
    """Payload for updating an existing registry entry.  All fields optional."""

    display_name: str | None = None
    description: str | None = None
    provider: str | None = None
    model_name: str | None = None
    model_type: str | None = None  # "llm" or "embedding"
    base_url: str | None = None
    api_key: str | None = None  # plain-text; re-encrypted if provided
    environment: str | None = None
    environments: list[str] | None = None
    visibility_scope: str | None = None
    org_id: UUID | None = None
    dept_id: UUID | None = None
    public_dept_ids: list[UUID] | None = None
    provider_config: dict | None = None
    capabilities: dict | None = None
    default_params: dict | None = None
    show_in: list[str] | None = None
    products: list[str] | None = None
    is_active: bool | None = None
    rate_limit_rpm: int | None = None
    rate_limit_tpm: int | None = None
    approval_status: str | None = None
    requested_by: UUID | None = None
    request_to: UUID | None = None
    requested_at: datetime | None = None
    reviewed_at: datetime | None = None
    reviewed_by: UUID | None = None
    review_comments: str | None = None
    review_attachments: dict | None = None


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
    environments: list[str] | None = None
    source_model_id: UUID | None = None
    org_id: UUID | None = None
    dept_id: UUID | None = None
    public_dept_ids: list[str] | None = None
    visibility_scope: str = ModelVisibilityScope.PRIVATE.value
    approval_status: str = ModelApprovalStatus.APPROVED.value
    created_by_id: UUID | None = None
    requested_by: UUID | None = None
    request_to: UUID | None = None
    requested_at: datetime | None = None
    reviewed_at: datetime | None = None
    reviewed_by: UUID | None = None
    review_comments: str | None = None
    review_attachments: dict | None = None
    provider_config: dict | None = None
    capabilities: dict | None = None
    default_params: dict | None = None
    show_in: list[str] | None = None
    products: list[str] | None = None
    is_active: bool
    created_by: str | None = None
    created_by_email: str | None = None
    rate_limit_rpm: int | None = None
    rate_limit_tpm: int | None = None
    created_at: datetime
    updated_at: datetime

    # Computed from the DB row - tells the frontend whether an API key is stored.
    _has_api_key: bool = False

    @computed_field  # type: ignore[prop-decorator]
    @property
    def has_api_key(self) -> bool:
        return self._has_api_key

    model_config = {"from_attributes": True}

    @classmethod
    def from_orm_model(cls, row: ModelRegistry) -> "ModelRegistryRead":
        obj = cls.model_validate(row)
        object.__setattr__(obj, "_has_api_key", bool(row.api_key_secret_ref))
        return obj


# ---------------------------------------------------------------------------
# Test-connection request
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
