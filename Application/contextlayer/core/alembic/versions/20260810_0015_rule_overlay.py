"""Let a product hold its own version of a lake's decision rule.

`helix_decision_rules` has carried `product_id` since the overlay landed, so
this looked like a route-parameter job. It was not: the uniqueness index is

    uq_helix_decision_rules_key  ON (org_id, lake_id, key)

with no `product_id` in it. A product-scoped rule at the same key as its lake's
therefore collides — and an override at the same key **is** the entire point of
the overlay. The column was added and the constraint that governs it was not,
which is the quiet half of a partial migration: everything reads as supported
until somebody tries the one operation the feature exists for.

**`NULLS NOT DISTINCT` is load-bearing.** Postgres treats NULLs as distinct in a
unique index by default, so widening the index naively would let two *lake-level*
rules (both `product_id IS NULL`) share a key — replacing a constraint that
worked with one that silently permits duplicate shared meaning. The same trap the
concepts index documents, one table over.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0015_rule_overlay"
down_revision = "0014_product_sources"
branch_labels = None
depends_on = None


def upgrade() -> None:
    conn = op.get_bind()

    # Refuse rather than corrupt. If two rules already share (lake, key) across
    # products the widen would succeed and the old guarantee would be gone
    # without anybody noticing which rows caused it.
    dupes = conn.execute(
        sa.text(
            """
            SELECT org_id, lake_id, key, count(*) AS n
              FROM helix_decision_rules
             GROUP BY org_id, lake_id, key, product_id
            HAVING count(*) > 1
            """
        )
    ).all()
    if dupes:
        raise RuntimeError(
            f"{len(dupes)} (lake, key, product) group(s) already duplicated; "
            "resolve before widening the uniqueness rule"
        )

    op.get_bind().exec_driver_sql(
        """
        -- It is a CONSTRAINT, not a bare index, so DROP INDEX refuses with
        -- "dependent objects still exist". Dropping the constraint takes its
        -- backing index with it.
        ALTER TABLE helix_decision_rules
            DROP CONSTRAINT IF EXISTS uq_helix_decision_rules_key;
        DROP INDEX IF EXISTS uq_helix_decision_rules_key;

        -- Recreated as a unique INDEX rather than a constraint: NULLS NOT
        -- DISTINCT is what this needs, and ON CONFLICT infers from a unique
        -- index perfectly well.
        CREATE UNIQUE INDEX uq_helix_decision_rules_key
            ON helix_decision_rules (org_id, lake_id, product_id, key)
            NULLS NOT DISTINCT;

        -- The overlay read path: give me this product's layer plus the shared
        -- one, in a single index scan rather than two.
        CREATE INDEX IF NOT EXISTS ix_helix_decision_rules_overlay
            ON helix_decision_rules (org_id, lake_id, product_id, state);
        """
    )

    op.execute(
        """
        COMMENT ON INDEX uq_helix_decision_rules_key IS
        'One rule per key per LAYER. NULLS NOT DISTINCT keeps two lake-level '
        'rules from sharing a key, which a naive widen would have permitted.'
        """
    )


def downgrade() -> None:
    op.get_bind().exec_driver_sql(
        """
        DROP INDEX IF EXISTS ix_helix_decision_rules_overlay;
        DROP INDEX IF EXISTS uq_helix_decision_rules_key;
        CREATE UNIQUE INDEX uq_helix_decision_rules_key
            ON helix_decision_rules (org_id, lake_id, key);
        """
    )
