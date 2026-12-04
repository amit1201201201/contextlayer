"""Deleting agents and their deployed versions (docs/agent-product-deletion-plan.md, phase D1).

AgentAuditLog: one row per removal, request and decision. It has no foreign keys, so the record outlives the agent,
the people involved and their departments.
AgentDeletionRequest: an owner's request to remove PROD versions (and, with delete_agent, the whole agent), waiting
for the agent's department admin, else its organisation's super admin, in Review & Approval.
ProjectDeletionRequest: an owner's request to delete a project whose agents have PROD versions (phase D3). Nothing is
deleted until it is approved; then the project goes with every agent and version in it. The link to the project is
cleared (not cascaded) when the project goes, so the decided request stays readable.
"""
from datetime import datetime, timezone
from uuid import UUID, uuid4

from sqlalchemy import JSON, Boolean, Column, DateTime, ForeignKey, Index, Integer, String, Text, Uuid
from sqlmodel import Field, SQLModel

PENDING, APPROVED, REJECTED, CANCELLED = "pending", "approved", "rejected", "cancelled"


def _now() -> datetime:
    return datetime.now(timezone.utc)


class AgentAuditLog(SQLModel, table=True):  # type: ignore[call-arg]
    __tablename__ = "agentcore_agent_audit_log"

    id: UUID = Field(default_factory=uuid4, primary_key=True)
    agent_id: UUID | None = Field(default=None, sa_column=Column(Uuid, nullable=True))
    agent_name: str | None = Field(default=None, sa_column=Column(String(255), nullable=True))
    #: version_removed | agent_deleted | deletion_requested | deletion_approved | deletion_rejected | deletion_cancelled
    action: str = Field(sa_column=Column(String(40), nullable=False))
    actor_id: UUID | None = Field(default=None, sa_column=Column(Uuid, nullable=True))
    org_id: UUID | None = Field(default=None, sa_column=Column(Uuid, nullable=True))
    dept_id: UUID | None = Field(default=None, sa_column=Column(Uuid, nullable=True))
    environment: str | None = Field(default=None, sa_column=Column(String(10), nullable=True))
    version: int | None = Field(default=None, sa_column=Column(Integer, nullable=True))
    details: dict | None = Field(default=None, sa_column=Column(JSON, nullable=True))
    created_at: datetime = Field(default_factory=_now, sa_column=Column(DateTime(timezone=True), nullable=False))

    __table_args__ = (
        Index("ix_agent_audit_agent_time", "agent_id", "created_at"),
        Index("ix_agent_audit_org_time", "org_id", "created_at"),
    )


class AgentDeletionRequest(SQLModel, table=True):  # type: ignore[call-arg]
    __tablename__ = "agentcore_agent_deletion_request"

    id: UUID = Field(default_factory=uuid4, primary_key=True)
    agent_id: UUID = Field(sa_column=Column(ForeignKey("agentcore_agent.id", ondelete="CASCADE"), nullable=False))
    agent_name: str = Field(sa_column=Column(String(255), nullable=False))
    org_id: UUID | None = Field(default=None, sa_column=Column(Uuid, nullable=True))
    dept_id: UUID | None = Field(default=None, sa_column=Column(Uuid, nullable=True))
    requested_by: UUID = Field(sa_column=Column(Uuid, nullable=False))
    request_to: UUID | None = Field(default=None, sa_column=Column(Uuid, nullable=True))
    #: the PROD versions to remove: [{"deployment_id": str, "version": int}]
    versions: list = Field(default_factory=list, sa_column=Column(JSON, nullable=False))
    #: also delete the agent itself once those versions are gone
    delete_agent: bool = Field(default=False, sa_column=Column(Boolean, nullable=False))
    reason: str | None = Field(default=None, sa_column=Column(Text, nullable=True))
    status: str = Field(default=PENDING, sa_column=Column(String(12), nullable=False))
    decided_by: UUID | None = Field(default=None, sa_column=Column(Uuid, nullable=True))
    decided_at: datetime | None = Field(default=None, sa_column=Column(DateTime(timezone=True), nullable=True))
    decision_comment: str | None = Field(default=None, sa_column=Column(Text, nullable=True))
    created_at: datetime = Field(default_factory=_now, sa_column=Column(DateTime(timezone=True), nullable=False))

    __table_args__ = (
        Index("ix_agent_deletion_request_agent", "agent_id"),
        Index("ix_agent_deletion_request_inbox", "status", "request_to"),
    )


class ProjectDeletionRequest(SQLModel, table=True):  # type: ignore[call-arg]
    __tablename__ = "agentcore_project_deletion_request"

    id: UUID = Field(default_factory=uuid4, primary_key=True)
    project_id: UUID | None = Field(
        default=None, sa_column=Column(ForeignKey("agentcore_project.id", ondelete="SET NULL"), nullable=True))
    project_name: str = Field(sa_column=Column(String(255), nullable=False))
    org_id: UUID | None = Field(default=None, sa_column=Column(Uuid, nullable=True))
    dept_id: UUID | None = Field(default=None, sa_column=Column(Uuid, nullable=True))
    requested_by: UUID = Field(sa_column=Column(Uuid, nullable=False))
    request_to: UUID | None = Field(default=None, sa_column=Column(Uuid, nullable=True))
    #: every agent in the project when it was asked: [{"id": str, "name": str}]
    agents: list = Field(default_factory=list, sa_column=Column(JSON, nullable=False))
    #: the agents with PROD versions: [{"id", "name", "versions": [{"deployment_id", "version"}]}]
    prod: list = Field(default_factory=list, sa_column=Column(JSON, nullable=False))
    reason: str | None = Field(default=None, sa_column=Column(Text, nullable=True))
    status: str = Field(default=PENDING, sa_column=Column(String(12), nullable=False))
    decided_by: UUID | None = Field(default=None, sa_column=Column(Uuid, nullable=True))
    decided_at: datetime | None = Field(default=None, sa_column=Column(DateTime(timezone=True), nullable=True))
    decision_comment: str | None = Field(default=None, sa_column=Column(Text, nullable=True))
    created_at: datetime = Field(default_factory=_now, sa_column=Column(DateTime(timezone=True), nullable=False))

    __table_args__ = (
        Index("ix_project_deletion_request_project", "project_id"),
        Index("ix_project_deletion_request_inbox", "status", "request_to"),
    )


class OrgSuspension(SQLModel, table=True):  # type: ignore[call-arg]
    """What was running when root deleted an organisation (deletion plan U3): one row per UAT/PROD deployment or
    trigger the sweep stopped, so restoring the organisation restarts exactly those -- and nothing that was already
    stopped. The rows go when it is restored."""

    __tablename__ = "agentcore_org_suspension"

    id: UUID = Field(default_factory=uuid4, primary_key=True)
    org_id: UUID = Field(sa_column=Column(Uuid, nullable=False))
    kind: str = Field(sa_column=Column(String(12), nullable=False))       # uat | prod | trigger
    item_id: UUID = Field(sa_column=Column(Uuid, nullable=False))
    created_at: datetime = Field(default_factory=_now, sa_column=Column(DateTime(timezone=True), nullable=False))

    __table_args__ = (Index("ix_org_suspension_org", "org_id"),)
