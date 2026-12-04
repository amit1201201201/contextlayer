"""helix.product.delete: who may delete context products and their released versions

Revision ID: 0039_delete_product
Revises: 0038_delete_agent
Create Date: 2026-10-27

The Helix twin of 0038 (docs/agent-product-deletion-plan.md, D2). Granted to the Helix roles that own products and
the admins above them: super_admin, workspace_admin, creator. Reviewer and consumer own nothing and do not get it;
root is refused by Helix itself.

Necessary, not sufficient: Helix also requires the caller to be the product's owner, or a workspace admin or super
admin whose scope covers the product's workspace, and sends an owner's Prod deletion for approval. Capability epochs
are bumped (as 0023 does) so Helix's capability cache picks the new action up at once. IDEMPOTENT.
"""
from __future__ import annotations

from alembic import op

revision = "0039_delete_product"
down_revision = "0038_delete_agent"
branch_labels = None
depends_on = None

ACTION = "helix.product.delete"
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
        VALUES (:k, 'helix', 'Delete context products and their released versions', 'high', false)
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
        raise RuntimeError(f"helix.product.delete did not land for {missing}: check platform_roles (app='helix')")
    conn.execute(text(_BUMP))


def downgrade() -> None:
    from sqlalchemy import text
    conn = op.get_bind()
    conn.execute(text("DELETE FROM platform_role_actions WHERE action_key = :k"), {"k": ACTION})
    conn.execute(text("DELETE FROM platform_action_catalogue WHERE key = :k"), {"k": ACTION})
    conn.execute(text(_BUMP))
