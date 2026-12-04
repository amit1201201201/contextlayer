"""A product can be stopped, and started again.

There was no way to stop one. Serving requires an active, unrevoked grant, and
revoking is ONE-WAY — `revoked_at`/`revoked_by`, no un-revoke — so the only
available "stop" destroyed every consumer's access and could not be undone
without re-issuing and re-approving each grant through four eyes. That is a
demolition, not a switch, and an operator who needs to stop a product for ten
minutes will not reach for it. They will edit production by hand instead.

Clearing `current_prod_version_id` is not a stop either: a grant may be pinned
to a version directly, so those consumers carry on reading regardless.

So the switch is a product-level flag, checked at the PEP door where every
consumer read is already authorised.

**Suspended is not archived and not deprecated.** `listing_state` is catalogue
VISIBILITY — whether the product appears on the shelf — and says nothing about
whether it answers. The two are independent on purpose: a deprecated product
that consumers are being migrated off must keep serving, and a published one
being investigated must be able to stop without vanishing from the catalogue.

`suspended_reason` is NOT NULL-able only by convention here rather than by a
CHECK, because the column has to be nullable for the resumed state. The API
requires it; a stop with no reason is a stop nobody can review.

Revision ID: 0067_a_product_can_be_stopped
Revises: 0066_approval_keeps_evidence
"""
from alembic import op

revision = "0067_a_product_can_be_stopped"
down_revision = "0066_approval_keeps_evidence"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "ALTER TABLE helix_context_products "
        "  ADD COLUMN IF NOT EXISTS serving_suspended boolean NOT NULL DEFAULT false, "
        "  ADD COLUMN IF NOT EXISTS suspended_at timestamptz, "
        "  ADD COLUMN IF NOT EXISTS suspended_by uuid, "
        "  ADD COLUMN IF NOT EXISTS suspended_reason text"
    )
    # The three details are meaningless without the flag, and the flag without
    # them is a stop nobody can review. Enforced rather than documented.
    op.execute(
        "ALTER TABLE helix_context_products "
        "  DROP CONSTRAINT IF EXISTS ck_helix_products_suspension_is_explained"
    )
    op.execute(
        "ALTER TABLE helix_context_products "
        "  ADD CONSTRAINT ck_helix_products_suspension_is_explained CHECK ("
        "    serving_suspended IS FALSE"
        "    OR (suspended_at IS NOT NULL AND suspended_by IS NOT NULL"
        "        AND suspended_reason IS NOT NULL))"
    )
    # Partial: the interesting question is "what is stopped right now", and
    # almost every row is serving.
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_helix_products_suspended "
        "  ON helix_context_products (serving_suspended) "
        "  WHERE serving_suspended"
    )
    op.execute("SELECT helix_reconcile_grants()")


def downgrade() -> None:
    # Dropping the column RESUMES every suspended product silently — the
    # opposite of what somebody suspending one asked for, and it would happen
    # during a migration nobody associates with serving. Refused while any
    # product is stopped.
    n = op.get_bind().execute(
        __import__("sqlalchemy").text(
            "SELECT count(*) FROM helix_context_products WHERE serving_suspended"
        )
    ).scalar()
    if n:
        raise RuntimeError(
            f"{n} product(s) are currently stopped; dropping this column would "
            "put them back into service without anyone deciding to."
        )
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
