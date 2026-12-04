"""Project deletion (docs/agent-product-deletion-plan.md, phase D3): an owner's request to delete a project.

`agentcore_project_deletion_request` holds a request to delete a project whose agents have PROD versions, decided in
Review & Approval. Its link to the project is SET NULL when the project goes, so the decision stays readable; the
audit trail itself is `agentcore_agent_audit_log` (D1).

**Additive only.** Downgrade drops this one table.

Revision ID: agentdel0002
Revises: agentdel0001
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "agentdel0002"
down_revision = "agentdel0001"
branch_labels = None
depends_on = None

REQUEST = "agentcore_project_deletion_request"


def upgrade() -> None:
    if REQUEST in set(sa.inspect(op.get_bind()).get_table_names()):
        return
    op.create_table(
        REQUEST,
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("project_id", sa.Uuid(), sa.ForeignKey("agentcore_project.id", ondelete="SET NULL"), nullable=True),
        sa.Column("project_name", sa.String(255), nullable=False),
        sa.Column("org_id", sa.Uuid(), nullable=True),
        sa.Column("dept_id", sa.Uuid(), nullable=True),
        sa.Column("requested_by", sa.Uuid(), nullable=False),
        sa.Column("request_to", sa.Uuid(), nullable=True),
        sa.Column("agents", sa.JSON(), nullable=False),
        sa.Column("prod", sa.JSON(), nullable=False),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.Column("status", sa.String(12), nullable=False),
        sa.Column("decided_by", sa.Uuid(), nullable=True),
        sa.Column("decided_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("decision_comment", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_project_deletion_request_project", REQUEST, ["project_id"])
    op.create_index("ix_project_deletion_request_inbox", REQUEST, ["status", "request_to"])


def downgrade() -> None:
    if REQUEST in set(sa.inspect(op.get_bind()).get_table_names()):
        op.drop_table(REQUEST)
