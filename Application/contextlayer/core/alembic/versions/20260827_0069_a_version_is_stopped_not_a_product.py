"""A VERSION is stopped, not a product.

0067 put the switch on the product, and that was the wrong grain. Prod holds
every version that ever reached it — `v1` and `v2` are both `stage = 'prod'`,
and only `current_prod_version_id` says which one serves — so an operator
looking at the release console sees several rows and one switch. Stopping "the
product" from the `v1` row stops `v2` as well, which is not what the row says
it will do.

So the flag moves down. Each version is independently stoppable, and the door
checks the version a request will actually READ rather than the product it
belongs to.

**The product-level columns are dropped, not kept alongside.** Two switches
where one is expected is how somebody stops a product, sees it still serving
because the other switch is the live one, and stops it again harder.

Any product currently stopped hands its suspension to the version it was
serving, so nothing silently comes back into service across this migration.

Revision ID: 0069_a_version_is_stopped
Revises: 0068_a_version_is_a_number
"""
import sqlalchemy as sa
from alembic import op

revision = "0069_a_version_is_stopped"
down_revision = "0068_a_version_is_a_number"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "ALTER TABLE helix_product_versions "
        "  ADD COLUMN IF NOT EXISTS serving_suspended boolean NOT NULL DEFAULT false, "
        "  ADD COLUMN IF NOT EXISTS suspended_at timestamptz, "
        "  ADD COLUMN IF NOT EXISTS suspended_by uuid, "
        "  ADD COLUMN IF NOT EXISTS suspended_reason text"
    )
    op.execute(
        "ALTER TABLE helix_product_versions "
        "  DROP CONSTRAINT IF EXISTS ck_helix_versions_suspension_is_explained"
    )
    op.execute(
        "ALTER TABLE helix_product_versions "
        "  ADD CONSTRAINT ck_helix_versions_suspension_is_explained CHECK ("
        "    serving_suspended IS FALSE"
        "    OR (suspended_at IS NOT NULL AND suspended_by IS NOT NULL"
        "        AND suspended_reason IS NOT NULL))"
    )

    # CARRY THE SUSPENSION DOWN. A product stopped right now must not come back
    # into service because its switch moved — it hands the stop to the version
    # it was actually serving.
    op.execute(
        "UPDATE helix_product_versions v "
        "   SET serving_suspended = true, suspended_at = p.suspended_at, "
        "       suspended_by = p.suspended_by, suspended_reason = p.suspended_reason "
        "  FROM helix_context_products p "
        " WHERE p.serving_suspended "
        "   AND v.id = p.current_prod_version_id"
    )

    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_helix_versions_suspended "
        "  ON helix_product_versions (serving_suspended) WHERE serving_suspended"
    )

    # ONE SWITCH, NOT TWO. Left in place, the product flag would keep refusing
    # reads at the door for a product whose versions all say they are serving.
    op.execute("DROP INDEX IF EXISTS ix_helix_products_suspended")
    op.execute(
        "ALTER TABLE helix_context_products "
        "  DROP CONSTRAINT IF EXISTS ck_helix_products_suspension_is_explained"
    )
    op.execute(
        "ALTER TABLE helix_context_products "
        "  DROP COLUMN IF EXISTS serving_suspended, "
        "  DROP COLUMN IF EXISTS suspended_at, "
        "  DROP COLUMN IF EXISTS suspended_by, "
        "  DROP COLUMN IF EXISTS suspended_reason"
    )
    op.execute("SELECT helix_reconcile_grants()")


def downgrade() -> None:
    op.execute(
        "ALTER TABLE helix_context_products "
        "  ADD COLUMN IF NOT EXISTS serving_suspended boolean NOT NULL DEFAULT false, "
        "  ADD COLUMN IF NOT EXISTS suspended_at timestamptz, "
        "  ADD COLUMN IF NOT EXISTS suspended_by uuid, "
        "  ADD COLUMN IF NOT EXISTS suspended_reason text"
    )
    # Only the SERVING version's stop can be carried back up — a product has one
    # flag and cannot express "v1 stopped, v2 running". Any other suspension is
    # lost, which is why this refuses when one exists rather than dropping it.
    orphaned = op.get_bind().execute(
        sa.text(
            "SELECT count(*) FROM helix_product_versions v "
            "  JOIN helix_context_products p ON p.id = v.product_id "
            " WHERE v.serving_suspended "
            "   AND (p.current_prod_version_id IS NULL "
            "        OR v.id <> p.current_prod_version_id)"
        )
    ).scalar()
    if orphaned:
        raise RuntimeError(
            f"{orphaned} stopped version(s) are not the serving one; a product "
            "has a single flag and cannot express which of them is stopped."
        )
    op.execute(
        "UPDATE helix_context_products p "
        "   SET serving_suspended = true, suspended_at = v.suspended_at, "
        "       suspended_by = v.suspended_by, suspended_reason = v.suspended_reason "
        "  FROM helix_product_versions v "
        " WHERE v.serving_suspended AND v.id = p.current_prod_version_id"
    )
    op.execute(
        "ALTER TABLE helix_context_products "
        "  ADD CONSTRAINT ck_helix_products_suspension_is_explained CHECK ("
        "    serving_suspended IS FALSE"
        "    OR (suspended_at IS NOT NULL AND suspended_by IS NOT NULL"
        "        AND suspended_reason IS NOT NULL))"
    )
    op.execute("DROP INDEX IF EXISTS ix_helix_versions_suspended")
    op.execute(
        "ALTER TABLE helix_product_versions "
        "  DROP CONSTRAINT IF EXISTS ck_helix_versions_suspension_is_explained"
    )
    op.execute(
        "ALTER TABLE helix_product_versions "
        "  DROP COLUMN IF EXISTS serving_suspended, "
        "  DROP COLUMN IF EXISTS suspended_at, "
        "  DROP COLUMN IF EXISTS suspended_by, "
        "  DROP COLUMN IF EXISTS suspended_reason"
    )
