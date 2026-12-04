from datetime import datetime, timezone
from typing import TYPE_CHECKING, Optional
from uuid import UUID, uuid4

from pydantic import BaseModel
from sqlalchemy import Column, DateTime, Index, Text, UniqueConstraint
from sqlmodel import Field, Relationship, SQLModel

if TYPE_CHECKING:
    from agentcore.services.database.models.agent.model import Agent
    from agentcore.services.database.models.agent_deployment_uat.model import AgentDeploymentUAT
    from agentcore.services.database.models.department.model import Department
    from agentcore.services.database.models.organization.model import Organization
    from agentcore.services.database.models.user.model import User


class ControlPanelUATBase(SQLModel):
    __mapper_args__ = {"confirm_deleted_rows": False}

    deployment_id: UUID = Field(foreign_key="agentcore_agent_deployment_uat.id", nullable=False, index=True)
    agent_id: UUID = Field(foreign_key="agentcore_agent.id", nullable=False, index=True)
    org_id: UUID = Field(foreign_key="platform_organizations.id", nullable=False, index=True)
    dept_id: UUID | None = Field(default=None, foreign_key="platform_org_units.id", nullable=True, index=True)
    status: str = Field(default="PUBLISHED", max_length=50, nullable=False, description="Control panel status")
    notes: str | None = Field(default=None, sa_column=Column(Text, nullable=True))
    created_by: UUID | None = Field(default=None, foreign_key="agentcore_user.id", nullable=True, index=True)
    created_at: datetime = Field(
        default_factory=lambda: datetime.now(timezone.utc),
        sa_column=Column(DateTime(timezone=True), nullable=False),
    )
    updated_by: UUID | None = Field(default=None, foreign_key="agentcore_user.id", nullable=True, index=True)
    updated_at: datetime = Field(
        default_factory=lambda: datetime.now(timezone.utc),
        sa_column=Column(DateTime(timezone=True), nullable=False),
    )


class ControlPanelUAT(ControlPanelUATBase, table=True):  # type: ignore[call-arg]
    __tablename__ = "agentcore_control_panel_uat"

    id: UUID = Field(default_factory=uuid4, primary_key=True)

    deployment: Optional["AgentDeploymentUAT"] = Relationship()
    agent: Optional["Agent"] = Relationship()
    organization: Optional["Organization"] = Relationship()
    # THE ROW IS THE SAME ROW, described by a different class. `dept_id` now
    # references platform_org_units (ORG-UNITS phase 6 step 16), so a
    # relationship declared against Department has no foreign key to join on
    # and SQLAlchemy refuses to configure the mapper at all -- the whole
    # service fails to start, not just this attribute.
    #
    # Repointed rather than deleted: the relationship is truthful, it is simply
    # to the scope tree now. Nothing reads it today, which is why this was the
    # only breakage from repointing 42 constraints.
    department: Optional["Department"] = Relationship()
    creator: Optional["User"] = Relationship(sa_relationship_kwargs={"foreign_keys": "[ControlPanelUAT.created_by]"})
    updater: Optional["User"] = Relationship(sa_relationship_kwargs={"foreign_keys": "[ControlPanelUAT.updated_by]"})

    __table_args__ = (
        UniqueConstraint("deployment_id", name="uq_control_panel_uat_deployment"),
        Index("ix_control_panel_uat_org_dept", "org_id", "dept_id"),
    )


class ControlPanelUATCreate(SQLModel):
    deployment_id: UUID
    agent_id: UUID
    org_id: UUID
    dept_id: UUID | None = None
    status: str = "PUBLISHED"
    notes: str | None = None
    created_by: UUID | None = None
    updated_by: UUID | None = None


class ControlPanelUATRead(BaseModel):
    id: UUID
    deployment_id: UUID
    agent_id: UUID
    org_id: UUID
    dept_id: UUID | None = None
    status: str
    notes: str | None = None
    created_by: UUID | None = None
    created_at: datetime
    updated_by: UUID | None = None
    updated_at: datetime


class ControlPanelUATUpdate(BaseModel):
    status: str | None = None
    notes: str | None = None
    updated_by: UUID | None = None
