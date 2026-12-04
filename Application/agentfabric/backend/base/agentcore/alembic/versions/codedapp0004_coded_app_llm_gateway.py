"""Coded apps: app keys and LLM usage (plan 5.1), nothing existing touched.

- `agentcore_coded_app_api_key`: the key an app calls the platform with, one active per environment, hash only.
- `agentcore_coded_app_llm_usage`: every model call an app made through the LLM gateway (tokens, cost, latency),
  which the AI usage tab and the organisation's cost limits count.

**Additive only (decision D7).** Downgrade drops these two tables.

Revision ID: codedapp0004
Revises: codedapp0003
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "codedapp0004"
down_revision = "codedapp0003"
branch_labels = None
depends_on = None

KEYS, USAGE = "agentcore_coded_app_api_key", "agentcore_coded_app_llm_usage"


def _ts(name: str, nullable: bool = False) -> sa.Column:
    return sa.Column(name, sa.DateTime(timezone=True), nullable=nullable)


def _app() -> sa.Column:
    return sa.Column("app_id", sa.Uuid(), sa.ForeignKey("agentcore_coded_app.id", ondelete="CASCADE"), nullable=False)


def upgrade() -> None:
    existing = set(sa.inspect(op.get_bind()).get_table_names())
    if KEYS not in existing:
        op.create_table(
            KEYS,
            sa.Column("id", sa.Uuid(), primary_key=True),
            _app(),
            sa.Column("environment", sa.String(10), nullable=False),
            sa.Column("key_hash", sa.String(64), nullable=False, unique=True),
            sa.Column("key_prefix", sa.String(12), nullable=False),
            sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
            sa.Column("created_by", sa.Uuid(), sa.ForeignKey("agentcore_user.id"), nullable=True),
            _ts("created_at"),
            _ts("last_used_at", nullable=True),
        )
        op.create_index("ix_coded_app_api_key_app_env", KEYS, ["app_id", "environment", "is_active"])
    if USAGE not in existing:
        op.create_table(
            USAGE,
            sa.Column("id", sa.Uuid(), primary_key=True),
            _app(),
            sa.Column("org_id", sa.Uuid(), sa.ForeignKey("platform_organizations.id"), nullable=False),
            sa.Column("dept_id", sa.Uuid(), sa.ForeignKey("platform_org_units.id"), nullable=True),
            sa.Column("environment", sa.String(10), nullable=False),
            sa.Column("kind", sa.String(12), nullable=False),
            sa.Column("model", sa.String(120), nullable=False),
            sa.Column("model_id", sa.Uuid(), nullable=True),
            sa.Column("prompt_tokens", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("completion_tokens", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("cost_usd", sa.Float(), nullable=True),
            sa.Column("status", sa.String(12), nullable=False),
            sa.Column("latency_ms", sa.Integer(), nullable=True),
            _ts("created_at"),
        )
        op.create_index("ix_coded_app_llm_usage_app_time", USAGE, ["app_id", "created_at"])
        op.create_index("ix_coded_app_llm_usage_org_time", USAGE, ["org_id", "created_at"])


def downgrade() -> None:
    existing = set(sa.inspect(op.get_bind()).get_table_names())
    for table in (USAGE, KEYS):
        if table in existing:
            op.drop_table(table)
