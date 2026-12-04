"""helix.lake.delete: who may delete a context lake with every product in it

Revision ID: 0041_delete_lake
Revises: 0040_delete_project
Create Date: 2026-10-27

Deletion plan D4 (docs/agent-product-deletion-plan.md). Granted, like `helix.product.delete` (0039), to the Helix roles
that own lakes and the admins above them: super_admin, workspace_admin, creator. Root is refused by Helix itself.

Necessary, not sufficient: Helix also requires the caller to be the lake's owner, or a workspace admin or super admin
whose scope covers the lake's workspace, refuses while the lake holds products the caller may not delete, and sends
an owner's lake with products in Prod for approval. Capability epochs are bumped so the new action is picked up at
once. IDEMPOTENT.
"""
from __future__ import annotations

from alembic import op

revision = "0041_delete_lake"
down_revision = "0040_delete_project"
branch_labels = None
depends_on = None

ACTION = "helix.lake.delete"
ROLES = ("super_admin", "workspace_admin", "creator")

_BUMP = """
    UPDATE platform_principals p
       SET capabilities_epoch = COALESCE(capabilities_epoch, 0) + 1, updated_at = now()
     WHERE EXISTS (SELECT 1 FROM platform_role_bindings b JOIN platform_roles r ON r.id = b.role_id
                    WHERE b.subject_id = p.id AND r.app = 'helix' AND b.revoked_at IS NULL
                      AND (b.valid_to IS NULL OR b.valid_to > now()))
"""


def upgrade() -> None:
    from sqlalchemy import text
    conn = op.get_bind()
    conn.execute(text("""
        INSERT INTO platform_action_catalogue (key, plane, description, risk_class, requires_mfa_freshness)
        VALUES (:k, 'helix', 'Delete context lakes with every product in them', 'high', false)
        ON CONFLICT (key) DO NOTHING
    """), {"k": ACTION})
    for role in ROLES:
        conn.execute(text("""
            INSERT INTO platform_role_actions (role_id, action_key, conditions)
            SELECT r.id, :k, '{}'::jsonb FROM platform_roles r WHERE r.app = 'helix' AND r.key = :role
            ON CONFLICT DO NOTHING
        """), {"k": ACTION, "role": role})
    granted = set(conn.execute(text("""
        SELECT r.key FROM platform_roles r JOIN platform_role_actions a ON a.role_id = r.id
         WHERE r.app = 'helix' AND a.action_key = :k
    """), {"k": ACTION}).scalars().all())
    if missing := [r for r in ROLES if r not in granted]:
        raise RuntimeError(f"helix.lake.delete did not land for {missing}: check platform_roles (app='helix')")
    conn.execute(text(_BUMP))


def downgrade() -> None:
    from sqlalchemy import text
    conn = op.get_bind()
    conn.execute(text("DELETE FROM platform_role_actions WHERE action_key = :k"), {"k": ACTION})
    conn.execute(text("DELETE FROM platform_action_catalogue WHERE key = :k"), {"k": ACTION})
    conn.execute(text(_BUMP))
