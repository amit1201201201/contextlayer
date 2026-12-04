"""Coded apps: bindings (SDK plan, Phase 2), nothing existing touched.

`agentcore_coded_app_binding` records which MCP servers and Context Helix products an app may use in each stage.
`helix bind` writes the `uat` rows; an approved PROD promotion copies them to `prod`, pinning versions. The gateway
refuses an MCP or context call that has no live binding.

**Additive only (decision D7).** Downgrade drops this one table.

Revision ID: codedapp0007
Revises: joincd01
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "codedapp0007"
down_revision = "joincd01"
branch_labels = None
depends_on = None

TABLE = "agentcore_coded_app_binding"


def upgrade() -> None:
    if TABLE in sa.inspect(op.get_bind()).get_table_names():
        return
    op.create_table(
        TABLE,
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("app_id", sa.Uuid(), sa.ForeignKey("agentcore_coded_app.id", ondelete="CASCADE"), nullable=False),
        sa.Column("org_id", sa.Uuid(), sa.ForeignKey("platform_organizations.id"), nullable=False),
        sa.Column("stage", sa.String(4), nullable=False),
        sa.Column("resource_type", sa.String(24), nullable=False),
        sa.Column("resource_id", sa.String(64), nullable=False),
        sa.Column("resource_name", sa.String(200), nullable=False),
        sa.Column("config", sa.JSON(), nullable=False),
        sa.Column("pinned_version", sa.String(64), nullable=True),
        sa.Column("client_id", sa.String(100), nullable=True),
        sa.Column("secret_ref", sa.String(127), nullable=True),
        sa.Column("bound_by", sa.Uuid(), sa.ForeignKey("agentcore_user.id"), nullable=True),
        sa.Column("approved_by", sa.Uuid(), sa.ForeignKey("agentcore_user.id"), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("revoked_by", sa.Uuid(), sa.ForeignKey("agentcore_user.id"), nullable=True),
    )
    op.create_index("ix_agentcore_coded_app_binding_app_id", TABLE, ["app_id"])
    op.create_index("uq_coded_app_binding_live", TABLE, ["app_id", "stage", "resource_type", "resource_id"],
                    unique=True, postgresql_where=sa.text("revoked_at IS NULL"))


def downgrade() -> None:
    if TABLE in sa.inspect(op.get_bind()).get_table_names():
        op.drop_table(TABLE)
