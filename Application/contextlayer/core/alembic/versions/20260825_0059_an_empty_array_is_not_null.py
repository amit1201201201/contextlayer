"""A CHECK that never fired.

0058 refused an update that changed nothing:

    op <> 'update' OR array_length(changed_columns, 1) > 0

`array_length` on an EMPTY array returns NULL, not 0. So for an `update` row
with `changed_columns = '{}'` the predicate is `false OR NULL` = NULL — and **a
CHECK constraint accepts NULL.** The rule read correctly, was accepted by the
database, and permitted precisely the row it named.

That is the shape of defect this platform keeps producing: something that
reports success while doing the opposite. `record` never writes such a row, so
nothing would have noticed until a future writer did — which is exactly what a
backstop is for.

Dropped by WHAT IT CONSTRAINS rather than by a guessed name. This schema's
naming convention doubles the prefix
(`ck_helix_row_deltas_ck_helix_row_deltas_…`), so `DROP CONSTRAINT IF EXISTS`
against the obvious name silently does nothing and leaves TWO checks — which is
how migration 0054 made `uat` the one refused stage.

Revision ID: 0059_an_empty_array_is_not_null
Revises: 0058_row_deltas
"""
from alembic import op

revision = "0059_an_empty_array_is_not_null"
down_revision = "0058_row_deltas"
branch_labels = None
depends_on = None


_FIXED = (
    "op <> 'update' OR coalesce(array_length(changed_columns, 1), 0) > 0"
)


def _drop_checks_mentioning(column: str) -> None:
    """Drop every CHECK on `helix_row_deltas` whose expression names `column`.

    By definition, not by name. A guessed name that does not exist makes
    `DROP ... IF EXISTS` a no-op, and the ADD below then leaves the broken check
    in place beside the working one.
    """
    op.execute(
        f"""
        DO $$
        DECLARE r record;
        BEGIN
          FOR r IN
            SELECT con.conname
              FROM pg_constraint con
              JOIN pg_class rel ON rel.oid = con.conrelid
             WHERE rel.relname = 'helix_row_deltas'
               AND con.contype = 'c'
               AND pg_get_constraintdef(con.oid) ILIKE '%{column}%'
          LOOP
            EXECUTE format('ALTER TABLE helix_row_deltas DROP CONSTRAINT %I',
                           r.conname);
          END LOOP;
        END $$;
        """
    )


def upgrade() -> None:
    _drop_checks_mentioning("changed_columns")
    op.execute(
        "ALTER TABLE helix_row_deltas"
        "  ADD CONSTRAINT ck_helix_row_deltas_update_changed_something"
        f" CHECK ({_FIXED})"
    )
    op.execute("SELECT helix_reconcile_grants()")


def downgrade() -> None:
    _drop_checks_mentioning("changed_columns")
    op.execute(
        "ALTER TABLE helix_row_deltas"
        "  ADD CONSTRAINT ck_helix_row_deltas_update_changed_something"
        "  CHECK (op <> 'update' OR array_length(changed_columns, 1) > 0)"
    )
