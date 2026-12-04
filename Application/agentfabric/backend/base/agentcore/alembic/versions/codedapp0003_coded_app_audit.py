"""Coded apps: the audit trail (plan 4.2), and app names freed by deletion.

- `agentcore_coded_app_audit`: who did what to an app and when (deploys, promotions, stop/start,
  rollback, secrets, access, deletion). Deleting an app is soft, so its trail survives.
- App names were unique per organisation forever; now only among apps that are not deleted
  (a partial unique index replaces `uq_coded_app_org_name`), so a deleted app's name can be reused.

**Coded-app tables only (decision D7).** Downgrade restores the constraint and drops the table.

Revision ID: codedapp0003
Revises: codedapp0002
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "codedapp0003"
down_revision = "codedapp0002"
branch_labels = None
depends_on = None

TABLE = "agentcore_coded_app_audit"


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    if TABLE not in inspector.get_table_names():
        op.create_table(
            TABLE,
            sa.Column("id", sa.Uuid(), primary_key=True),
            sa.Column("app_id", sa.Uuid(), sa.ForeignKey("agentcore_coded_app.id", ondelete="CASCADE"), nullable=False),
            sa.Column("org_id", sa.Uuid(), sa.ForeignKey("platform_organizations.id"), nullable=False, index=True),
            sa.Column("environment", sa.String(10), nullable=True),
            sa.Column("action", sa.String(40), nullable=False),
            sa.Column("version", sa.Integer(), nullable=True),
            sa.Column("actor_id", sa.Uuid(), sa.ForeignKey("agentcore_user.id"), nullable=True),
            sa.Column("message", sa.Text(), nullable=True),
            sa.Column("details", sa.JSON(), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        )
        op.create_index("ix_coded_app_audit_app_time", TABLE, ["app_id", "created_at"])
    names = {c["name"] for c in inspector.get_unique_constraints("agentcore_coded_app")}
    if "uq_coded_app_org_name" in names:
        op.drop_constraint("uq_coded_app_org_name", "agentcore_coded_app", type_="unique")
    if "uq_coded_app_org_name_live" not in {i["name"] for i in inspector.get_indexes("agentcore_coded_app")}:
        op.create_index("uq_coded_app_org_name_live", "agentcore_coded_app", ["org_id", "name"], unique=True,
                        postgresql_where=sa.text("status <> 'deleted'"))


def downgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    if "uq_coded_app_org_name_live" in {i["name"] for i in inspector.get_indexes("agentcore_coded_app")}:
        op.drop_index("uq_coded_app_org_name_live", table_name="agentcore_coded_app")
    if "uq_coded_app_org_name" not in {c["name"] for c in inspector.get_unique_constraints("agentcore_coded_app")}:
        # Fails if a deleted app's name was reused: rename one of the two apps first.
        op.create_unique_constraint("uq_coded_app_org_name", "agentcore_coded_app", ["org_id", "name"])
    if TABLE in inspector.get_table_names():
        op.drop_table(TABLE)
