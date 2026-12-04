"""agentcore.delete_project for the roles that own projects

Revision ID: 0040_delete_project
Revises: 0039_delete_product
Create Date: 2026-10-27

Deleting a project deletes it with every agent in it (plan: docs/agent-product-deletion-plan.md, D3). 0006 gave
`agentcore.delete_project` to super_admin, department_admin and root only, so an owner could not delete their own
project; this adds developer and business_user, as 0038 did for `delete_agent`.

The permission is necessary, not sufficient: Agent Fabric also requires the caller to be the project's owner, the
admin of its department or the super admin of its organisation (root is refused there), and sends an owner's
project with anything in PROD for approval. IDEMPOTENT; the downgrade removes exactly the two rows added here.
"""
from __future__ import annotations

from alembic import op

revision = "0040_delete_project"
down_revision = "0039_delete_product"
branch_labels = None
depends_on = None

ACTION = "agentcore.delete_project"
ROLES = ("developer", "business_user")


def upgrade() -> None:
    from sqlalchemy import text as sqltext
    conn = op.get_bind()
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
        raise RuntimeError(f"agentcore.delete_project did not land for {missing}: check platform_roles (app='agentcore')")


def downgrade() -> None:
    from sqlalchemy import text as sqltext
    conn = op.get_bind()
    conn.execute(sqltext("""
        DELETE FROM platform_role_actions a USING platform_roles r
         WHERE a.role_id = r.id AND a.action_key = :k AND r.app = 'agentcore' AND r.key = ANY(:roles)
    """), {"k": ACTION, "roles": list(ROLES)})
