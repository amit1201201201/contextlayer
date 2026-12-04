"""agentcore.delete_agent: who may delete agents and their deployed versions

Revision ID: 0038_delete_agent
Revises: 0037_developer_everywhere
Create Date: 2026-10-27

Deleting an agent, or some of its deployed UAT/PROD versions, is its own permission (plan:
docs/agent-product-deletion-plan.md, D1.1). Granted to the roles that own agents and the admins above them:
super_admin, department_admin, developer, business_user. Root is deliberately left out (product owner's decision).

The permission is necessary, not sufficient: Agent Fabric also requires the caller to be the agent's owner, the
admin of the agent's department, or the super admin of its organisation, and sends an owner's PROD deletion for
approval. IDEMPOTENT (ON CONFLICT DO NOTHING); the downgrade removes exactly these rows.
"""
from __future__ import annotations

from alembic import op

revision = "0038_delete_agent"
down_revision = "0037_developer_everywhere"
branch_labels = None
depends_on = None

ACTION = "agentcore.delete_agent"
ROLES = ("super_admin", "department_admin", "developer", "business_user")


def upgrade() -> None:
    from sqlalchemy import text as sqltext
    conn = op.get_bind()
    conn.execute(sqltext("""
        INSERT INTO platform_action_catalogue (key, plane, description, risk_class)
        VALUES (:k, 'agentcore', 'Delete agents and their deployed versions', 'high')
        ON CONFLICT (key) DO NOTHING
    """), {"k": ACTION})
    for role in ROLES:
        conn.execute(sqltext("""
            INSERT INTO platform_role_actions (role_id, action_key, conditions)
            SELECT r.id, :k, '{}'::jsonb FROM platform_roles r WHERE r.app = 'agentcore' AND r.key = :role
            ON CONFLICT DO NOTHING
        """), {"k": ACTION, "role": role})
    granted = set(conn.execute(sqltext("""
        SELECT r.key FROM platform_roles r JOIN platform_role_actions a ON a.role_id = r.id
         WHERE r.app = 'agentcore' AND a.action_key = :k
    """), {"k": ACTION}).scalars().all())
    if missing := [r for r in ROLES if r not in granted]:
        raise RuntimeError(f"agentcore.delete_agent did not land for {missing}: check platform_roles (app='agentcore')")


def downgrade() -> None:
    from sqlalchemy import text as sqltext
    conn = op.get_bind()
    conn.execute(sqltext("DELETE FROM platform_role_actions WHERE action_key = :k"), {"k": ACTION})
    conn.execute(sqltext("DELETE FROM platform_action_catalogue WHERE key = :k"), {"k": ACTION})
