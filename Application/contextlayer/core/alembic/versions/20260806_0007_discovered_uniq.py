"""Discovery idempotency for objects with no schema.

`uq_helix_discovered_objects` was `UNIQUE (org_id, connection_id, schema_name,
object_name)`. In PostgreSQL two NULLs are **distinct** in a unique constraint
by default, so for every object whose `schema_name` is NULL the constraint
matched nothing — and the discovery upsert's `ON CONFLICT ON CONSTRAINT
uq_helix_discovered_objects DO UPDATE` never fired.

The failure was silent and cumulative: each re-discovery inserted a fresh
duplicate row. A folder of four files became eight objects after the second
scan, twelve after the third. Downstream, the planner proposed one Document
item per row, so a plan claimed to model six documents for four files — and
`first_seen_at`, which the upsert exists to preserve, was reset on every copy
because there was no copy to preserve it on.

Every file connector at folder root has a NULL `schema_name`, as does any SQL
source that does not use schemas. This was not an edge case.

`NULLS NOT DISTINCT` (PostgreSQL 15+) makes one NULL schema equal to another,
which is the semantics discovery always assumed. Existing duplicates are
collapsed first — keeping the earliest `first_seen_at`, since that column is
the whole point of the upsert — or the constraint cannot be created.

Revision ID: 0007_discovered_uniq
Revises: 0006_model_catalogue
"""
from __future__ import annotations

from alembic import op

revision = "0007_discovered_uniq"
down_revision = "0006_model_catalogue"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # 1 · Collapse duplicates. The survivor is the OLDEST row, because
    #     `first_seen_at` answers "when did this object appear in the source?"
    #     and the newest copy would answer "when did we last rescan?".
    #     Anything referencing a doomed row is repointed at the survivor first,
    #     so the delete cannot fail on a foreign key or silently orphan a
    #     classification proposal.
    op.execute(
        """
        CREATE TEMP TABLE _dupe_map ON COMMIT DROP AS
        SELECT d.id AS dead_id, k.keep_id
        FROM helix_discovered_objects d
        JOIN (
            SELECT org_id, connection_id, schema_name, object_name,
                   (array_agg(id ORDER BY first_seen_at NULLS LAST, id))[1] AS keep_id
            FROM helix_discovered_objects
            GROUP BY org_id, connection_id, schema_name, object_name
            HAVING count(*) > 1
        ) k
          ON  d.org_id = k.org_id
          AND d.connection_id = k.connection_id
          AND d.object_name = k.object_name
          AND d.schema_name IS NOT DISTINCT FROM k.schema_name
        WHERE d.id <> k.keep_id
        """
    )

    # Repoint every dependent row. Discovered as an explicit list rather than
    # ON DELETE CASCADE, because cascading a cleanup is how a data-quality
    # queue loses the items that explain why the cleanup was needed.
    for table, column in (
        ("helix_classification_proposals", "discovered_object_id"),
        ("helix_schema_drift_events", "discovered_object_id"),
    ):
        op.execute(
            f"""
            DO $$
            BEGIN
                IF to_regclass('{table}') IS NOT NULL
                   AND EXISTS (
                       SELECT 1 FROM information_schema.columns
                        WHERE table_name = '{table}' AND column_name = '{column}'
                   )
                THEN
                    EXECUTE 'UPDATE {table} t SET {column} = m.keep_id
                               FROM _dupe_map m WHERE t.{column} = m.dead_id';
                END IF;
            END $$;
            """
        )

    op.execute(
        "DELETE FROM helix_discovered_objects d USING _dupe_map m WHERE d.id = m.dead_id"
    )

    # 2 · Recreate the constraint with the semantics discovery assumed all along.
    #     The NAME is preserved because the upsert targets it by name — renaming
    #     it here would move the failure from "duplicates silently" to "500s on
    #     every discover", which is louder but no more correct.
    op.execute(
        "ALTER TABLE helix_discovered_objects "
        "DROP CONSTRAINT IF EXISTS uq_helix_discovered_objects"
    )
    op.execute(
        "ALTER TABLE helix_discovered_objects "
        "ADD CONSTRAINT uq_helix_discovered_objects "
        "UNIQUE NULLS NOT DISTINCT (org_id, connection_id, schema_name, object_name)"
    )


def downgrade() -> None:
    # Reverting restores the defect, so it is spelled out rather than hidden:
    # after this, re-discovery duplicates every NULL-schema object again.
    op.execute(
        "ALTER TABLE helix_discovered_objects "
        "DROP CONSTRAINT IF EXISTS uq_helix_discovered_objects"
    )
    op.execute(
        "ALTER TABLE helix_discovered_objects "
        "ADD CONSTRAINT uq_helix_discovered_objects "
        "UNIQUE (org_id, connection_id, schema_name, object_name)"
    )
