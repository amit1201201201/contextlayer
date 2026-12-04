"""Let a quality snapshot be scoped to a product.

`helix_quality_snapshots` allows `scope_kind IN ('lake','domain','owner')` and
has never held a row — its writer was never built. Meanwhile the scorecard it is
meant to snapshot has been product-scoped for some time: it selects
`product_id IS NOT DISTINCT FROM :pid`, with a comment explaining that *"coverage
is 62%"* must be a fact about the meaning one scope owns rather than a blend of
two.

So the first write would have had to lie about its own scope — recording a
product's numbers as the lake's, which is the blend the scorecard deliberately
refuses. `'product'` joins the set, and `scope_id` carries the product id (it is
already `text`, already nullable, and already in the unique key).

`'lake'` still means the shared layer, matching `product_id IS NULL` everywhere
else. The two are different rows, not two names for one.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0032_snapshot_product_scope"
down_revision = "0031_change_event_detail"
branch_labels = None
depends_on = None

_SCOPES = ("lake", "domain", "owner", "product")


def upgrade() -> None:
    conn = op.get_bind()

    values = ", ".join(f"'{s}'" for s in _SCOPES)
    op.execute(
        "ALTER TABLE helix_quality_snapshots "
        "DROP CONSTRAINT IF EXISTS ck_helix_quality_snapshots_scope_kind"
    )
    op.execute(
        "ALTER TABLE helix_quality_snapshots "
        f"ADD CONSTRAINT ck_helix_quality_snapshots_scope_kind "
        f"CHECK (scope_kind IN ({values}))"
    )

    # The read the trend chart makes: one scope, one metric, ordered by day.
    # Without it, every chart load sequential-scans a table that grows by
    # (metrics x scopes) rows a night and is never pruned.
    conn.exec_driver_sql(
        """
        CREATE INDEX IF NOT EXISTS ix_helix_quality_snapshots_trend
            ON helix_quality_snapshots
               (org_id, lake_id, scope_kind, scope_id, metric, captured_at DESC);
        """
    )

    op.execute(
        """
        COMMENT ON COLUMN helix_quality_snapshots.scope_kind IS
        'lake = the shared layer (product_id IS NULL); product = one product''s '
        'own layer, with scope_id carrying its id. The two are different rows, '
        'because the scorecard scores one layer at a time and a blended number '
        'belongs to nobody.'
        """
    )

    granted = conn.execute(sa.text("SELECT helix_reconcile_grants()")).scalar_one()
    if not granted:
        raise RuntimeError(
            "helix_reconcile_grants() touched no relations after 0032; the "
            "tenancy conventions pack is not installed on this database."
        )


def downgrade() -> None:
    values = ", ".join(f"'{s}'" for s in _SCOPES if s != "product")
    op.execute("DELETE FROM helix_quality_snapshots WHERE scope_kind = 'product'")
    op.execute(
        "ALTER TABLE helix_quality_snapshots "
        "DROP CONSTRAINT IF EXISTS ck_helix_quality_snapshots_scope_kind"
    )
    op.execute(
        "ALTER TABLE helix_quality_snapshots "
        f"ADD CONSTRAINT ck_helix_quality_snapshots_scope_kind "
        f"CHECK (scope_kind IN ({values}))"
    )
    op.execute("DROP INDEX IF EXISTS ix_helix_quality_snapshots_trend")
