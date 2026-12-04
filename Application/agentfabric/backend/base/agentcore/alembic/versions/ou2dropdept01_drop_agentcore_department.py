"""drop agentcore_department; the scope tree is the department

Revision ID: ou2dropdept01
Revises: ou1repoint01
Create Date: 2026-08-21

ORG-UNITS PLAN, PHASE 6 STEP 17. The same move `agentcore_organization` got:
the table goes, the model stays and is repointed at the control plane's table.

NOTHING IS MIGRATED, BECAUSE NOTHING NEEDS TO BE. Platform migration 0026 gave
each `platform_org_units` row the department's OWN id, and ou1repoint01 moved
all forty-two foreign keys onto it. Every `dept_id` in thirty-four tables
already resolves. Dropping this table removes a duplicate, not a record.

WHAT IS ACTUALLY LOST, stated plainly rather than discovered later:

* `admin_user_id` -- who administers a department. It is an
  `agentcore.department_admin` binding at the department's scope now. Existing
  values are NOT backfilled into bindings; that was a deliberate decision, so
  anyone currently administering a department needs a grant before the screens
  that ask "which departments do I administer" answer for them again.
* `description` and `code` -- set on no row in any observed estate.
* `parent_dept_id` -- never read. The tree's own `parent_id` replaces it.

A FRESH DATABASE IS FINE, and this is worth spelling out because it is the
obvious worry. The migrations that CREATE this table use literal DDL, not live
ORM metadata, so removing the model does not change what they build: a new
database creates `department`, renames it to `agentcore_department`, alters it a
few times, and drops it here. Wasteful, and correct -- history replays as it
happened. Rewriting those older migrations to skip it would make the recorded
history a lie about what the schema once was.

The `Department` model no longer describes this table, so once it is dropped the
ORM and the database agree again. Leave the model pointing here and every boot
fails the schema check instead.
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "ou2dropdept01"
down_revision = "ou1repoint01"
branch_labels = None
depends_on = None


def upgrade() -> None:
    conn = op.get_bind()

    if conn.execute(sa.text(
            "SELECT to_regclass('public.agentcore_department')")).scalar() is None:
        return

    # REFUSE IF ANYTHING STILL POINTS HERE. ou1repoint01 moved every foreign
    # key except this table's own parent_dept_id, which goes with it. A key that
    # is still attached means that migration did not run or did not finish, and
    # dropping the table would either fail loudly or -- with CASCADE, which is
    # why this does not use CASCADE -- silently remove somebody else's
    # constraint.
    others = conn.execute(sa.text("""
        SELECT cl.relname, con.conname
          FROM pg_constraint con
          JOIN pg_class cl ON cl.oid = con.conrelid
          JOIN pg_class pf ON pf.oid = con.confrelid
         WHERE con.contype = 'f'
           AND pf.relname = 'agentcore_department'
           AND cl.relname <> 'agentcore_department'
    """)).all()
    if others:
        raise RuntimeError(
            f"{len(others)} foreign key(s) still reference agentcore_department: "
            f"{others[:5]}. Run ou1repoint01 first -- it moves them onto "
            f"platform_org_units, which holds the same ids.")

    # EVERY DEPARTMENT MUST ALREADY BE IN THE TREE. Dropping a row that has no
    # org unit would lose a scope that thirty-four tables still reference by id.
    missing = conn.execute(sa.text("""
        SELECT count(*) FROM agentcore_department d
         WHERE NOT EXISTS (SELECT 1 FROM platform_org_units u WHERE u.id = d.id)
    """)).scalar()
    if missing:
        raise RuntimeError(
            f"{missing} department(s) have no platform_org_units row with the "
            f"same id. Platform migration 0026 backfills them; run it first.")

    op.execute("DROP TABLE agentcore_department")

    # The enum existed only for this table's `status`. `platform_org_units.status`
    # is plain text with a wider vocabulary, so the type has no remaining user.
    op.execute("DROP TYPE IF EXISTS dept_status_enum")


def downgrade() -> None:
    """Recreate the shape, without the contents.

    The rows cannot come back: they were never copied anywhere, because they did
    not need to be -- `platform_org_units` holds the same ids and the same
    names. This restores a table that the repointed foreign keys no longer use,
    which is enough for `ou1repoint01.downgrade()` to run after it.
    """
    op.execute("""
        CREATE TYPE dept_status_enum AS ENUM ('active', 'archived')
    """)
    op.create_table(
        "agentcore_department",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("org_id", sa.Uuid(), nullable=False),
        sa.Column("name", sa.String(length=255), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("code", sa.String(length=50), nullable=True),
        sa.Column("parent_dept_id", sa.Uuid(), nullable=True),
        sa.Column("admin_user_id", sa.Uuid(), nullable=True),
        sa.Column("status", sa.Enum("active", "archived",
                                    name="dept_status_enum"), nullable=False),
        sa.Column("platform_scope_id", sa.Uuid(), nullable=True),
        sa.Column("scope_type", sa.Text(), nullable=True),
        sa.Column("scope_path", sa.Text(), nullable=True),
        sa.Column("created_by", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_by", sa.Uuid(), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.execute("""
        INSERT INTO agentcore_department
               (id, org_id, name, status, created_by, created_at, updated_at)
        SELECT u.id, u.org_id, u.name,
               CASE WHEN u.status = 'archived' THEN 'archived'
                    ELSE 'active' END::dept_status_enum,
               COALESCE(u.created_by, '00000000-0000-0000-0000-000000000000'::uuid),
               COALESCE(u.created_at, now()), COALESCE(u.updated_at, now())
          FROM platform_org_units u
         WHERE u.kind = 'workspace'
    """)
