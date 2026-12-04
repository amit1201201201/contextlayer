"""Actually perform the 0017 backfill, and attribute it honestly.

`0017` guarded its INSERT with `WHERE l.owner_user_id IS NOT NULL` because
`bound_by` is NOT NULL and a lake's owner was the obvious attribution. Every
lake in this estate has a NULL `owner_user_id`, so the guard matched nothing,
the INSERT touched zero rows, and the migration reported success. A backfill
that silently backfills nothing is worse than one that fails: the failure is
discovered later, by somebody wondering why their lake went empty.

Two fixes, and the second is the one that matters.

**`bound_by` becomes nullable.** It was NOT NULL because a binding is normally
somebody's decision and an unattributable decision is not worth recording. These
rows are not decisions — they are the *materialisation of a default that existed
before choosing did*. Attributing them to a person would put a name against a
click nobody made, which is worse than a NULL beside a note explaining itself.

**The backfill refuses to be a no-op.** If lakes exist that should have been
filled and none were, this raises rather than returning quietly.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0018_backfill_attribution"
down_revision = "0017_sources_are_chosen"
branch_labels = None
depends_on = None

_NOTE = (
    "materialised at 0018 — this lake read every source in its workspace "
    "before selection existed, so the implicit choice was made explicit"
)


def upgrade() -> None:
    conn = op.get_bind()

    conn.exec_driver_sql(
        """
        ALTER TABLE helix_source_bindings ALTER COLUMN bound_by DROP NOT NULL;
        ALTER TABLE helix_source_bindings ADD COLUMN IF NOT EXISTS bound_note text;

        -- A row with no actor must say why it has none. Without this the NULL
        -- reads as "we lost the attribution" rather than "no person chose this".
        ALTER TABLE helix_source_bindings
            DROP CONSTRAINT IF EXISTS ck_helix_source_bindings_attributed;
        ALTER TABLE helix_source_bindings
            ADD CONSTRAINT ck_helix_source_bindings_attributed
            CHECK (bound_by IS NOT NULL OR bound_note IS NOT NULL);
        """
    )

    # How many lakes SHOULD end up with a lake-level selection: those with at
    # least one active connection in their workspace. Computed before the
    # insert so the no-op check has something to compare against.
    candidates = conn.execute(
        sa.text(
            """
            SELECT count(*) FROM helix_lakes l
             WHERE EXISTS (
                 SELECT 1 FROM helix_connections c
                  WHERE c.org_id = l.org_id AND c.workspace_id = l.workspace_id
                    AND c.status = 'active')
               AND NOT EXISTS (
                 SELECT 1 FROM helix_source_bindings b
                  WHERE b.org_id = l.org_id AND b.lake_id = l.id
                    AND b.product_id IS NULL AND b.unbound_at IS NULL)
            """
        )
    ).scalar_one()

    inserted = conn.execute(
        sa.text(
            """
            INSERT INTO helix_source_bindings
                (org_id, lake_id, product_id, connection_id, bound_by, bound_note)
            SELECT l.org_id, l.id, NULL, c.id, NULL, :note
              FROM helix_lakes l
              JOIN helix_connections c
                ON c.org_id = l.org_id
               AND c.workspace_id = l.workspace_id
               AND c.status = 'active'
             WHERE NOT EXISTS (
                    SELECT 1 FROM helix_source_bindings b
                     WHERE b.org_id = l.org_id AND b.lake_id = l.id
                       AND b.product_id IS NULL AND b.unbound_at IS NULL)
            """
        ),
        {"note": _NOTE},
    ).rowcount

    if candidates and not inserted:
        raise RuntimeError(
            f"{candidates} lake(s) needed a backfilled selection and none were "
            "written — refusing to report success for a no-op, which is how "
            "0017 shipped a silent failure"
        )

    print(f"· 0018 materialised {inserted} lake-level binding(s) across {candidates} lake(s)")


def downgrade() -> None:
    op.get_bind().exec_driver_sql(
        """
        DELETE FROM helix_source_bindings WHERE bound_note IS NOT NULL AND bound_by IS NULL;
        ALTER TABLE helix_source_bindings
            DROP CONSTRAINT IF EXISTS ck_helix_source_bindings_attributed;
        ALTER TABLE helix_source_bindings DROP COLUMN IF EXISTS bound_note;
        """
    )
