"""Self-approval, made representable instead of impossible.

Two CHECK constraints made a self-approved grant structurally impossible:

    ck_helix_consumption_grants_active_approved
        state <> 'active' OR approved_by IS NOT NULL
    ck_helix_consumption_grants_four_eyes
        approved_by IS NULL OR requested_by IS NULL OR approved_by <> requested_by

Together: an active grant must have an approver, and the approver may not be
the requester. That is maker/checker enforced by the database rather than only
by the route — a good control, and the reason the application-level change
alone failed at the first INSERT rather than silently writing a row.

**The constraint is not being deleted.** Dropping `four_eyes` outright would
remove the guarantee for every grant in order to permit one case, and nothing
in the row would then distinguish a deliberate override from a bug that wrote
`approved_by = requested_by` by mistake — which is exactly what the constraint
is there to catch.

Instead the exception becomes part of the schema. `self_approved` defaults to
false, so every existing row and every ordinary grant is unchanged and still
held to four eyes; the rule is only relaxed for a row that SAYS it is a
self-approval. That keeps three properties the ledger alone cannot give:

* the fact lives on the row, so `WHERE self_approved` answers "which grants
  skipped review" without replaying an event log;
* an accidental self-approval is still refused, because the flag has to be set
  deliberately in the same statement;
* the flag cannot be back-dated onto an old row without the constraint being
  re-satisfied, so it cannot be used to launder one.

Revision ID: 0043_grant_self_approval
Revises: 0042_shared_registry_defaults
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0043_grant_self_approval"
down_revision = "0042_shared_registry_defaults"
branch_labels = None
depends_on = None

TABLE = "helix_consumption_grants"
COLUMN = "self_approved"
CONSTRAINT = "ck_helix_consumption_grants_four_eyes"

#: `self_approved` widens the rule; it does not replace it. A row with the flag
#: false is held to exactly the condition that was there before.
RELAXED = (
    "approved_by IS NULL OR requested_by IS NULL "
    "OR approved_by <> requested_by OR self_approved"
)
ORIGINAL = (
    "approved_by IS NULL OR requested_by IS NULL OR approved_by <> requested_by"
)


def _has_column(bind, table: str, column: str) -> bool:
    inspector = sa.inspect(bind)
    if not inspector.has_table(table):
        return False
    return column in {c["name"] for c in inspector.get_columns(table)}


def upgrade() -> None:
    bind = op.get_bind()
    if not sa.inspect(bind).has_table(TABLE):
        return

    if not _has_column(bind, TABLE, COLUMN):
        op.add_column(
            TABLE,
            sa.Column(COLUMN, sa.Boolean(), nullable=False,
                      server_default=sa.text("false")),
        )

    # IF EXISTS on the drop: the constraint is created by the schema pack, and a
    # database built from a newer pack may already carry the widened form. A
    # migration that fails because the thing it wants to remove is absent turns
    # a no-op into an outage.
    op.execute(f"ALTER TABLE {TABLE} DROP CONSTRAINT IF EXISTS {CONSTRAINT}")
    op.execute(f"ALTER TABLE {TABLE} ADD CONSTRAINT {CONSTRAINT} CHECK ({RELAXED})")


def downgrade() -> None:
    bind = op.get_bind()
    if not sa.inspect(bind).has_table(TABLE):
        return

    # Rows that used the exception would violate the original constraint, so
    # they are returned to `pending_approval` rather than left to break the
    # ADD CONSTRAINT. Reverting a policy has to un-apply what the policy did;
    # a downgrade that only works on a database where nobody used the feature
    # is not a downgrade.
    op.execute(
        f"UPDATE {TABLE} SET state = 'pending_approval', approved_by = NULL,"
        f"       approved_at = NULL"
        f" WHERE {COLUMN}"
    )
    op.execute(f"ALTER TABLE {TABLE} DROP CONSTRAINT IF EXISTS {CONSTRAINT}")
    op.execute(f"ALTER TABLE {TABLE} ADD CONSTRAINT {CONSTRAINT} CHECK ({ORIGINAL})")
    if _has_column(bind, TABLE, COLUMN):
        op.drop_column(TABLE, COLUMN)
