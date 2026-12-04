"""A scheduled re-discovery that fails is indistinguishable from one that never ran.

`helix_connection_tests` only ever gained a row from the manual **Test**
button (`POST /connections/{id}:test`). The 15-minute-to-daily scheduled
sweep (`pulse/sweep.py::capture_due`) re-reads a source's shape on the same
interval the Sync frequency control promises, and on failure it did nothing
more than roll back and log a warning server-side — the connection's
`last_synced_at` watermark simply stopped advancing, with no record of
*why*, visible nowhere an operator could see it. A credential could expire on
a Tuesday and stay broken for a week with the UI reporting nothing beyond a
staleness the operator had no way to tell apart from "nothing changed."

`trigger` says who ran the probe: `manual` (a human clicked Test) or
`scheduled` (the sweep did, on a state transition — see `sweep.py::_rediscover`
for why only transitions are logged rather than one row per tick).

Revision ID: 0081_a_test_knows_who_ran_it

KEPT UNDER 32 CHARACTERS, same reason 0070 gives.
Revises: 0080_join_notify_and_registry

RE-PARENTED onto the trunk tip, same reason 0070 gives for its own rename
from 0064: this was authored as 0071 off 0070_verbs_await_approval at the
same time as the 0071_a_minted_verb_is_live / 0071_a_person_is_told fork
that 0080_join_notify_and_registry already resolves. Sequencing it after
that merge keeps the history linear and leaves no second merge node for a
single-parent migration that doesn't need one.
"""

from __future__ import annotations

from alembic import op

revision = "0081_a_test_knows_who_ran_it"
down_revision = "0080_join_notify_and_registry"
branch_labels = None
depends_on = None

TABLE = "helix_connection_tests"


def upgrade() -> None:
    # NOT NULL WITH A SERVER DEFAULT: every row written before this migration
    # came from the manual Test button, so 'manual' is not a guess for them —
    # it's the actual fact, and a nullable column would make "who ran this"
    # a third state every reader has to handle for no row that needs it.
    # IDEMPOTENT DDL, because `helix_connection_tests` is one of the tables an
    # earlier migration creates from LIVE model metadata rather than frozen
    # DDL (six migrations do this -- 0001, 0002, 0003, 0004, 0045, 0072). On a
    # database that predates this change the column is genuinely new; on a
    # fresh one the model already carries it, so the table arrives with the
    # column and constraint already present and an unconditional ADD fails
    # with DuplicateColumn, rolling back the entire chain.
    op.execute(
        f"ALTER TABLE {TABLE} ADD COLUMN IF NOT EXISTS trigger TEXT NOT NULL DEFAULT 'manual'"
    )
    # Postgres has no ADD CONSTRAINT IF NOT EXISTS; drop-then-add is the
    # idempotent form used elsewhere in this lineage (0013, 0072).
    op.execute(f"ALTER TABLE {TABLE} DROP CONSTRAINT IF EXISTS ck_{TABLE}_trigger")
    op.execute(
        f"ALTER TABLE {TABLE} ADD CONSTRAINT ck_{TABLE}_trigger "
        f"CHECK (trigger IN ('manual', 'scheduled'))"
    )

    # The application role cannot read a column it was never granted.
    op.execute("SELECT helix_reconcile_grants();")


def downgrade() -> None:
    op.drop_constraint(f"ck_{TABLE}_trigger", TABLE, type_="check")
    op.drop_column(TABLE, "trigger")
