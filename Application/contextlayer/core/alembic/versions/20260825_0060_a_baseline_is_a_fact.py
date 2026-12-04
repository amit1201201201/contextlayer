"""When an entity's rows were first captured.

The first pass over a table records no deltas: every row of something nobody was
watching is new TO THIS PLATFORM and not new to the business, and writing an
`insert` for each of them claims sixteen payslips were created on the day
payroll was declared.

**Inferring that from "this entity has no snapshots yet" is wrong**, and the
regression test found it: deleting the last captured row removes the last
snapshot, so the next pass looks like a first pass and silently seeds the
returning row instead of recording it as the insertion it is. The same happens
to any table that is emptied and refilled.

Deltas cannot answer it either — retention prunes them, and an entity would
quietly re-baseline the day its history aged out.

So it is recorded once, explicitly, where the rest of the capture declaration
already lives.

Revision ID: 0060_a_baseline_is_a_fact
Revises: 0059_an_empty_array_is_not_null
"""
from alembic import op

revision = "0060_a_baseline_is_a_fact"
down_revision = "0059_an_empty_array_is_not_null"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "ALTER TABLE helix_discovered_objects"
        "  ADD COLUMN IF NOT EXISTS rows_baselined_at timestamptz"
    )
    # Entities already carrying a shadow copy have been baselined — dating them
    # from their earliest snapshot rather than from now, so the backfill states
    # a fact rather than today's date.
    op.execute(
        """
        UPDATE helix_discovered_objects o
           SET rows_baselined_at = s.first_seen
          FROM (SELECT connection_id, entity, min(created_at) AS first_seen
                  FROM helix_row_snapshots
                 GROUP BY connection_id, entity) s
         WHERE s.connection_id = o.connection_id
           AND s.entity = o.object_name
           AND o.rows_baselined_at IS NULL
        """
    )
    op.execute("SELECT helix_reconcile_grants()")


def downgrade() -> None:
    op.execute(
        "ALTER TABLE helix_discovered_objects"
        "  DROP COLUMN IF EXISTS rows_baselined_at"
    )
