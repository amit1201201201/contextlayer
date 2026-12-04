"""A Creator does not open Approvals.

`MyWork` set SHOW_LEGACY_QUEUES = false, which stopped rendering the Queue and
Proposals tabs. What is left is Models and Context products -- both approval
queues -- and the rail entry was renamed to "Approvals" to say so. A Creator
still held `helix.view_work_page` from 0032, which granted every page each role
could reach on the day it ran, so they opened a screen with nothing on it.

`reviewer` keeps the page and the approve end. They are the checker half of
maker/checker and the queue is theirs to work.

Revision ID: 0035_approvals_for_approvers
Revises: 0034_join_pages_understudies
"""
from alembic import op
from sqlalchemy import text

revision = "0035_approvals_for_approvers"
down_revision = "0034_join_pages_understudies"
branch_labels = None
depends_on = None


#: role -> the actions it loses.
REVOKED: dict[str, tuple[str, ...]] = {
    "creator": ("helix.view_work_page",),
}


def _bump_epoch(conn) -> None:
    """New capability-cache key for anyone bound through a helix role."""
    conn.execute(text("""
        UPDATE platform_principals p
           SET capabilities_epoch = COALESCE(capabilities_epoch, 0) + 1,
               updated_at = now()
         WHERE EXISTS (
             SELECT 1 FROM platform_role_bindings b
               JOIN platform_roles r ON r.id = b.role_id
              WHERE b.subject_id = p.id AND r.app = 'helix'
                AND b.revoked_at IS NULL
                AND (b.valid_to IS NULL OR b.valid_to > now()))
    """))


def upgrade() -> None:
    conn = op.get_bind()

    for role, actions in REVOKED.items():
        conn.execute(text("""
            DELETE FROM platform_role_actions a
             USING platform_roles r
             WHERE r.id = a.role_id
               AND r.app = 'helix' AND r.key = :role
               AND a.action_key = ANY(:actions)
        """), {"role": role, "actions": list(actions)})

    # The queue still needs somebody who can work it.
    holders = conn.execute(text("""
        SELECT count(*) FROM platform_role_actions a
          JOIN platform_roles r ON r.id = a.role_id
         WHERE r.app = 'helix' AND a.action_key = 'helix.view_work_page'
    """)).scalar()
    if not holders:
        raise RuntimeError("no helix role can open Approvals any more")

    # A role that loses its last page signs in to an empty rail.
    stranded = conn.execute(text("""
        SELECT r.key FROM platform_roles r
         WHERE r.app = 'helix' AND r.key = ANY(:roles)
           AND NOT EXISTS (SELECT 1 FROM platform_role_actions a
                            WHERE a.role_id = r.id
                              AND a.action_key LIKE 'helix.view_%_page')
    """), {"roles": list(REVOKED)}).scalars().all()
    if stranded:
        raise RuntimeError(f"roles {stranded} have no page left to open")

    _bump_epoch(conn)


def downgrade() -> None:
    conn = op.get_bind()

    for role, actions in REVOKED.items():
        for action in actions:
            conn.execute(text("""
                INSERT INTO platform_role_actions (role_id, action_key, conditions)
                SELECT r.id, :action, '{}'::jsonb
                  FROM platform_roles r
                 WHERE r.app = 'helix' AND r.key = :role
                ON CONFLICT DO NOTHING
            """), {"role": role, "action": action})

    _bump_epoch(conn)
