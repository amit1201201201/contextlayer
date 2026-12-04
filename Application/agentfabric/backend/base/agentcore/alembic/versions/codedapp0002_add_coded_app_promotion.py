"""Coded apps: PROD promotion requests (plan 4.1), nothing existing touched.

A promotion asks to run one version in PROD. It records the image digests UAT ran
and who may open the app in PROD; the approvers of agent promotion decide it in
Review & Approval, and an approval deploys exactly those digests.

**Additive only (decision D7).** Downgrade drops this one table.

Revision ID: codedapp0002
Revises: codedapp0001
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "codedapp0002"
down_revision = "codedapp0001"
branch_labels = None
depends_on = None

TABLE = "agentcore_coded_app_promotion"


def _user(name: str, index: bool = True) -> sa.Column:
    return sa.Column(name, sa.Uuid(), sa.ForeignKey("agentcore_user.id"), nullable=True, index=index)


def upgrade() -> None:
    if TABLE in sa.inspect(op.get_bind()).get_table_names():
        return  # already applied (e.g. created from metadata on a fresh database)
    op.create_table(
        TABLE,
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("app_id", sa.Uuid(), sa.ForeignKey("agentcore_coded_app.id", ondelete="CASCADE"),
                  nullable=False, index=True),
        sa.Column("version_id", sa.Uuid(), sa.ForeignKey("agentcore_coded_app_version.id", ondelete="CASCADE"),
                  nullable=False),
        sa.Column("org_id", sa.Uuid(), sa.ForeignKey("platform_organizations.id"), nullable=False, index=True),
        sa.Column("dept_id", sa.Uuid(), sa.ForeignKey("platform_org_units.id"), nullable=True),
        sa.Column("digests", sa.JSON(), nullable=False),
        sa.Column("access", sa.JSON(), nullable=False),
        sa.Column("justification", sa.Text(), nullable=True),
        _user("requested_by"),
        _user("request_to"),
        _user("reviewed_by", index=False),
        sa.Column("decision", sa.String(20), nullable=True, index=True),
        sa.Column("comments", sa.Text(), nullable=True),
        sa.Column("deployment_id", sa.Uuid(),
                  sa.ForeignKey("agentcore_coded_app_deployment.id", ondelete="SET NULL"), nullable=True),
        sa.Column("requested_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("reviewed_at", sa.DateTime(timezone=True), nullable=True),
    )


def downgrade() -> None:
    if TABLE in sa.inspect(op.get_bind()).get_table_names():
        op.drop_table(TABLE)
