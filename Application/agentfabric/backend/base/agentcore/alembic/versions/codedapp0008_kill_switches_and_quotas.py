"""Coded apps: kill switches and daily quotas (SDK plan, step 3), nothing existing touched.

- `agentcore_coded_app.daily_quota`: the most gateway calls a day an app may make (NULL: no cap). Suspending an app
  needs no column: `status = 'suspended'`.
- `agentcore_coded_app_switched_off`: resources switched off for every app in an organisation.

**Additive only.** Downgrade drops the column and the table.

Revision ID: codedapp0008
Revises: codedapp0007
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "codedapp0008"
down_revision = "codedapp0007"
branch_labels = None
depends_on = None

TABLE = "agentcore_coded_app_switched_off"


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    if "daily_quota" not in {c["name"] for c in inspector.get_columns("agentcore_coded_app")}:
        op.add_column("agentcore_coded_app", sa.Column("daily_quota", sa.Integer(), nullable=True))
    if TABLE in inspector.get_table_names():
        return
    op.create_table(
        TABLE,
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("org_id", sa.Uuid(), sa.ForeignKey("platform_organizations.id"), nullable=False),
        sa.Column("resource_type", sa.String(24), nullable=False),
        sa.Column("resource_id", sa.String(64), nullable=False),
        sa.Column("resource_name", sa.String(200), nullable=False),
        sa.Column("dept_id", sa.Uuid(), sa.ForeignKey("platform_org_units.id"), nullable=True),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.Column("switched_off_by", sa.Uuid(), sa.ForeignKey("agentcore_user.id"), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("uq_coded_app_switched_off", TABLE, ["org_id", "resource_type", "resource_id"], unique=True)


def downgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    if TABLE in inspector.get_table_names():
        op.drop_table(TABLE)
    if "daily_quota" in {c["name"] for c in inspector.get_columns("agentcore_coded_app")}:
        op.drop_column("agentcore_coded_app", "daily_quota")
