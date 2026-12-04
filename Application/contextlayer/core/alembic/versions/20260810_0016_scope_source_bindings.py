"""Source selection belongs to the LAKE as well as the product.

`0014` gave products a source selection and left lakes reading every active
connection in the organisation — so creating a brand-new lake still showed
"BOUND SOURCES 3" for three sources nobody had bound to it. Fixing the second
query in place would have been a patch; the actual shape of the problem is that
*a compile scope chooses its sources*, and there are two compile scopes.

So this generalises the table rather than adding a sibling: `product_id` becomes
nullable and `lake_id` becomes required, giving exactly the layering concepts
already use —

    (lake_id = L, product_id IS NULL)  the LAKE's selection
    (lake_id = L, product_id = P)      that product's selection

and resolution walks the same ladder: **the product's choice, then its lake's
choice, then every source in the workspace.** A product that has expressed no
opinion inherits its lake's, which is the behaviour a reader already expects
from every other overlay in this platform.

Renamed to match. `helix_product_source_bindings` would be a lie the moment a
row carries a NULL `product_id`, and a table whose name contradicts half its
rows is how the next person builds the wrong thing.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0016_scope_source_bindings"
down_revision = "0015_rule_overlay"
branch_labels = None
depends_on = None


def upgrade() -> None:
    conn = op.get_bind()

    conn.exec_driver_sql(
        """
        ALTER TABLE helix_product_source_bindings
            RENAME TO helix_source_bindings;

        ALTER TABLE helix_source_bindings
            ADD COLUMN IF NOT EXISTS lake_id uuid;
        """
    )

    # Backfill from the product each existing row points at, so the rename does
    # not strand rows that were correct before it.
    conn.exec_driver_sql(
        """
        UPDATE helix_source_bindings b
           SET lake_id = p.lake_id
          FROM helix_context_products p
         WHERE p.org_id = b.org_id AND p.id = b.product_id
           AND b.lake_id IS NULL;
        """
    )

    orphans = conn.execute(
        sa.text("SELECT count(*) FROM helix_source_bindings WHERE lake_id IS NULL")
    ).scalar_one()
    if orphans:
        raise RuntimeError(
            f"{orphans} binding(s) could not resolve a lake from their product; "
            "refusing to make lake_id NOT NULL over rows that would be lost"
        )

    conn.exec_driver_sql(
        """
        ALTER TABLE helix_source_bindings
            ALTER COLUMN lake_id SET NOT NULL,
            ALTER COLUMN product_id DROP NOT NULL;

        ALTER TABLE helix_source_bindings
            DROP CONSTRAINT IF EXISTS fk_helix_product_source_bindings_product;
        ALTER TABLE helix_source_bindings
            ADD CONSTRAINT fk_helix_source_bindings_product
            FOREIGN KEY (org_id, product_id)
            REFERENCES helix_context_products (org_id, id) ON DELETE CASCADE;

        ALTER TABLE helix_source_bindings
            ADD CONSTRAINT fk_helix_source_bindings_lake
            FOREIGN KEY (org_id, lake_id)
            REFERENCES helix_lakes (org_id, id) ON DELETE CASCADE;

        -- One LIVE binding per (scope, connection). NULLS NOT DISTINCT so two
        -- LAKE-level bindings of the same source collide with each other rather
        -- than both being accepted — the same trap the rules index documents.
        DROP INDEX IF EXISTS uq_helix_product_source_bindings_live;
        CREATE UNIQUE INDEX uq_helix_source_bindings_live
            ON helix_source_bindings (org_id, lake_id, product_id, connection_id)
            NULLS NOT DISTINCT
            WHERE unbound_at IS NULL;

        DROP INDEX IF EXISTS ix_helix_product_source_bindings_product;
        CREATE INDEX IF NOT EXISTS ix_helix_source_bindings_scope
            ON helix_source_bindings (org_id, lake_id, product_id)
            WHERE unbound_at IS NULL;
        """
    )

    op.execute(
        """
        COMMENT ON TABLE helix_source_bindings IS
        'Which sources a compile scope reads. product_id NULL is the LAKE''s '
        'selection; set, it is that product''s. Resolution is product, then '
        'lake, then every source in the workspace — NO ROWS AT A LEVEL MEANS '
        'INHERIT, never "none".'
        """
    )

    n = conn.execute(sa.text("SELECT helix_reconcile_grants()")).scalar_one()
    if not n:
        raise RuntimeError("helix_reconcile_grants() touched no relations")


def downgrade() -> None:
    op.get_bind().exec_driver_sql(
        """
        DELETE FROM helix_source_bindings WHERE product_id IS NULL;
        DROP INDEX IF EXISTS uq_helix_source_bindings_live;
        DROP INDEX IF EXISTS ix_helix_source_bindings_scope;
        ALTER TABLE helix_source_bindings DROP COLUMN IF EXISTS lake_id;
        ALTER TABLE helix_source_bindings ALTER COLUMN product_id SET NOT NULL;
        ALTER TABLE helix_source_bindings RENAME TO helix_product_source_bindings;
        CREATE UNIQUE INDEX uq_helix_product_source_bindings_live
            ON helix_product_source_bindings (org_id, product_id, connection_id)
            WHERE unbound_at IS NULL;
        """
    )
