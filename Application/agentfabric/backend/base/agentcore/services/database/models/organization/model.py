"""The organisation, as AgentCore sees it — a table the CONTROL PLANE owns.

`__tablename__` is `platform_organizations`. AgentCore no longer keeps its own
copy: `agentcore_organization` was a projection of this row, kept in step by two
mirror functions that had to agree about ids, and the two agreed only because
somebody had seeded them with the same UUID.

WHY THIS IS SAFE TO MAP FROM HERE. `ModelRegistry` already does exactly this
with `platform_model_registry`, and has since the registry moved. Reading a
control-plane table through a local SQLModel is an established pattern in this
codebase, not a new one.

WHAT THAT COSTS, AND IT IS REAL. This class must describe the platform table
EXACTLY. `initialize_database` runs `alembic check`, and any difference between
these fields and the live table reads as damage: it calls
`try_downgrade_upgrade_until_success`, which walks back to `acc5dropmr01`, whose
downgrade refuses on purpose, and AgentCore fails to start. Not a warning — a
service that will not boot. So when the control plane adds a column here, this
class has to learn about it in the same change.

THREE FOREIGN KEYS ARE DELIBERATELY ABSENT. `owner_user_id`, `created_by` and
`updated_by` pointed at `agentcore_user.id` on the old table. `platform_
organizations` has NO outgoing foreign keys — the control plane cannot
reference AgentCore's tables, which is the whole point of the namespace split —
so declaring them here would make the models disagree with the database and
stop the service. They are plain UUIDs now: still the person, no longer
enforced by the database.
"""
from datetime import datetime, timezone
from uuid import UUID, uuid4

from sqlalchemy import Column, DateTime, Index, Text, text
from sqlalchemy.dialects.postgresql import ARRAY
from sqlmodel import Field, SQLModel


class Organization(SQLModel, table=True):  # type: ignore[call-arg]
    __tablename__ = "platform_organizations"

    id: UUID = Field(default_factory=uuid4, primary_key=True)
    name: str = Field(sa_column=Column(Text, nullable=False))
    description: str | None = Field(default=None, sa_column=Column(Text, nullable=True))

    # TEXT, NOT AN ENUM. AgentCore's table used `org_tier_enum` and
    # `org_status_enum`; the control plane's uses plain text with the same
    # values (free/standard/enterprise, active/suspended/deleted). Postgres will
    # not silently treat the two as interchangeable, so the type follows the
    # table rather than the other way round.
    tier: str = Field(default="standard", sa_column=Column(Text, nullable=False))
    status: str = Field(default="active", sa_column=Column(Text, nullable=False))

    #: Which products this organisation is entitled to: {"agentcore","helix"}.
    #: AgentCore's copy never had this; the control plane has always used it to
    #: decide who may open which product.
    products: list[str] = Field(
        default_factory=lambda: ["agentcore"],
        sa_column=Column(ARRAY(Text), nullable=False,
                         server_default=text("ARRAY['agentcore'::text]")))

    # No `foreign_key=` on these three — see the module docstring.
    owner_user_id: UUID | None = Field(default=None, nullable=True)
    created_by: UUID | None = Field(default=None, nullable=True)
    updated_by: UUID | None = Field(default=None, nullable=True)

    #: The control plane's soft-delete and erasure schedule. AgentCore does not
    #: write these, but the column exists and the model must say so.
    soft_delete_at: datetime | None = Field(
        default=None, sa_column=Column(DateTime(timezone=True), nullable=True))
    erase_at: datetime | None = Field(
        default=None, sa_column=Column(DateTime(timezone=True), nullable=True))

    created_at: datetime = Field(
        default_factory=lambda: datetime.now(timezone.utc),
        sa_column=Column(DateTime(timezone=True), nullable=False),
    )
    updated_at: datetime | None = Field(
        default=None, sa_column=Column(DateTime(timezone=True), nullable=True))

    # THE ONLY NON-PRIMARY INDEX ON THIS TABLE IS A GIN ON `products`.
    # An earlier draft of this file declared a btree on `name` that does not
    # exist, and `String(255)` for a column that is TEXT, and indexes on
    # owner_user_id / created_by that the table does not carry -- each of which
    # is an `alembic check` difference, and so a service that will not boot.
    # Checked against the live DDL rather than assumed.
    __table_args__ = (
        Index("ix_platform_organizations_products", "products",
              postgresql_using="gin"),
    )
