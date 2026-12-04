"""drop agentcore_role and agentcore_role_permission; platform_roles is the registry

Revision ID: ro1droprole01
Revises: ou2dropdept01
Create Date: 2026-08-21

The same move `agentcore_organization` and `agentcore_department` got: the
tables go, the `Role` model stays and is repointed at the control plane's.

WHY THERE IS NOTHING TO MIGRATE. `platform_roles` already held all seven
AgentCore roles, and `platform_role_actions` already held every grant
`agentcore_role_permission` carried -- per role, as a SUPERSET, once the
`agentcore.` namespace prefix is accounted for:

    role                agentcore   control plane   granted in AgentCore only
    business_user              30              39                          0
    consumer                    7               8                          0
    department_admin           48              67                          0
    developer                  30              39                          0
    leader_executive            1               1                          0
    root                       48              73                          0
    super_admin                48              67                          0

Measured 2026-08-21 against the live estate. Zero grants would be lost, so this
migration copies nothing -- it rewrites the ids that pointed at the old
registry, then drops it.

WHAT DOES MOVE: `role_id`. Unlike the department cutover, where migration 0026
gave each org unit the department's OWN id and no value had to change, the
control plane's role ids already existed and already had bindings against them.
So the two membership tables' `role_id` values are REWRITTEN to the matching
`platform_roles.id`, matched on `agentcore_role.name = platform_roles.key` with
`app = 'agentcore'`.

`app` IS LOAD-BEARING IN THAT MATCH. `super_admin` and `consumer` exist under
BOTH products, so a match on key alone would resolve some memberships to
Helix's role. That is not hypothetical -- it is the same ambiguity every
`Role.name` query in the ORM now has to filter for.

WHAT IS ACTUALLY LOST, stated plainly rather than discovered later:

* `description`, `is_system`, `created_by`/`updated_by`, timestamps -- read
  only by `api/roles.py`, which is deleted in this change. The control plane
  serves the same CRUD at `platform/v1/roles`, and the console already calls
  it rather than AgentCore's copy.
* `is_active` -- true on every row in every observed estate, so the filter it
  backed was a no-op.
* `parent_role_id` -- NULL on every row, read by nothing but that CRUD.
* The outage fallback. `services/auth/authz_source.resolve()` no longer takes a
  `legacy` thunk, so an unreachable control plane now DENIES instead of serving
  AgentCore's copy. That is deliberate -- a local copy cannot reflect a
  revocation -- and it is what Helix has always done.

A FRESH DATABASE IS FINE. The migrations that create these tables use literal
DDL, not live ORM metadata, so removing the models does not change what they
build: a new database creates them, renames them, and drops them here. History
replays as it happened rather than being rewritten into a lie about what the
schema once was.
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "ro1droprole01"
down_revision = "ou2dropdept01"
branch_labels = None
depends_on = None

_MEMBERSHIPS = ("agentcore_user_organization_membership",
                "agentcore_user_department_membership")


def _fk_names(conn, table: str, references: str):
    """Read the constraint name back rather than assuming the convention."""
    return [r[0] for r in conn.execute(sa.text("""
        SELECT con.conname FROM pg_constraint con
          JOIN pg_class cl ON cl.oid = con.conrelid
          JOIN pg_class pf ON pf.oid = con.confrelid
         WHERE con.contype = 'f' AND cl.relname = :t AND pf.relname = :r
    """), {"t": table, "r": references}).all()]


def upgrade() -> None:
    conn = op.get_bind()

    if conn.execute(sa.text(
            "SELECT to_regclass('public.agentcore_role')")).scalar() is None:
        return

    if conn.execute(sa.text(
            "SELECT to_regclass('public.platform_roles')")).scalar() is None:
        raise RuntimeError(
            "platform_roles does not exist. The control-plane lineage creates "
            "it; run the platform migrations before this one.")

    # EVERY ROLE IN USE MUST EXIST IN THE CONTROL PLANE FIRST. A membership
    # whose role has no `platform_roles` row would keep its old `role_id` after
    # the UPDATE below -- the join simply would not match it -- and the
    # repointed foreign key would then reject it. Failing here says why; failing
    # on the constraint says only that some uuid is not present.
    missing = conn.execute(sa.text("""
        SELECT DISTINCT r.name
          FROM agentcore_role r
         WHERE (EXISTS (SELECT 1 FROM agentcore_user_organization_membership m
                         WHERE m.role_id = r.id)
             OR EXISTS (SELECT 1 FROM agentcore_user_department_membership m
                         WHERE m.role_id = r.id))
           AND NOT EXISTS (SELECT 1 FROM platform_roles p
                            WHERE p.key = r.name AND p.app = 'agentcore')
         ORDER BY r.name
    """)).scalars().all()
    if missing:
        raise RuntimeError(
            f"{len(missing)} role(s) are used by a membership but have no "
            f"platform_roles row with app='agentcore': {list(missing)}. Seed "
            f"them in the control plane before dropping the local registry.")

    # DROP THE CONSTRAINT, THEN REWRITE, THEN RE-ADD IT AGAINST THE NEW TARGET.
    #
    # The order matters and the obvious one is wrong: the UPDATE writes the
    # PLATFORM role's id, which by definition is not a row in agentcore_role,
    # so the old foreign key rejects the very first row -- "Key (role_id)=...
    # is not present in table agentcore_role". There is no ordering of UPDATE
    # and ADD that avoids this; the constraint has to be absent while the
    # values are in flight.
    #
    # Alembic runs this in one transaction, so the window in which the column
    # is unconstrained is not observable by anything else.
    for table in _MEMBERSHIPS:
        names = _fk_names(conn, table, "agentcore_role")
        for name in names:
            conn.execute(sa.text(f'ALTER TABLE {table} DROP CONSTRAINT "{name}"'))

        moved = conn.execute(sa.text(f"""
            UPDATE {table} m
               SET role_id = p.id
              FROM agentcore_role r
              JOIN platform_roles p
                ON p.key = r.name AND p.app = 'agentcore'
             WHERE m.role_id = r.id
        """)).rowcount  # noqa: S608 -- identifiers are module constants

        for name in names:
            conn.execute(sa.text(
                f'ALTER TABLE {table} ADD CONSTRAINT "{name}" '
                f'FOREIGN KEY (role_id) REFERENCES platform_roles(id)'))
        print(f"  {table}: {moved} role_id value(s) repointed")

    op.execute("DROP TABLE IF EXISTS agentcore_role_permission")

    # No CASCADE. Anything still pointing here is something this migration did
    # not account for, and it should stop rather than silently drop a
    # stranger's constraint. agentcore_role's own parent_role_id
    # self-reference goes with the table.
    op.execute("DROP TABLE agentcore_role")


def downgrade() -> None:
    """Recreate the shape. The grants do not come back.

    They were never copied anywhere, because `platform_role_actions` already
    held them -- so this restores an empty `agentcore_role_permission`. The
    roles themselves are rebuilt from `platform_roles` WITH THE SAME IDS, so
    the membership foreign keys need no second rewrite on the way back.
    """
    conn = op.get_bind()

    op.create_table(
        "agentcore_role",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("name", sa.String(length=100), nullable=False),
        sa.Column("display_name", sa.String(length=255), nullable=True),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("parent_role_id", sa.Uuid(),
                  sa.ForeignKey("agentcore_role.id"), nullable=True),
        sa.Column("is_system", sa.Boolean(), nullable=False,
                  server_default=sa.text("false")),
        sa.Column("is_active", sa.Boolean(), nullable=False,
                  server_default=sa.text("true")),
        sa.Column("created_by", sa.Uuid(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.text("now()")),
        sa.Column("updated_by", sa.Uuid(), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.text("now()")),
        sa.UniqueConstraint("name", name="uq_role_name"),
    )
    op.execute("""
        INSERT INTO agentcore_role (id, name, display_name, is_system)
        SELECT id, key, display_name, true
          FROM platform_roles WHERE app = 'agentcore'
    """)

    op.create_table(
        "agentcore_role_permission",
        sa.Column("id", sa.Uuid(), primary_key=True,
                  server_default=sa.text("gen_random_uuid()")),
        sa.Column("role_id", sa.Uuid(),
                  sa.ForeignKey("agentcore_role.id"), nullable=False),
        sa.Column("permission_id", sa.Uuid(),
                  sa.ForeignKey("agentcore_permission.id"), nullable=False),
        sa.Column("created_by", sa.Uuid(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.text("now()")),
        sa.Column("updated_by", sa.Uuid(), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.text("now()")),
        sa.UniqueConstraint("role_id", "permission_id",
                            name="uq_role_permission_pair"),
    )

    for table in _MEMBERSHIPS:
        for name in _fk_names(conn, table, "platform_roles"):
            conn.execute(sa.text(f'ALTER TABLE {table} DROP CONSTRAINT "{name}"'))
            conn.execute(sa.text(
                f'ALTER TABLE {table} ADD CONSTRAINT "{name}" '
                f'FOREIGN KEY (role_id) REFERENCES agentcore_role(id)'))
