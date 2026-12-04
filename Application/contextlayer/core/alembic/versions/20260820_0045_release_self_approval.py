"""Promotion to Prod: record who, and make self-approval representable.

Two problems, and they are the same problem seen from either side.

**The floor had no schema under it.** `promote_to_prod` refuses when
`version.created_by == principal.user_id`, and its own message is emphatic:
*"no role grant can satisfy it -- a second person must look at what you built."*
That is a good control. But `helix_product_versions` has no `promoted_by`
column, so **the database never recorded who promoted a version to Prod**.
The rule lived entirely in one `if` statement in one route; anything else that
learned to write `stage='prod'` would bypass it silently, and no query could
answer "who put this in production?" after the fact.

**And the floor makes a single-operator deployment impossible.** The freezer is
the promoter when there is one person, so every promotion refuses. There is no
flag to set and no role to grant -- by design. Correct for four-eyes, fatal for
an evaluation deployment or a solo owner, and the product now wants the owner to
be able to self-approve.

So both halves land together:

* `promoted_by` -- the missing fact. NULL on every existing row, which is
  honest: those promotions genuinely have no recorded approver, and inventing
  one from `created_by` would fabricate exactly the attribution this exists to
  establish.
* `self_approved` -- the exception, made part of the row rather than a special
  case in a route. Defaults false, so every existing row and every ordinary
  promotion is held to two identities.
* The CHECK -- **new**, not relaxed. There was none. It is written already
  widened, because adding a rule and its documented exception in one statement
  is how the exception stays visible.

This is the same shape as `0043_grant_self_approval`, deliberately: a
self-approval you can find with `WHERE self_approved` beats one you have to
reconstruct from a ledger, and a flag that must be set in the same statement
cannot be back-dated onto an old row.

Revision ID: 0045_release_self_approval
Revises: 0044_reconcile_surface_compose
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0045_release_self_approval"
down_revision = "0044_reconcile_surface_compose"
branch_labels = None
depends_on = None

TABLE = "helix_product_versions"
CONSTRAINT = "ck_helix_product_versions_four_eyes"

#: Maker is not checker -- unless the row says, in the same statement, that this
#: was a deliberate self-approval.
#:
#: Every disjunct earns its place: a version that was never promoted has no
#: approver to compare; a row promoted before `promoted_by` existed carries
#: NULL and must not be retro-failed; `created_by` is nullable on the model.
FOUR_EYES = (
    "promoted_at IS NULL "
    "OR promoted_by IS NULL "
    "OR created_by IS NULL "
    "OR promoted_by <> created_by "
    "OR self_approved"
)


def upgrade() -> None:
    # IF NOT EXISTS, AND THE REASON IS THE BASELINE, NOT THIS MIGRATION.
    #
    # `0001_graph_foundation` still creates its eleven tables from the LIVE ORM
    # metadata (`helix_metadata.sorted_tables` filtered to TENANT_TABLES). It
    # was fixed once for the SET of tables it creates, but not for their
    # COLUMNS -- so on a fresh database it creates `helix_product_versions`
    # with whatever `app.models` declares TODAY, which now includes
    # `promoted_by` and `self_approved` because this very migration added them
    # to the model. This then failed with:
    #
    #     psycopg.errors.DuplicateColumn: column "promoted_by" of relation
    #     "helix_product_versions" already exists
    #
    # A migration is a snapshot of a schema at one point in history and must
    # produce the same result forever. A baseline built from live metadata is
    # time-dependent by construction, so every column added to one of those
    # eleven tables breaks the migration that adds it -- but ONLY on a fresh
    # install, never on a database where the chain already ran. Which is why
    # this survived: it is invisible everywhere it has already worked.
    #
    # The real repair is a frozen baseline; that is a large, separate change.
    # Until then these are written to converge on the same schema whether the
    # column arrived from the baseline or from here.
    op.execute(f"ALTER TABLE {TABLE} ADD COLUMN IF NOT EXISTS promoted_by uuid")
    op.execute(
        f"ALTER TABLE {TABLE} ADD COLUMN IF NOT EXISTS self_approved boolean "
        f"NOT NULL DEFAULT false"
    )
    # Raw DDL for the constraint: passing an already-final name to
    # `op.create_check_constraint` re-applies the metadata naming convention and
    # produces a mangled, truncated name. Learned in 0044.
    #
    # Guarded for the same reason as the columns above -- and by CATALOGUE
    # LOOKUP rather than a name-swallowing DO block, so a genuinely malformed
    # constraint still fails loudly here instead of being skipped.
    op.execute(f"""
        DO $$
        BEGIN
            IF NOT EXISTS (
                SELECT 1 FROM pg_constraint WHERE conname = '{CONSTRAINT}'
            ) THEN
                ALTER TABLE {TABLE} ADD CONSTRAINT {CONSTRAINT} CHECK ({FOUR_EYES});
            END IF;
        END $$;
    """)


def downgrade() -> None:
    op.execute(f"ALTER TABLE {TABLE} DROP CONSTRAINT {CONSTRAINT}")
    op.drop_column(TABLE, "self_approved")
    op.drop_column(TABLE, "promoted_by")
