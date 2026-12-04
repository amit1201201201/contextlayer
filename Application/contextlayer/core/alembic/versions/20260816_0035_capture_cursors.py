"""Declare how each entity's ROWS are captured.

`poll_watermark()` (T4) and `snapshot_diff()` (T5) have existed, complete and
correct, since Pulse was written — and neither has ever had a caller. The
scheduler says why in its own docstring: row polling "needs a declared cursor
column per entity, nothing models one, and inferring it from a temporal column
is a guess whose failure mode is silence." That was true. Nothing modelled one.

So this migration models one. Three columns on the object that already exists,
rather than a new table: the declaration is a property of the discovered entity,
and a side table keyed on the same thing would need the same tombstoning, the
same tenancy and the same lifecycle for no gain.

**`capture_mode` is a decision, not an inference.** The candidates are
*proposed* by discovery — a column called `updated_at` is a good guess — but
nothing polls until a steward sets the mode. The failure mode of a wrong cursor
is silence: rows change forever and the poll returns nothing, while the freshness
tab reports the source as current. That is not a guess worth making automatically.

**Deletes are named, not implied.** A watermark poll structurally cannot see a
deleted row: the row is gone, so no cursor value moves. Only `snapshot` mode
detects deletion, and only for entities small enough to enumerate. The mode
column makes that a stated property of each entity rather than a footnote nobody
reads.

Revision ID: 0035_capture_cursors
Revises: 0034_terms
"""

from alembic import op

revision = "0035_capture_cursors"
down_revision = "0034_terms"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        ALTER TABLE helix_discovered_objects
            ADD COLUMN IF NOT EXISTS cursor_column   text,
            ADD COLUMN IF NOT EXISTS key_column      text,
            ADD COLUMN IF NOT EXISTS capture_mode    text NOT NULL DEFAULT 'none',
            ADD COLUMN IF NOT EXISTS cursor_candidates jsonb NOT NULL DEFAULT '[]'::jsonb,
            ADD COLUMN IF NOT EXISTS capture_declared_by uuid,
            ADD COLUMN IF NOT EXISTS capture_declared_at timestamptz;
        """
    )

    # The four modes, and each is a different promise about deletes:
    #   none      — rows are not captured. The honest default.
    #   watermark — poll a monotonic column. Sees inserts and updates. NOT deletes.
    #   snapshot  — enumerate keys and diff. Sees deletes. Costs a full read.
    #   log       — a change feed the connector owns (WAL, CDC). Reserved; no
    #               connector implements one yet, and the constraint admits it
    #               so a future connector does not need a migration to be honest.
    op.execute(
        """
        ALTER TABLE helix_discovered_objects
            DROP CONSTRAINT IF EXISTS ck_helix_discovered_objects_capture_mode;
        ALTER TABLE helix_discovered_objects
            ADD CONSTRAINT ck_helix_discovered_objects_capture_mode
            CHECK (capture_mode IN ('none', 'watermark', 'snapshot', 'log'));
        """
    )

    # A mode that needs a column must HAVE one. Without this a steward could
    # switch an entity to `watermark`, leave `cursor_column` null, and the poll
    # would silently do nothing — which is the exact failure this whole
    # migration exists to make impossible.
    op.execute(
        """
        ALTER TABLE helix_discovered_objects
            DROP CONSTRAINT IF EXISTS ck_helix_discovered_objects_capture_needs_column;
        ALTER TABLE helix_discovered_objects
            ADD CONSTRAINT ck_helix_discovered_objects_capture_needs_column
            CHECK (
                capture_mode <> 'watermark' OR cursor_column IS NOT NULL
            );
        ALTER TABLE helix_discovered_objects
            DROP CONSTRAINT IF EXISTS ck_helix_discovered_objects_snapshot_needs_key;
        ALTER TABLE helix_discovered_objects
            ADD CONSTRAINT ck_helix_discovered_objects_snapshot_needs_key
            CHECK (
                capture_mode <> 'snapshot' OR key_column IS NOT NULL
            );
        """
    )

    # The scheduler asks "what is due?" per connection; this is the index it
    # walks. Partial, because `none` is the overwhelming majority and indexing
    # it would be indexing the whole table to find the few rows that matter.
    op.execute(
        """
        CREATE INDEX IF NOT EXISTS ix_helix_discovered_objects_capture
            ON helix_discovered_objects (connection_id, capture_mode)
         WHERE capture_mode <> 'none' AND disappeared_at IS NULL;
        """
    )

    # NO `helix_apply_tenancy` HERE. That function CREATES the policy, and
    # `helix_discovered_objects` is an existing table that already carries
    # `tenant_isolation` — calling it again raises DuplicateObject and fails the
    # migration. Adding columns to a table does not change whose rows they are.
    #
    # Grants ARE reconciled, because a new column on an existing table still
    # needs the application role to be able to read and write it.
    op.execute(
        """
        DO $$
        DECLARE n integer;
        BEGIN
            SELECT helix_reconcile_grants() INTO n;
            IF n IS NULL THEN
                RAISE EXCEPTION 'helix_reconcile_grants() returned NULL';
            END IF;
        END $$;
        """
    )


def downgrade() -> None:
    op.execute(
        """
        DROP INDEX IF EXISTS ix_helix_discovered_objects_capture;
        ALTER TABLE helix_discovered_objects
            DROP CONSTRAINT IF EXISTS ck_helix_discovered_objects_snapshot_needs_key,
            DROP CONSTRAINT IF EXISTS ck_helix_discovered_objects_capture_needs_column,
            DROP CONSTRAINT IF EXISTS ck_helix_discovered_objects_capture_mode,
            DROP COLUMN IF EXISTS capture_declared_at,
            DROP COLUMN IF EXISTS capture_declared_by,
            DROP COLUMN IF EXISTS cursor_candidates,
            DROP COLUMN IF EXISTS capture_mode,
            DROP COLUMN IF EXISTS key_column,
            DROP COLUMN IF EXISTS cursor_column;
        """
    )
