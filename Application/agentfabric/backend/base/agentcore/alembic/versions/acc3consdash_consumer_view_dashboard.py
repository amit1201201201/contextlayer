"""grant view_dashboard to the consumer role

Self-signup on the control-plane shell lands a new account on `consumer`, and
the shell promises orchestration chat AND a dashboard. `consumer` carried four
keys and `view_dashboard` was not among them.

The runtime matrix in services/auth/permissions.py and the database matrix in
agentcore_role_permission are two copies of the same fact, and Gate G1 measures
the distance between them. Changing one without the other widens that gap, so
this migration is the other half of that edit -- not an optional follow-up.

SCOPE, STATED PLAINLY: this grants the dashboard to EVERY existing consumer,
not only to accounts created by signup. That was chosen deliberately over
minting a narrower role; if it ever needs undoing, `downgrade` removes exactly
the one grant this added and nothing else.

Revision ID: acc3consdash
Revises: acc2idxren01
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "acc3consdash"
down_revision = "acc2idxren01"
branch_labels = None
depends_on = None

ROLE = "consumer"
PERMISSION = "view_dashboard"


def _ids(bind) -> tuple[str, str] | None:
    """The role and permission this migration joins, or None if either is absent.

    A database that has not been seeded with the RBAC matrix yet is a legitimate
    state -- a fresh build stamps this revision before the seeding migrations
    have inserted anything. Returning None makes that a no-op instead of an
    IntegrityError on NULL, and the runtime matrix still grants the key.
    """
    role_id = bind.execute(
        sa.text("SELECT id FROM agentcore_role WHERE name = :n"), {"n": ROLE}
    ).scalar()
    perm_id = bind.execute(
        sa.text("SELECT id FROM agentcore_permission WHERE key = :k"), {"k": PERMISSION}
    ).scalar()
    if role_id is None or perm_id is None:
        return None
    return str(role_id), str(perm_id)


def upgrade() -> None:
    bind = op.get_bind()
    if not bind.dialect.has_table(bind, "agentcore_role_permission"):
        return
    ids = _ids(bind)
    if ids is None:
        print(f"consumer dashboard: {ROLE}/{PERMISSION} not seeded yet, skipped")
        return
    role_id, perm_id = ids

    # NOT EXISTS rather than ON CONFLICT: the table's unique constraint is on
    # `id`, not on (role_id, permission_id), so ON CONFLICT would not catch a
    # duplicate grant -- it would insert a second one.
    result = bind.execute(
        sa.text(
            """
            INSERT INTO agentcore_role_permission
                   (id, role_id, permission_id, created_at, updated_at)
            SELECT gen_random_uuid(), :role_id, :perm_id, now(), now()
             WHERE NOT EXISTS (
                   SELECT 1 FROM agentcore_role_permission
                    WHERE role_id = :role_id AND permission_id = :perm_id)
            """
        ),
        {"role_id": role_id, "perm_id": perm_id},
    )
    print(f"consumer dashboard: {result.rowcount} grant(s) added")


def downgrade() -> None:
    bind = op.get_bind()
    if not bind.dialect.has_table(bind, "agentcore_role_permission"):
        return
    ids = _ids(bind)
    if ids is None:
        return
    role_id, perm_id = ids
    bind.execute(
        sa.text(
            "DELETE FROM agentcore_role_permission"
            " WHERE role_id = :role_id AND permission_id = :perm_id"
        ),
        {"role_id": role_id, "perm_id": perm_id},
    )
