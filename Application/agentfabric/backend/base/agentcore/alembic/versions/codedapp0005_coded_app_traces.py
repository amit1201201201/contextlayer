"""Coded apps: traces (plan 5.2), nothing existing touched.

`agentcore_coded_app_trace` holds the spans an app's code reports through `agenthelix.trace` (agent steps, tools,
model calls, guardrail checks), so each app's traces show on its page in Agent Fabric.

**Additive only (decision D7).** Downgrade drops this one table.

Revision ID: codedapp0005
Revises: codedapp0004
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "codedapp0005"
down_revision = "codedapp0004"
branch_labels = None
depends_on = None

TABLE = "agentcore_coded_app_trace"


def upgrade() -> None:
    if TABLE in sa.inspect(op.get_bind()).get_table_names():
        return
    op.create_table(
        TABLE,
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("span_id", sa.String(32), nullable=False),
        sa.Column("trace_id", sa.String(32), nullable=False),
        sa.Column("parent_id", sa.String(32), nullable=True),
        sa.Column("app_id", sa.Uuid(), sa.ForeignKey("agentcore_coded_app.id", ondelete="CASCADE"), nullable=False),
        sa.Column("org_id", sa.Uuid(), sa.ForeignKey("platform_organizations.id"), nullable=False),
        sa.Column("environment", sa.String(10), nullable=False),
        sa.Column("name", sa.String(200), nullable=False),
        sa.Column("kind", sa.String(20), nullable=False),
        sa.Column("status", sa.String(10), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("duration_ms", sa.Integer(), nullable=False),
        sa.Column("input", sa.Text(), nullable=True),
        sa.Column("output", sa.Text(), nullable=True),
        sa.Column("model", sa.String(120), nullable=True),
        sa.Column("prompt_tokens", sa.Integer(), nullable=True),
        sa.Column("completion_tokens", sa.Integer(), nullable=True),
        sa.Column("attributes", sa.JSON(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_coded_app_trace_app_time", TABLE, ["app_id", "started_at"])
    op.create_index("ix_coded_app_trace_trace", TABLE, ["app_id", "trace_id"])


def downgrade() -> None:
    if TABLE in sa.inspect(op.get_bind()).get_table_names():
        op.drop_table(TABLE)
