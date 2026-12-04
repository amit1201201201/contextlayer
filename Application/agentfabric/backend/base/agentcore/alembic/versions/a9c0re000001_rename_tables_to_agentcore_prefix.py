"""rename all AgentCore tables to agentcore_*

Revision ID: a9c0re000001
Revises: 20260511_guardrail_versioning
Create Date: 2026-07-31

Phase 6 of the Sprint 0 foundation. Puts every AgentCore table into the
`agentcore_` namespace so that AgentCore, the Platform Control Plane and
Context Helix can share one database with no name collisions and a
CI-enforceable boundary.

WHY EVERY STATEMENT HERE IS GUARDED
-----------------------------------
`create_db_and_tables` runs BEFORE migrations and builds tables from
SQLModel.metadata. Mid-upgrade the metadata says `agentcore_user` while the
database still says `user`, so without the guard added to
services/database/service.py it would create 67 empty prefixed tables and this
migration would then fail on `ALTER TABLE user RENAME TO agentcore_user`,
leaving 134 tables and a dead boot.

The guard is in place, and these renames are ALSO idempotent, so the migration
is safe from either direction and safe to re-run.

THE SIX COMPATIBILITY VIEWS
---------------------------
The monolith ships its code and this migration together, so it never sees an
old name. The five microservices declare their own tables and DO NOT run
migrations - they only learn the new names when redeployed. Six auto-updatable
views let this migration land first and the services follow one at a time, in
any order, instead of every one of them breaking at the same instant.

Verified before relying on them: a grep for ON CONFLICT across the backend and
all six services returns exactly one hit, inside an already-applied migration.
Zero runtime upserts - which matters because ON CONFLICT does not work through
a view.

Drop the views once every service is redeployed.
"""

from alembic import op
import sqlalchemy as sa

revision = "a9c0re000001"
down_revision = "20260511_guardrail_versioning"
branch_labels = None
depends_on = None

PREFIX = "agentcore_"

TABLES = [
    "agent",
    "agent_api_key",
    "agent_bundle",
    "agent_deployment_prod",
    "agent_deployment_uat",
    "agent_edit_lock",
    "agent_publish_recipient",
    "agent_registry",
    "agent_registry_rating",
    "agent_tag",
    "approval_notification",
    "approval_request",
    "connector_catalogue",
    "conversation",
    "conversation_prod",
    "conversation_uat",
    "cost_limit",
    "cost_limit_notification",
    "dataset",
    "dataset_item",
    "dataset_run",
    "dataset_run_item",
    "department",
    "evaluator",
    "file",
    "guardrail_catalogue",
    "guardrail_execution_log",
    "guardrail_version",
    "help_support_question",
    "hitl_request",
    "knowledge_base",
    "langfuse_binding",
    "mcp_approval_request",
    "mcp_audit_log",
    "mcp_registry",
    "model_approval_request",
    "model_audit_log",
    "model_registry",
    "observability_provision_job",
    "observability_schema_lock",
    "orch_conversation",
    "orch_transaction",
    "organization",
    "package",
    "package_request",
    "password_reset_token",
    "permission",
    "product_release",
    "project",
    "project_tag",
    "release_detail",
    "release_package_snapshot",
    "role",
    "role_permission",
    "tag",
    "teams_app",
    "timeout_settings",
    "transaction",
    "transaction_prod",
    "transaction_uat",
    "trigger_config",
    "trigger_execution_log",
    "user",
    "user_department_membership",
    "user_organization_membership",
    "vector_db_catalogue",
    "vertex_build",
]

# Only these six are declared by a microservice as well as by the monolith.
COMPAT_VIEWS = [
    "model_registry",
    "mcp_registry",
    "guardrail_catalogue",
    "guardrail_version",
    "package",
    "product_release",
]


def _exists(conn, name: str) -> bool:
    return conn.execute(
        sa.text("SELECT to_regclass(:n)"), {"n": f"public.{name}"}
    ).scalar() is not None


def upgrade() -> None:
    conn = op.get_bind()

    renamed = skipped = 0
    for old in TABLES:
        new = PREFIX + old
        has_old, has_new = _exists(conn, old), _exists(conn, new)
        if has_old and not has_new:
            op.rename_table(old, new)
            renamed += 1
        else:
            # already renamed, or the table never existed in this database
            skipped += 1
    print(f"rename: {renamed} renamed, {skipped} skipped")

    # Views last: they must point at the NEW names.
    for name in COMPAT_VIEWS:
        target = PREFIX + name
        if _exists(conn, target) and not _exists(conn, name):
            op.execute(f"CREATE VIEW {name} AS SELECT * FROM {target}")


def downgrade() -> None:
    conn = op.get_bind()

    for name in COMPAT_VIEWS:
        op.execute(f"DROP VIEW IF EXISTS {name}")

    for old in TABLES:
        new = PREFIX + old
        if _exists(conn, new) and not _exists(conn, old):
            op.rename_table(new, old)
