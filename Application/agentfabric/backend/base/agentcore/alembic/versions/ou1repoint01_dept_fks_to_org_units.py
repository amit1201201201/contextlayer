"""point every department foreign key at the control plane's scope tree

Revision ID: ou1repoint01
Revises: rbac1repair01
Create Date: 2026-08-20

ORG-UNITS PLAN, PHASE 6 STEP 16.

Forty-two foreign keys across thirty-four AgentCore tables referenced
`agentcore_department`. They now reference `platform_org_units`, which is where
the scope tree lives -- `platform_role_bindings.scope_path` is the enforcement
key, and a tree the control plane cannot see is a tree it cannot resolve a
binding against.

NO DATA MOVES, AND THAT IS THE WHOLE TRICK. Platform migration 0026 gave each
org unit the department's OWN id, so every `dept_id` already in these tables is
already a valid `platform_org_units.id`. Nothing is rewritten; only the
constraint's target changes.

THE DEFINITION IS REWRITTEN, NOT RETYPED. Each constraint is read back with
`pg_get_constraintdef` and only the referenced relation is substituted, so
column order, `ON DELETE`, `ON UPDATE`, `MATCH` and deferability survive
exactly. Six of the forty-two are composite, on `(org_id, dept_id)`; retyping
those by hand is how an `ON DELETE SET NULL` silently becomes `NO ACTION`.

`platform_org_units` CAN CARRY THEM. The single-column keys reference `(id)`,
its primary key; the composites reference `(org_id, id)`, and the table already
has `UNIQUE (org_id, id)`.

THE TABLE'S OWN `parent_dept_id` IS LEFT ALONE. It is self-referential, the
table still exists after this migration, and it disappears with the table in
step 17 rather than being repointed to a tree it is about to stop being part of.

VERIFIED BEFORE EACH SWAP. A `dept_id` with no matching org unit would make the
new constraint unsatisfiable, so the migration refuses rather than dropping a
constraint it cannot replace -- which would leave the column unconstrained and
say nothing.
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "ou1repoint01"
down_revision = "rbac1repair01"
branch_labels = None
depends_on = None

_SRC = "agentcore_department"
_DST = "platform_org_units"


def _constraints(conn, referencing: str):
    """(constraint, table, definition) for every FK pointing at `referencing`.

    `agentcore_department`'s own self-reference is excluded; see the docstring.
    """
    return conn.execute(sa.text(r"""
        SELECT con.conname, cl.relname, pg_get_constraintdef(con.oid) AS def
          FROM pg_constraint con
          JOIN pg_class cl ON cl.oid = con.conrelid
          JOIN pg_class pf ON pf.oid = con.confrelid
         WHERE con.contype = 'f'
           AND pf.relname = :ref
           -- AGENTCORE'S OWN TABLES ONLY. Without this the DOWNGRADE would
           -- sweep up every foreign key pointing at platform_org_units --
           -- including the ten Helix workspace keys and
           -- platform_principals.workspace_id -- and repoint them at a
           -- department table they have never had anything to do with.
           AND cl.relname LIKE 'agentcore\_%'
           AND cl.relname <> 'agentcore_department'
         ORDER BY cl.relname, con.conname
    """), {"ref": referencing}).mappings().all()


def _swap(conn, rows, frm: str, to: str) -> int:
    moved = 0
    for row in rows:
        table, name, definition = row["relname"], row["conname"], row["def"]
        new_def = definition.replace(f"REFERENCES {frm}(", f"REFERENCES {to}(")
        if new_def == definition:
            raise RuntimeError(
                f"{name} on {table} does not name {frm} in its definition: "
                f"{definition}")
        conn.execute(sa.text(
            f'ALTER TABLE {table} DROP CONSTRAINT "{name}"'))
        conn.execute(sa.text(
            f'ALTER TABLE {table} ADD CONSTRAINT "{name}" {new_def}'))
        moved += 1
    return moved


def upgrade() -> None:
    conn = op.get_bind()

    if conn.execute(sa.text(f"SELECT to_regclass('public.{_DST}')")).scalar() is None:
        raise RuntimeError(
            f"{_DST} does not exist. Run the platform migrations first: 0025 "
            f"and 0026 create the scope tree these keys are being pointed at.")

    rows = _constraints(conn, _SRC)

    # Every value has to be vouchable BEFORE the first constraint is dropped.
    # Dropping and failing halfway leaves columns unconstrained and silent.
    for row in rows:
        table = row["relname"]
        cols = row["def"].split("(", 1)[1].split(")", 1)[0]
        col = [c.strip() for c in cols.split(",")][-1]  # the dept column
        orphan = conn.execute(sa.text(f"""
            SELECT count(*) FROM {table} t
             WHERE t.{col} IS NOT NULL
               AND NOT EXISTS (SELECT 1 FROM {_DST} u WHERE u.id = t.{col})
        """)).scalar()  # noqa: S608 -- identifiers come from the catalogue
        if orphan:
            raise RuntimeError(
                f"{table}.{col} holds {orphan} value(s) with no {_DST} row. "
                f"Platform migration 0026 backfills departments into the tree; "
                f"run it, or reconcile those rows, before repointing.")

    moved = _swap(conn, rows, _SRC, _DST)
    if moved == 0:
        raise RuntimeError(
            f"No foreign keys to {_SRC} were found. Either this ran already "
            f"and the version table disagrees, or the constraints are named "
            f"differently than expected -- check before assuming success.")


def downgrade() -> None:
    conn = op.get_bind()
    if conn.execute(sa.text(f"SELECT to_regclass('public.{_SRC}')")).scalar() is None:
        raise RuntimeError(
            f"{_SRC} no longer exists, so these keys cannot point back at it.")
    _swap(conn, _constraints(conn, _DST), _DST, _SRC)
