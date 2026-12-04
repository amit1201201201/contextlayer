"""McpRegistry SQLModel table and Pydantic request/response schemas."""

from __future__ import annotations

from datetime import datetime, timezone
from uuid import UUID, uuid4

from pydantic import BaseModel, computed_field
from sqlalchemy import JSON, Column, Text
from sqlmodel import Field, SQLModel


# ---------------------------------------------------------------------------
# SQLModel table
# ---------------------------------------------------------------------------

class McpRegistry(SQLModel, table=True):
    """Global MCP server configuration stored in the registry."""

    __tablename__ = "agentcore_mcp_registry"

    id: UUID = Field(default_factory=uuid4, primary_key=True)
    server_name: str = Field(nullable=False, index=True, unique=True)
    description: str | None = Field(default=None, sa_column=Column(Text, nullable=True))
    # "streamable_http" | "sse" | "stdio".
    #
    # `streamable_http` is the transport MCP standardised on in 2025 and
    # what every current server speaks, Helix included: one endpoint
    # answering POST/GET/DELETE with the session in an `Mcp-Session-Id`
    # header. `sse` is the 2024 two-endpoint transport, kept because
    # servers in the field still speak only that. They are NOT
    # interchangeable and cannot be told apart from the URL, which is why
    # this column exists rather than being inferred at connect time.
    mode: str = Field(nullable=False)

    # SSE-specific
    url: str | None = Field(default=None)

    # STDIO-specific
    command: str | None = Field(default=None)
    args: list | None = Field(default=None, sa_column=Column(JSON, nullable=True))

    # Secret references (stored in Azure Key Vault)
    env_vars_secret_ref: str | None = Field(default=None, sa_column=Column(Text, nullable=True))
    headers_secret_ref: str | None = Field(default=None, sa_column=Column(Text, nullable=True))
    #: Key Vault reference to this server's OAuth client credentials.
    #:
    #: The alternative -- pasting a bearer token into `headers` -- works for
    #: one token lifetime. Governed servers issue short-lived
    #: client-credentials tokens, so such a row silently 401s within the hour
    #: with nothing in the registry to explain it, and revoking the grant
    #: behind the token does not revoke the row. Storing the credentials and
    #: minting per connection makes revocation take effect at the next mint.
    auth_secret_ref: str | None = Field(default=None, sa_column=Column(Text, nullable=True))

    is_active: bool = Field(default=True)
    created_by: str | None = Field(default=None, nullable=True)

    # Tenancy / RBAC columns (shared DB — no FK constraints in microservice)
    # DECO-08 - was default="DEV". The monolith's model for this same table
    # says "UAT" and the DATABASE default is 'UAT', so this service was the
    # only one of the three writing DEV. api/mcp_registry.py:95 quietly
    # rewrites test/dev -> uat on the way in, which is why nobody noticed: the
    # divergence was papered over rather than caught.
    deployment_env: str = Field(default="UAT", nullable=False, index=True)
    status: str = Field(default="disconnected", nullable=False)
    visibility: str = Field(default="private", nullable=False)
    public_scope: str | None = Field(default=None, nullable=True)
    public_dept_ids: list[str] | None = Field(default=None, sa_column=Column(JSON, nullable=True))
    #: Which SUB-PRODUCT may consume this server: ["agentfabric"], ["helix"],
    #: or both. NULL means every product -- rows written before the column
    #: existed were registered when there was one product that could reach
    #: them, and narrowing them would take working servers off the page that
    #: registered them.
    #:
    #: A column of its own rather than a reuse of `deployment_env` or
    #: `visibility`: neither means "which product", and the model registry
    #: already paid for that conflation once.
    products: list[str] | None = Field(default=None, sa_column=Column(JSON, nullable=True))
    shared_user_ids: list[str] | None = Field(default=None, sa_column=Column(JSON, nullable=True))
    org_id: UUID | None = Field(default=None, nullable=True, index=True)
    dept_id: UUID | None = Field(default=None, nullable=True, index=True)
    approval_status: str = Field(default="approved", nullable=False, index=True)
    requested_by: UUID | None = Field(default=None, nullable=True, index=True)
    request_to: UUID | None = Field(default=None, nullable=True, index=True)
    created_by_id: UUID | None = Field(default=None, nullable=True, index=True)

    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    updated_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))


# ---------------------------------------------------------------------------
# Request schemas
# ---------------------------------------------------------------------------

class McpRegistryCreate(BaseModel):
    """Payload for registering a new MCP server."""

    server_name: str
    description: str | None = None
    mode: str  # "streamable_http" | "sse" | "stdio"
    url: str | None = None
    command: str | None = None
    args: list[str] | None = None
    env_vars: dict[str, str] | None = None  # plain-text; stored in Azure Key Vault
    headers: dict[str, str] | None = None  # plain-text; stored in Azure Key Vault
    #: `{"type": "oauth_client_credentials", "token_url": ..., "client_id": ...,
    #:   "client_secret": ..., "scope": ...}` -- stored in Key Vault, never
    #: returned. A fresh bearer is minted per connection from these.
    auth: dict[str, str] | None = None
    is_active: bool = True
    created_by: str | None = None
    deployment_env: str = "UAT"
    status: str = "disconnected"
    org_id: UUID | None = None
    dept_id: UUID | None = None
    visibility: str = "private"
    public_scope: str | None = None
    public_dept_ids: list[str] | None = None
    products: list[str] | None = None
    shared_user_ids: list[str] | None = None
    approval_status: str = "approved"
    requested_by: UUID | None = None
    request_to: UUID | None = None
    created_by_id: UUID | None = None


class McpRegistryUpdate(BaseModel):
    """Payload for updating an existing MCP server. All fields optional."""

    server_name: str | None = None
    description: str | None = None
    mode: str | None = None
    url: str | None = None
    command: str | None = None
    args: list[str] | None = None
    env_vars: dict[str, str] | None = None  # plain-text; updated in Azure Key Vault if provided
    headers: dict[str, str] | None = None  # plain-text; updated in Azure Key Vault if provided
    #: `{"type": "oauth_client_credentials", "token_url": ..., "client_id": ...,
    #:   "client_secret": ..., "scope": ...}` -- stored in Key Vault, never
    #: returned. A fresh bearer is minted per connection from these.
    auth: dict[str, str] | None = None
    is_active: bool | None = None
    deployment_env: str | None = None
    status: str | None = None
    org_id: UUID | None = None
    dept_id: UUID | None = None
    visibility: str | None = None
    public_scope: str | None = None
    public_dept_ids: list[str] | None = None
    products: list[str] | None = None
    shared_user_ids: list[str] | None = None
    approval_status: str | None = None
    requested_by: UUID | None = None
    request_to: UUID | None = None
    created_by: str | None = None
    created_by_id: UUID | None = None


# ---------------------------------------------------------------------------
# Response schema
# ---------------------------------------------------------------------------

class McpRegistryRead(BaseModel):
    """Safe representation returned to callers - never includes encrypted secrets."""

    id: UUID
    server_name: str
    description: str | None = None
    mode: str
    url: str | None = None
    command: str | None = None
    args: list[str] | None = None
    is_active: bool
    created_by: str | None = None
    deployment_env: str = "UAT"
    status: str = "disconnected"
    org_id: UUID | None = None
    dept_id: UUID | None = None
    visibility: str = "private"
    public_scope: str | None = None
    public_dept_ids: list[str] | None = None
    products: list[str] | None = None
    shared_user_ids: list[str] | None = None
    approval_status: str = "approved"
    requested_by: UUID | None = None
    request_to: UUID | None = None
    created_by_id: UUID | None = None
    created_at: datetime
    updated_at: datetime

    _has_env_vars: bool = False
    _has_headers: bool = False

    @computed_field  # type: ignore[prop-decorator]
    @property
    def has_env_vars(self) -> bool:
        return self._has_env_vars

    @computed_field  # type: ignore[prop-decorator]
    @property
    def has_headers(self) -> bool:
        return self._has_headers

    model_config = {"from_attributes": True}

    @classmethod
    def from_orm_model(cls, row: McpRegistry) -> "McpRegistryRead":
        obj = cls.model_validate(row)
        object.__setattr__(obj, "_has_env_vars", bool(row.env_vars_secret_ref))
        object.__setattr__(obj, "_has_headers", bool(row.headers_secret_ref))
        return obj


# ---------------------------------------------------------------------------
# Test-connection request
# ---------------------------------------------------------------------------

class McpTestConnectionRequest(BaseModel):
    mode: str  # "streamable_http" | "sse" | "stdio"
    url: str | None = None
    command: str | None = None
    args: list[str] | None = None
    env_vars: dict[str, str] | None = None
    headers: dict[str, str] | None = None
    auth: dict[str, str] | None = None


class McpTestConnectionResponse(BaseModel):
    success: bool
    message: str
    tools_count: int | None = None
    tools: list[McpToolInfo] | None = None


# ---------------------------------------------------------------------------
# Probe response (registered server)
# ---------------------------------------------------------------------------

class McpToolInfo(BaseModel):
    """Information about a single tool discovered on an MCP server."""
    name: str
    description: str


class McpProbeResponse(BaseModel):
    """Response from probing a registered MCP server for connectivity and tools."""
    success: bool
    message: str
    tools_count: int | None = None
    tools: list[McpToolInfo] | None = None
