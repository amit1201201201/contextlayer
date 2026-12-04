"""constrain every workspace_id to a real control-plane row

Revision ID: 0040_workspace_fk
Revises: 0039_lake_scope_path
Create Date: 2026-08-20

ORG-UNITS PLAN, PHASE 1 STEP 6 -- deliberately last.

Ten `helix_*` tables carry a `workspace_id` and none of them had a foreign key,
because for as long as nothing created workspaces the column held ids Helix had
invented and no table could vouch for. Constraining it then would have rejected
every write.

WHY THIS COMES AFTER EVERYTHING ELSE, AND NOT WITH 0025. Adding the constraint
while the product could still DERIVE an id turns a safety net into a crash: the
derivation names a row that does not exist, and the FK refuses the insert. The
plan originally put this in Phase 1 beside the backfill; implementing it showed
steps 5 and 6 in conflict, and this is the resolution. The order that works is:

    0025 creates the rows
      -> the product reads them instead of deriving
      -> POST /orgs creates one with every new organisation
      -> the derivation is removed
      -> only then, this.

NOT VALIDATED IMMEDIATELY. Each constraint is added `NOT VALID` and validated in
a second statement. `NOT VALID` takes a brief lock and does not scan the table;
`VALIDATE CONSTRAINT` scans without blocking writes. On a large estate the
one-step form would hold an ACCESS EXCLUSIVE lock across a full scan of ten
tables, which is an outage rather than a migration.

ON DELETE RESTRICT, not CASCADE. Deleting a workspace that still holds lakes
should fail loudly and make somebody move or delete them first. CASCADE would
silently destroy an organisation's work because a scope row was tidied up.
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0040_workspace_fk"
down_revision = "0039_lake_scope_path"
branch_labels = None
depends_on = None

_FK = "fk_{table}_workspace_org_unit"


def _tables(conn) -> list[str]:
    return [r[0] for r in conn.execute(sa.text("""
        SELECT table_name FROM information_schema.columns
         WHERE table_schema = 'public'
           AND table_name LIKE 'helix\\_%'
           AND column_name = 'workspace_id'
         ORDER BY table_name
    """))]


def upgrade() -> None:
    conn = op.get_bind()

    if conn.execute(sa.text(
            "SELECT to_regclass('public.platform_org_units')")).scalar() is None:
        # Helix is deployable against a database with no control-plane tables.
        # A missing target is not a reason to fail the upgrade; it is a reason
        # to have no constraint.
        return

    for table in _tables(conn):
        # A VALUE THAT CANNOT BE VOUCHED FOR STOPS THE MIGRATION. Silently
        # skipping the table would leave exactly the unconstrained column this
        # exists to remove, and nothing would ever say so.
        orphan = conn.execute(sa.text(f"""
            SELECT count(*) FROM {table} t
             WHERE t.workspace_id IS NOT NULL
               AND NOT EXISTS (SELECT 1 FROM platform_org_units u
                                WHERE u.id = t.workspace_id)
        """)).scalar()  # noqa: S608 -- table name from information_schema
        if orphan:
            raise RuntimeError(
                f"{table} holds {orphan} workspace_id value(s) with no "
                f"platform_org_units row. Run the platform migrations first "
                f"(0025 backfills them), or reconcile those rows; adding the "
                f"constraint now would reject writes against them."
            )

        name = _FK.format(table=table)
        conn.execute(sa.text(f"""
            ALTER TABLE {table}
              ADD CONSTRAINT {name}
              FOREIGN KEY (workspace_id) REFERENCES platform_org_units (id)
              ON DELETE RESTRICT
              NOT VALID
        """))
        conn.execute(sa.text(
            f"ALTER TABLE {table} VALIDATE CONSTRAINT {name}"))


def downgrade() -> None:
    conn = op.get_bind()
    for table in _tables(conn):
        conn.execute(sa.text(
            f"ALTER TABLE {table} DROP CONSTRAINT IF EXISTS "
            f"{_FK.format(table=table)}"))
