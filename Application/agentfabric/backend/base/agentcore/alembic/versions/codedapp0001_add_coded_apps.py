"""Coded agents and apps: six new tables, nothing existing touched.

Developers bring their own code (any framework, a UI, several services) and
AgentHelix deploys it to Azure Container Apps. These tables record the app, each
deployed version and its source, the image built for each part, which version
runs in which environment, which Key Vault secret backs each `${secret:}`, and
who may sign in to the app in each environment.

**Additive only (decision D7).** No existing table, column or row is changed, so
the canvas flow (publish -> agents.yaml -> Argo -> AKS) cannot be affected.
Downgrade drops exactly these six tables and nothing else.

Permissions for these screens live in the control plane (platform migration
0038_coded_apps), not here: AgentCore's own permission tables were retired.

Revision ID: codedapp0001
Revises: mcpprod0002
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "codedapp0001"
down_revision = "mcpprod0002"
branch_labels = None
depends_on = None

#: Creation order; downgrade drops in reverse so foreign keys never dangle.
TABLES = [
    "agentcore_coded_app",
    "agentcore_coded_app_version",
    "agentcore_coded_app_service",
    "agentcore_coded_app_deployment",
    "agentcore_coded_app_secret_ref",
    "agentcore_coded_app_access",
]


def _ts(name: str, nullable: bool = False) -> sa.Column:
    return sa.Column(name, sa.DateTime(timezone=True), nullable=nullable)


def _user(name: str) -> sa.Column:
    return sa.Column(name, sa.Uuid(), sa.ForeignKey("agentcore_user.id"), nullable=True, index=True)


def upgrade() -> None:
    existing = set(sa.inspect(op.get_bind()).get_table_names())
    if set(TABLES) <= existing:
        return  # already applied (e.g. created from metadata on a fresh database)

    op.create_table(
        "agentcore_coded_app",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("name", sa.String(24), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("source", sa.String(10), nullable=False, server_default="cli"),
        sa.Column("status", sa.String(20), nullable=False, server_default="active", index=True),
        sa.Column("org_id", sa.Uuid(), sa.ForeignKey("platform_organizations.id"), nullable=False, index=True),
        sa.Column("dept_id", sa.Uuid(), sa.ForeignKey("platform_org_units.id"), nullable=True, index=True),
        sa.Column("project_id", sa.Uuid(), sa.ForeignKey("agentcore_project.id"), nullable=True, index=True),
        _user("created_by"),
        _ts("created_at"),
        _ts("updated_at"),
        sa.UniqueConstraint("org_id", "name", name="uq_coded_app_org_name"),
    )
    op.create_table(
        "agentcore_coded_app_version",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("app_id", sa.Uuid(), sa.ForeignKey("agentcore_coded_app.id", ondelete="CASCADE"),
                  nullable=False, index=True),
        sa.Column("number", sa.Integer(), nullable=False),
        sa.Column("manifest", sa.JSON(), nullable=False),
        sa.Column("source_ref", sa.Text(), nullable=True),
        sa.Column("source_sha256", sa.String(64), nullable=True),
        sa.Column("source_bytes", sa.BigInteger(), nullable=True),
        sa.Column("status", sa.String(20), nullable=False, server_default="uploaded", index=True),
        _user("created_by"),
        _ts("created_at"),
        sa.UniqueConstraint("app_id", "number", name="uq_coded_app_version_number"),
    )
    op.create_table(
        "agentcore_coded_app_service",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("version_id", sa.Uuid(), sa.ForeignKey("agentcore_coded_app_version.id", ondelete="CASCADE"),
                  nullable=False, index=True),
        sa.Column("kind", sa.String(10), nullable=False),
        sa.Column("name", sa.String(24), nullable=False),
        sa.Column("image", sa.Text(), nullable=True),
        sa.Column("image_digest", sa.String(80), nullable=True),
        sa.Column("build_run_id", sa.String(40), nullable=True),
        sa.Column("status", sa.String(20), nullable=False, server_default="pending"),
        _ts("created_at"),
        sa.UniqueConstraint("version_id", "kind", "name", name="uq_coded_app_service_part"),
    )
    op.create_table(
        "agentcore_coded_app_deployment",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("app_id", sa.Uuid(), sa.ForeignKey("agentcore_coded_app.id", ondelete="CASCADE"),
                  nullable=False, index=True),
        sa.Column("version_id", sa.Uuid(), sa.ForeignKey("agentcore_coded_app_version.id", ondelete="CASCADE"),
                  nullable=False, index=True),
        sa.Column("environment", sa.String(10), nullable=False),
        sa.Column("status", sa.String(20), nullable=False, server_default="deploying"),
        sa.Column("url", sa.Text(), nullable=True),
        sa.Column("detail", sa.Text(), nullable=True),
        _user("deployed_by"),
        _ts("created_at"),
        _ts("finished_at", nullable=True),
    )
    op.create_index("ix_coded_app_deployment_current", "agentcore_coded_app_deployment",
                    ["app_id", "environment", "created_at"])
    op.create_table(
        "agentcore_coded_app_secret_ref",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("app_id", sa.Uuid(), sa.ForeignKey("agentcore_coded_app.id", ondelete="CASCADE"),
                  nullable=False, index=True),
        sa.Column("environment", sa.String(10), nullable=False),
        sa.Column("name", sa.String(63), nullable=False),
        sa.Column("key_vault_secret_name", sa.String(127), nullable=False),
        sa.Column("updated_by", sa.Uuid(), sa.ForeignKey("agentcore_user.id"), nullable=True),
        _ts("updated_at"),
        sa.UniqueConstraint("app_id", "environment", "name", name="uq_coded_app_secret"),
    )
    op.create_table(
        "agentcore_coded_app_access",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("app_id", sa.Uuid(), sa.ForeignKey("agentcore_coded_app.id", ondelete="CASCADE"),
                  nullable=False, index=True),
        sa.Column("environment", sa.String(10), nullable=False),
        sa.Column("email", sa.String(254), nullable=False),
        sa.Column("object_id", sa.String(36), nullable=False),
        sa.Column("added_by", sa.Uuid(), sa.ForeignKey("agentcore_user.id"), nullable=True),
        _ts("added_at"),
        sa.UniqueConstraint("app_id", "environment", "email", name="uq_coded_app_access"),
    )


def downgrade() -> None:
    existing = set(sa.inspect(op.get_bind()).get_table_names())
    for table in reversed(TABLES):
        if table in existing:
            op.drop_table(table)
