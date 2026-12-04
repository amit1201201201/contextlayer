from datetime import datetime, timezone
from uuid import UUID, uuid4

from sqlalchemy import Column, DateTime, ForeignKeyConstraint, Index, String, UniqueConstraint
from sqlmodel import Field, SQLModel


class UserDepartmentMembership(SQLModel, table=True):  # type: ignore[call-arg]
    __tablename__ = "agentcore_user_department_membership"

    id: UUID = Field(default_factory=uuid4, primary_key=True)
    user_id: UUID = Field(foreign_key="agentcore_user.id", nullable=False)
    org_id: UUID = Field(foreign_key="platform_organizations.id", nullable=False)
    department_id: UUID = Field(foreign_key="platform_org_units.id", nullable=False)
    status: str = Field(default="active", sa_column=Column(String(50), nullable=False))
    #: THE CONTROL PLANE'S ROLE, not a local one -- agentcore_role was
    #: dropped and `Role` maps `platform_roles`. Migration
    #: ro1droprole01 rewrote every value here to the matching
    #: platform role id and repointed the constraint.
    role_id: UUID = Field(foreign_key="platform_roles.id", nullable=False)
    assigned_by: UUID | None = Field(default=None, foreign_key="agentcore_user.id", nullable=True)
    assigned_at: datetime | None = Field(default=None, sa_column=Column(DateTime(timezone=True), nullable=True))
    created_at: datetime = Field(
        default_factory=lambda: datetime.now(timezone.utc),
        sa_column=Column(DateTime(timezone=True), nullable=False),
    )
    updated_at: datetime = Field(
        default_factory=lambda: datetime.now(timezone.utc),
        sa_column=Column(DateTime(timezone=True), nullable=False),
    )

    __table_args__ = (
        UniqueConstraint("user_id", "org_id", "department_id", name="uq_udm_user_org_department"),
        ForeignKeyConstraint(
            ["org_id", "department_id"],
            ["platform_org_units.org_id", "platform_org_units.id"],
            name="fk_udm_org_department",
        ),
        Index("ix_udm_user_id", "user_id"),
        Index("ix_udm_org_id", "org_id"),
        Index("ix_udm_department_id", "department_id"),
        Index("ix_udm_role_id", "role_id"),
        Index("ix_udm_user_status", "user_id", "status"),
        Index("ix_udm_dept_status", "department_id", "status"),
    )
