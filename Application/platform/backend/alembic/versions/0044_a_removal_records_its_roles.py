"""A removal records which roles it took, so Activate can give back exactly those.

`:remove` soft-revokes a person's roles, and a plain revoke from the console looks the same: a revoked_at and a
revoked_by. Activating a removed person must restore the roles the removal took -- not a role somebody revoked on
purpose a month earlier -- so the removal now says so in `revoked_reason`.

Removals made before this column existed are recognised once, here: a role revoked in the ten minutes up to the
moment its person was switched off (one removal revokes each product's roles seconds apart, the last one switching
the person off).

Revision ID: 0044_removal_records_roles
Revises: 0043_join_coded_deletion
"""
from __future__ import annotations

from alembic import op

revision = "0044_removal_records_roles"
down_revision = "0043_join_coded_deletion"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE platform_role_bindings ADD COLUMN IF NOT EXISTS revoked_reason text")
    op.execute("""
        UPDATE platform_role_bindings b SET revoked_reason = 'removed'
          FROM platform_principals p
         WHERE p.id = b.subject_id AND p.deprovisioned_at IS NOT NULL
           AND b.revoked_at IS NOT NULL AND b.revoked_reason IS NULL
           AND b.revoked_at BETWEEN p.deprovisioned_at - interval '10 minutes' AND p.deprovisioned_at
    """)


def downgrade() -> None:
    op.execute("ALTER TABLE platform_role_bindings DROP COLUMN IF EXISTS revoked_reason")
