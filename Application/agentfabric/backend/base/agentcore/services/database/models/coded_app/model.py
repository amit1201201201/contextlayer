"""Coded agents and apps: code brought from outside the canvas, deployed to Container Apps.

Twelve tables, one question each:

    agentcore_coded_app             what the app is, and who owns it
    agentcore_coded_app_version     each `helix deploy`: the manifest and the uploaded source
    agentcore_coded_app_service     each part of a version and the image built for it
    agentcore_coded_app_deployment  which version runs in which environment
    agentcore_coded_app_secret_ref  which Key Vault secret backs each `${secret:name}`
    agentcore_coded_app_access      who may sign in to the app in each environment
    agentcore_coded_app_promotion   a request to run a version in PROD, and its decision
    agentcore_coded_app_audit       who did what to an app, and when
    agentcore_coded_app_api_key     the key an app calls the platform with (hash only)
    agentcore_coded_app_llm_usage   every model call (and guardrail check) an app made through the gateway
    agentcore_coded_app_trace       the spans an app's code reports (agenthelix.trace)
    agentcore_coded_app_binding     which MCP servers and Context Helix products an app may use, per stage

Nothing here is read by the canvas flow, and nothing in the canvas flow is changed:
these tables are additive (plan decision D7).
"""
from __future__ import annotations

from datetime import datetime, timezone
from uuid import UUID, uuid4

from sqlalchemy import (JSON, BigInteger, Boolean, Column, DateTime, Float, ForeignKey, Index, Integer, String, Text,
                        UniqueConstraint, text)
from sqlmodel import Field, SQLModel


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _ts(**kw) -> Column:
    return Column(DateTime(timezone=True), **kw)


class CodedApp(SQLModel, table=True):
    """One app, as named by `name:` in its helix.yaml. Unique within an organisation."""

    __tablename__ = "agentcore_coded_app"
    # Unique among apps that exist: a deleted app (kept for its audit trail) frees its name (migration codedapp0003).
    __table_args__ = (Index("uq_coded_app_org_name_live", "org_id", "name", unique=True,
                            postgresql_where=text("status <> 'deleted'")),)

    id: UUID = Field(default_factory=uuid4, primary_key=True)
    name: str = Field(sa_column=Column(String(24), nullable=False))
    description: str | None = Field(default=None, sa_column=Column(Text, nullable=True))
    #: cli | git | zip -- how code reaches the platform for this app.
    source: str = Field(default="cli", sa_column=Column(String(10), nullable=False, default="cli"))
    #: active | paused | suspended | deleted. Deletion is soft so the audit trail survives. `suspended` is the kill
    #: switch: the gateway refuses every call with the app's keys or tokens until an admin resumes it.
    status: str = Field(default="active", sa_column=Column(String(20), nullable=False, default="active", index=True))
    #: The most gateway calls a day the app may make, all environments together (unset: no cap). Set by an admin.
    daily_quota: int | None = Field(default=None, sa_column=Column(Integer, nullable=True))
    org_id: UUID = Field(foreign_key="platform_organizations.id", nullable=False, index=True)
    dept_id: UUID | None = Field(default=None, foreign_key="platform_org_units.id", nullable=True, index=True)
    project_id: UUID | None = Field(default=None, foreign_key="agentcore_project.id", nullable=True, index=True)
    created_by: UUID | None = Field(default=None, foreign_key="agentcore_user.id", nullable=True, index=True)
    created_at: datetime = Field(default_factory=_now, sa_column=_ts(nullable=False))
    updated_at: datetime = Field(default_factory=_now, sa_column=_ts(nullable=False))


class CodedAppVersion(SQLModel, table=True):
    """One `helix deploy`. The source snapshot is kept so any version can be rebuilt or downloaded."""

    __tablename__ = "agentcore_coded_app_version"
    __table_args__ = (UniqueConstraint("app_id", "number", name="uq_coded_app_version_number"),)

    id: UUID = Field(default_factory=uuid4, primary_key=True)
    app_id: UUID = Field(sa_column=Column(ForeignKey("agentcore_coded_app.id", ondelete="CASCADE"),
                                          nullable=False, index=True))
    number: int = Field(sa_column=Column(Integer, nullable=False))  # v1, v2, ... per app
    #: helix.yaml as parsed when this version was uploaded.
    manifest: dict = Field(sa_column=Column(JSON, nullable=False))
    #: Blob path of the uploaded source archive, its SHA-256 and size in bytes.
    source_ref: str | None = Field(default=None, sa_column=Column(Text, nullable=True))
    source_sha256: str | None = Field(default=None, sa_column=Column(String(64), nullable=True))
    source_bytes: int | None = Field(default=None, sa_column=Column(BigInteger, nullable=True))
    #: uploaded | building | built | failed
    status: str = Field(default="uploaded", sa_column=Column(String(20), nullable=False, default="uploaded", index=True))
    created_by: UUID | None = Field(default=None, foreign_key="agentcore_user.id", nullable=True, index=True)
    created_at: datetime = Field(default_factory=_now, sa_column=_ts(nullable=False))


class CodedAppService(SQLModel, table=True):
    """One part (service, job or release step) of a version, and the image built for it."""

    __tablename__ = "agentcore_coded_app_service"
    __table_args__ = (UniqueConstraint("version_id", "kind", "name", name="uq_coded_app_service_part"),)

    id: UUID = Field(default_factory=uuid4, primary_key=True)
    version_id: UUID = Field(sa_column=Column(ForeignKey("agentcore_coded_app_version.id", ondelete="CASCADE"),
                                              nullable=False, index=True))
    kind: str = Field(sa_column=Column(String(10), nullable=False))  # service | job | release
    name: str = Field(sa_column=Column(String(24), nullable=False))
    #: <registry>/<repository>:<tag>, plus the immutable digest PROD promotion pins to.
    image: str | None = Field(default=None, sa_column=Column(Text, nullable=True))
    image_digest: str | None = Field(default=None, sa_column=Column(String(80), nullable=True))
    build_run_id: str | None = Field(default=None, sa_column=Column(String(40), nullable=True))
    #: pending | building | built | failed
    status: str = Field(default="pending", sa_column=Column(String(20), nullable=False, default="pending"))
    created_at: datetime = Field(default_factory=_now, sa_column=_ts(nullable=False))


class CodedAppDeployment(SQLModel, table=True):
    """A version deployed to an environment. History: the newest row per environment is current."""

    __tablename__ = "agentcore_coded_app_deployment"
    __table_args__ = (Index("ix_coded_app_deployment_current", "app_id", "environment", "created_at"),)

    id: UUID = Field(default_factory=uuid4, primary_key=True)
    app_id: UUID = Field(sa_column=Column(ForeignKey("agentcore_coded_app.id", ondelete="CASCADE"),
                                          nullable=False, index=True))
    version_id: UUID = Field(sa_column=Column(ForeignKey("agentcore_coded_app_version.id", ondelete="CASCADE"),
                                              nullable=False, index=True))
    environment: str = Field(sa_column=Column(String(10), nullable=False))  # dev | uat | prod
    #: deploying | running | failed | superseded | paused
    status: str = Field(default="deploying", sa_column=Column(String(20), nullable=False, default="deploying"))
    url: str | None = Field(default=None, sa_column=Column(Text, nullable=True))
    detail: str | None = Field(default=None, sa_column=Column(Text, nullable=True))  # why it failed, in words
    deployed_by: UUID | None = Field(default=None, foreign_key="agentcore_user.id", nullable=True, index=True)
    created_at: datetime = Field(default_factory=_now, sa_column=_ts(nullable=False))
    finished_at: datetime | None = Field(default=None, sa_column=_ts(nullable=True))


class CodedAppSecretRef(SQLModel, table=True):
    """Which Key Vault secret backs `${secret:name}` for an app in an environment. Never the value."""

    __tablename__ = "agentcore_coded_app_secret_ref"
    __table_args__ = (UniqueConstraint("app_id", "environment", "name", name="uq_coded_app_secret"),)

    id: UUID = Field(default_factory=uuid4, primary_key=True)
    app_id: UUID = Field(sa_column=Column(ForeignKey("agentcore_coded_app.id", ondelete="CASCADE"),
                                          nullable=False, index=True))
    environment: str = Field(sa_column=Column(String(10), nullable=False))
    name: str = Field(sa_column=Column(String(63), nullable=False))
    key_vault_secret_name: str = Field(sa_column=Column(String(127), nullable=False))
    updated_by: UUID | None = Field(default=None, foreign_key="agentcore_user.id", nullable=True)
    updated_at: datetime = Field(default_factory=_now, sa_column=_ts(nullable=False))


class CodedAppAccess(SQLModel, table=True):
    """A person allowed through an app's sign-in in one environment (Entra object id resolved when added)."""

    __tablename__ = "agentcore_coded_app_access"
    __table_args__ = (UniqueConstraint("app_id", "environment", "email", name="uq_coded_app_access"),)

    id: UUID = Field(default_factory=uuid4, primary_key=True)
    app_id: UUID = Field(sa_column=Column(ForeignKey("agentcore_coded_app.id", ondelete="CASCADE"),
                                          nullable=False, index=True))
    environment: str = Field(sa_column=Column(String(10), nullable=False))
    email: str = Field(sa_column=Column(String(254), nullable=False))
    object_id: str = Field(sa_column=Column(String(36), nullable=False))
    added_by: UUID | None = Field(default=None, foreign_key="agentcore_user.id", nullable=True)
    added_at: datetime = Field(default_factory=_now, sa_column=_ts(nullable=False))


class CodedAppPromotion(SQLModel, table=True):
    """A request to run a version in PROD (plan 4.1). Decided in Review & Approval by the approvers of agent promotion.

    The image digests UAT ran are recorded when the request is made; on approval PROD runs exactly those."""

    __tablename__ = "agentcore_coded_app_promotion"

    id: UUID = Field(default_factory=uuid4, primary_key=True)
    app_id: UUID = Field(sa_column=Column(ForeignKey("agentcore_coded_app.id", ondelete="CASCADE"),
                                          nullable=False, index=True))
    version_id: UUID = Field(sa_column=Column(ForeignKey("agentcore_coded_app_version.id", ondelete="CASCADE"),
                                              nullable=False))
    org_id: UUID = Field(foreign_key="platform_organizations.id", nullable=False, index=True)
    dept_id: UUID | None = Field(default=None, foreign_key="platform_org_units.id", nullable=True)
    #: {service: sha256 digest} as tested in UAT.
    digests: dict = Field(sa_column=Column(JSON, nullable=False))
    #: Who may open the app in PROD once approved: [{"email", "object_id"}].
    access: list = Field(default_factory=list, sa_column=Column(JSON, nullable=False))
    justification: str | None = Field(default=None, sa_column=Column(Text, nullable=True))
    requested_by: UUID | None = Field(default=None, foreign_key="agentcore_user.id", nullable=True, index=True)
    request_to: UUID | None = Field(default=None, foreign_key="agentcore_user.id", nullable=True, index=True)
    reviewed_by: UUID | None = Field(default=None, foreign_key="agentcore_user.id", nullable=True)
    #: None while waiting; approved | rejected
    decision: str | None = Field(default=None, sa_column=Column(String(20), nullable=True, index=True))
    comments: str | None = Field(default=None, sa_column=Column(Text, nullable=True))
    #: The PROD deployment an approval started.
    deployment_id: UUID | None = Field(default=None, sa_column=Column(
        ForeignKey("agentcore_coded_app_deployment.id", ondelete="SET NULL"), nullable=True))
    requested_at: datetime = Field(default_factory=_now, sa_column=_ts(nullable=False))
    reviewed_at: datetime | None = Field(default=None, sa_column=_ts(nullable=True))


class CodedAppAudit(SQLModel, table=True):
    """Who did what to an app, and when (plan 4.2). Kept after the app is deleted: deletion is soft."""

    __tablename__ = "agentcore_coded_app_audit"
    __table_args__ = (Index("ix_coded_app_audit_app_time", "app_id", "created_at"),)

    id: UUID = Field(default_factory=uuid4, primary_key=True)
    app_id: UUID = Field(sa_column=Column(ForeignKey("agentcore_coded_app.id", ondelete="CASCADE"), nullable=False))
    org_id: UUID = Field(foreign_key="platform_organizations.id", nullable=False, index=True)
    environment: str | None = Field(default=None, sa_column=Column(String(10), nullable=True))
    #: created, uploaded, deploy_started, deployed, deploy_failed, rollback, stopped, started, promotion_requested,
    #: promotion_approved, promotion_rejected, secret_set, secret_deleted, access_added, access_removed, moved,
    #: dev_expired, deleted
    action: str = Field(sa_column=Column(String(40), nullable=False))
    version: int | None = Field(default=None, sa_column=Column(Integer, nullable=True))
    actor_id: UUID | None = Field(default=None, foreign_key="agentcore_user.id", nullable=True)
    message: str | None = Field(default=None, sa_column=Column(Text, nullable=True))
    details: dict | None = Field(default=None, sa_column=Column(JSON, nullable=True))
    created_at: datetime = Field(default_factory=_now, sa_column=_ts(nullable=False))


class CodedAppApiKey(SQLModel, table=True):
    """The key an app calls the platform with (plan 5.1), one active per environment. Only its SHA-256 is kept;
    the value lives in Key Vault for deployed environments and is shown once for `local` (`helix dev`)."""

    __tablename__ = "agentcore_coded_app_api_key"
    __table_args__ = (Index("ix_coded_app_api_key_app_env", "app_id", "environment", "is_active"),)

    id: UUID = Field(default_factory=uuid4, primary_key=True)
    app_id: UUID = Field(sa_column=Column(ForeignKey("agentcore_coded_app.id", ondelete="CASCADE"), nullable=False))
    environment: str = Field(sa_column=Column(String(10), nullable=False))   # dev | uat | prod | local
    key_hash: str = Field(sa_column=Column(String(64), nullable=False, unique=True))
    key_prefix: str = Field(sa_column=Column(String(12), nullable=False))
    is_active: bool = Field(default=True, sa_column=Column(Boolean, nullable=False, default=True))
    created_by: UUID | None = Field(default=None, foreign_key="agentcore_user.id", nullable=True)
    created_at: datetime = Field(default_factory=_now, sa_column=_ts(nullable=False))
    last_used_at: datetime | None = Field(default=None, sa_column=_ts(nullable=True))


class CodedAppLlmUsage(SQLModel, table=True):
    """One model call an app made through the LLM gateway (plan 5.1): what the AI usage tab and cost limits count."""

    __tablename__ = "agentcore_coded_app_llm_usage"
    __table_args__ = (Index("ix_coded_app_llm_usage_app_time", "app_id", "created_at"),
                      Index("ix_coded_app_llm_usage_org_time", "org_id", "created_at"))

    id: UUID = Field(default_factory=uuid4, primary_key=True)
    app_id: UUID = Field(sa_column=Column(ForeignKey("agentcore_coded_app.id", ondelete="CASCADE"), nullable=False))
    org_id: UUID = Field(foreign_key="platform_organizations.id", nullable=False)
    dept_id: UUID | None = Field(default=None, foreign_key="platform_org_units.id", nullable=True)
    environment: str = Field(sa_column=Column(String(10), nullable=False))
    kind: str = Field(sa_column=Column(String(12), nullable=False))          # chat | embedding | guardrail
    model: str = Field(sa_column=Column(String(120), nullable=False))        # the registry model's name
    model_id: UUID | None = Field(default=None, nullable=True)               # platform_model_registry.id
    prompt_tokens: int = Field(default=0, sa_column=Column(Integer, nullable=False, default=0))
    completion_tokens: int = Field(default=0, sa_column=Column(Integer, nullable=False, default=0))
    #: From the model's price (helix_model_prices); None while no price is set.
    cost_usd: float | None = Field(default=None, sa_column=Column(Float, nullable=True))
    #: ok | error; for guardrail checks the action: passthrough | blocked | masked | rewritten
    status: str = Field(sa_column=Column(String(12), nullable=False))
    latency_ms: int | None = Field(default=None, sa_column=Column(Integer, nullable=True))
    created_at: datetime = Field(default_factory=_now, sa_column=_ts(nullable=False))


class CodedAppTraceSpan(SQLModel, table=True):
    """One span of an app's trace (plan 5.2), reported by `agenthelix.trace`: an agent step, a tool, a model call."""

    __tablename__ = "agentcore_coded_app_trace"
    __table_args__ = (Index("ix_coded_app_trace_app_time", "app_id", "started_at"),
                      Index("ix_coded_app_trace_trace", "app_id", "trace_id"))

    id: UUID = Field(default_factory=uuid4, primary_key=True)
    span_id: str = Field(sa_column=Column(String(32), nullable=False))
    trace_id: str = Field(sa_column=Column(String(32), nullable=False))
    parent_id: str | None = Field(default=None, sa_column=Column(String(32), nullable=True))
    app_id: UUID = Field(sa_column=Column(ForeignKey("agentcore_coded_app.id", ondelete="CASCADE"), nullable=False))
    org_id: UUID = Field(foreign_key="platform_organizations.id", nullable=False)
    environment: str = Field(sa_column=Column(String(10), nullable=False))
    name: str = Field(sa_column=Column(String(200), nullable=False))
    kind: str = Field(sa_column=Column(String(20), nullable=False))   # agent | chain | tool | llm | embedding | guardrail | span
    status: str = Field(sa_column=Column(String(10), nullable=False))  # ok | error
    started_at: datetime = Field(sa_column=_ts(nullable=False))
    duration_ms: int = Field(sa_column=Column(Integer, nullable=False))
    input: str | None = Field(default=None, sa_column=Column(Text, nullable=True))    # truncated
    output: str | None = Field(default=None, sa_column=Column(Text, nullable=True))   # truncated
    model: str | None = Field(default=None, sa_column=Column(String(120), nullable=True))
    prompt_tokens: int | None = Field(default=None, sa_column=Column(Integer, nullable=True))
    completion_tokens: int | None = Field(default=None, sa_column=Column(Integer, nullable=True))
    attributes: dict | None = Field(default=None, sa_column=Column(JSON, nullable=True))
    created_at: datetime = Field(default_factory=_now, sa_column=_ts(nullable=False))


class CodedAppBinding(SQLModel, table=True):
    """One platform resource an app may use in one stage (SDK plan, Phase 2): an MCP server or a Context Helix product.

    `uat` rows come from `helix bind` and serve local, DEV and UAT runs. `prod` rows are written when a PROD promotion
    is approved (or an admin promotes directly), copying the `uat` rows with versions pinned at that moment. Models and
    guardrails are never bound: an app uses any its department may see. A revoked row stays for the audit trail.
    """

    __tablename__ = "agentcore_coded_app_binding"
    __table_args__ = (Index("uq_coded_app_binding_live", "app_id", "stage", "resource_type", "resource_id", unique=True,
                            postgresql_where=text("revoked_at IS NULL")),)

    id: UUID = Field(default_factory=uuid4, primary_key=True)
    app_id: UUID = Field(sa_column=Column(ForeignKey("agentcore_coded_app.id", ondelete="CASCADE"), nullable=False,
                                          index=True))
    org_id: UUID = Field(foreign_key="platform_organizations.id", nullable=False)
    stage: str = Field(sa_column=Column(String(4), nullable=False))             # uat | prod
    resource_type: str = Field(sa_column=Column(String(24), nullable=False))    # mcp | context_product
    resource_id: str = Field(sa_column=Column(String(64), nullable=False))
    resource_name: str = Field(sa_column=Column(String(200), nullable=False))
    #: mcp: {"tools": [...]} (empty = every tool); context_product: {"scopes": [...]}.
    config: dict = Field(default_factory=dict, sa_column=Column(JSON, nullable=False))
    #: The product version a context grant reads (pinned at bind time for UAT, at promotion for PROD).
    pinned_version: str | None = Field(default=None, sa_column=Column(String(64), nullable=True))
    #: The brokered Helix credential: its client id, and the Key Vault secret holding its secret.
    client_id: str | None = Field(default=None, sa_column=Column(String(100), nullable=True))
    secret_ref: str | None = Field(default=None, sa_column=Column(String(127), nullable=True))
    bound_by: UUID | None = Field(default=None, foreign_key="agentcore_user.id", nullable=True)
    approved_by: UUID | None = Field(default=None, foreign_key="agentcore_user.id", nullable=True)
    created_at: datetime = Field(default_factory=_now, sa_column=_ts(nullable=False))
    revoked_at: datetime | None = Field(default=None, sa_column=_ts(nullable=True))
    revoked_by: UUID | None = Field(default=None, foreign_key="agentcore_user.id", nullable=True)


class CodedAppSwitchedOff(SQLModel, table=True):
    """A resource switched off for every coded app in the organisation (the kill switch for a compromised MCP server,
    connector, knowledge base, graph, canvas agent or context product). Bindings stay; their calls are refused until
    the row is removed."""

    __tablename__ = "agentcore_coded_app_switched_off"
    __table_args__ = (Index("uq_coded_app_switched_off", "org_id", "resource_type", "resource_id", unique=True),)

    id: UUID = Field(default_factory=uuid4, primary_key=True)
    org_id: UUID = Field(foreign_key="platform_organizations.id", nullable=False)
    resource_type: str = Field(sa_column=Column(String(24), nullable=False))
    resource_id: str = Field(sa_column=Column(String(64), nullable=False))
    resource_name: str = Field(sa_column=Column(String(200), nullable=False))
    #: The department that owns the resource (its admin may switch it), or None (super admins only).
    dept_id: UUID | None = Field(default=None, foreign_key="platform_org_units.id", nullable=True)
    reason: str | None = Field(default=None, sa_column=Column(Text, nullable=True))
    switched_off_by: UUID | None = Field(default=None, foreign_key="agentcore_user.id", nullable=True)
    created_at: datetime = Field(default_factory=_now, sa_column=_ts(nullable=False))
