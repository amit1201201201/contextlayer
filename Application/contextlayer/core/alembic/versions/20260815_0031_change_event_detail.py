"""Persist the change detail the capture side has always computed.

`ChangeEvent` has carried a `detail` dict since Pulse was written, and
`idempotency_key()` **hashes it** — with a comment explaining exactly why:
without it, a column added today and a different column added next month
produced the same key and the second was dropped as a duplicate forever.

So the field is load-bearing for dedupe, and `emit()` never stored it. There was
no column to store it in. The consequence is narrow and expensive: discovery
computes precisely which columns changed
(`build_routes.py` writes `{"columns": [...]}` for a new object and
`{"added": [...], "removed": [...]}` for a changed one), the event carries it as
far as the INSERT, and then it is gone. Every reader downstream could see only
*"something about payslips changed"*.

That is the difference between re-deriving every concept grounded in a table and
re-deriving the two that read the column that actually moved — and it is what
the four risk classes need to tell *a new column* (propose) from *a removed
column* (a definition may no longer hold) when both arrive as `schema_change`.

The column is jsonb and NOT NULL DEFAULT '{}' so every existing row reads as
"no detail recorded", which is true of all of them.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0031_change_event_detail"
down_revision = "0030_job_dispatch"
branch_labels = None
depends_on = None


def upgrade() -> None:
    conn = op.get_bind()

    conn.exec_driver_sql(
        """
        ALTER TABLE helix_change_events
            ADD COLUMN IF NOT EXISTS detail jsonb NOT NULL DEFAULT '{}'::jsonb;
        """
    )

    op.execute(
        """
        COMMENT ON COLUMN helix_change_events.detail IS
        'What changed, in the shape the capture tier recorded: '
        '{"columns": [...]} for a new object, {"added": [...], "removed": [...]} '
        'for a changed one. Read by the risk classifier to tell a new column '
        'from a removed one, and by the impact planner to narrow the blast '
        'radius to the columns that actually moved. Also hashed into '
        'idempotency_key, which is why two distinct schema changes to one table '
        'no longer collide.'
        """
    )

    # `detail` describes SHAPE -- column and object names -- never values. That
    # keeps the event operational metadata rather than content, which is what
    # lets an event be replayed and inspected by an operator. A tier that ever
    # wants to carry values must use `payload_ref` and stage them, which is the
    # rule the envelope already documents.
    granted = conn.execute(sa.text("SELECT helix_reconcile_grants()")).scalar_one()
    if not granted:
        raise RuntimeError(
            "helix_reconcile_grants() touched no relations after 0031; the "
            "tenancy conventions pack is not installed on this database."
        )


def downgrade() -> None:
    op.get_bind().exec_driver_sql(
        "ALTER TABLE helix_change_events DROP COLUMN IF EXISTS detail;"
    )
