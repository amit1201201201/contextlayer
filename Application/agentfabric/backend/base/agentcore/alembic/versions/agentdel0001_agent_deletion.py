"""Agent deletion (docs/agent-product-deletion-plan.md, phase D1): audit log and PROD deletion requests.

`agentcore_agent_audit_log` records every version removal, agent deletion and deletion request/decision. It has no
foreign keys, so the record outlives what it describes. `agentcore_agent_deletion_request` holds an owner's request
to remove PROD versions, decided in Review & Approval; it goes with its agent.

**Additive only.** Downgrade drops these two tables.

Revision ID: agentdel0001
Revises: mcpprod0002
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "agentdel0001"
down_revision = "mcpprod0002"
branch_labels = None
depends_on = None

AUDIT = "agentcore_agent_audit_log"
REQUEST = "agentcore_agent_deletion_request"


def upgrade() -> None:
    tables = set(sa.inspect(op.get_bind()).get_table_names())
    if AUDIT not in tables:
        op.create_table(
            AUDIT,
            sa.Column("id", sa.Uuid(), primary_key=True),
            sa.Column("agent_id", sa.Uuid(), nullable=True),
            sa.Column("agent_name", sa.String(255), nullable=True),
            sa.Column("action", sa.String(40), nullable=False),
            sa.Column("actor_id", sa.Uuid(), nullable=True),
            sa.Column("org_id", sa.Uuid(), nullable=True),
            sa.Column("dept_id", sa.Uuid(), nullable=True),
            sa.Column("environment", sa.String(10), nullable=True),
            sa.Column("version", sa.Integer(), nullable=True),
            sa.Column("details", sa.JSON(), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        )
        op.create_index("ix_agent_audit_agent_time", AUDIT, ["agent_id", "created_at"])
        op.create_index("ix_agent_audit_org_time", AUDIT, ["org_id", "created_at"])
    if REQUEST not in tables:
        op.create_table(
            REQUEST,
            sa.Column("id", sa.Uuid(), primary_key=True),
            sa.Column("agent_id", sa.Uuid(), sa.ForeignKey("agentcore_agent.id", ondelete="CASCADE"), nullable=False),
            sa.Column("agent_name", sa.String(255), nullable=False),
            sa.Column("org_id", sa.Uuid(), nullable=True),
            sa.Column("dept_id", sa.Uuid(), nullable=True),
            sa.Column("requested_by", sa.Uuid(), nullable=False),
            sa.Column("request_to", sa.Uuid(), nullable=True),
            sa.Column("versions", sa.JSON(), nullable=False),
            sa.Column("delete_agent", sa.Boolean(), nullable=False),
            sa.Column("reason", sa.Text(), nullable=True),
            sa.Column("status", sa.String(12), nullable=False),
            sa.Column("decided_by", sa.Uuid(), nullable=True),
            sa.Column("decided_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("decision_comment", sa.Text(), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        )
        op.create_index("ix_agent_deletion_request_agent", REQUEST, ["agent_id"])
        op.create_index("ix_agent_deletion_request_inbox", REQUEST, ["status", "request_to"])


def downgrade() -> None:
    tables = set(sa.inspect(op.get_bind()).get_table_names())
    for table in (REQUEST, AUDIT):
        if table in tables:
            op.drop_table(table)
