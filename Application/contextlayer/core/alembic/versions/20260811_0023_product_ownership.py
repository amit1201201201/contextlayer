"""Products get a named owner and steward — the face on the asset.

Lakes and concepts have carried `owner_user_id` / `steward_user_id` since the
graph foundation. The Context Product — the unit that is versioned, granted
and consumed, the thing a renewal conversation is actually about — had
neither. So the Exchange showed certification mixes and consumer counts, and
could not answer the first question an auditor or a buyer asks: *who is
responsible for this being true?*

Two columns, not a table: ownership here is an assignment, not a history. The
ledger records every change of hands (`product.updated`), which is where the
history belongs.

Revision ID: 0023_product_ownership
Revises: 0022_rule_sweeps
"""
from __future__ import annotations

from alembic import op

revision = "0023_product_ownership"
down_revision = "0022_rule_sweeps"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.get_bind().exec_driver_sql(
        """
        ALTER TABLE helix_context_products
            ADD COLUMN IF NOT EXISTS owner_user_id uuid,
            ADD COLUMN IF NOT EXISTS steward_user_id uuid;

        COMMENT ON COLUMN helix_context_products.owner_user_id IS
        'The person answerable for this product''s meaning being true. A name, '
        'not a department — ownership is what stops a knowledge layer rotting.';
        COMMENT ON COLUMN helix_context_products.steward_user_id IS
        'The person who maintains it day to day: certifications, review '
        'cadences, violation dispositions. Distinct from the owner on purpose.';
        """
    )


def downgrade() -> None:
    op.get_bind().exec_driver_sql(
        "ALTER TABLE helix_context_products "
        "DROP COLUMN IF EXISTS owner_user_id, "
        "DROP COLUMN IF EXISTS steward_user_id;"
    )
