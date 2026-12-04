"""project existing AgentCore departments onto the scope tree

Revision ID: 0026_dept_org_units
Revises: 0025_helix_workspace_org_units
Create Date: 2026-08-20

ORG-UNITS PLAN, PHASE 4. Phase 3 makes AgentCore write a `platform_org_units`
row whenever a department is created. This does the same for the departments
that already exist, so the tree is complete rather than only correct going
forward.

THE UNIT TAKES THE DEPARTMENT'S OWN ID. Ten AgentCore tables carry a `dept_id`
foreign key pointing at `agentcore_department.id`; reusing that id as the org
unit's primary key means not one of them moves, now or when the department
table is eventually dropped.

FLAT, NOT NESTED. `agentcore_department.parent_dept_id` exists, and this
migration writes every unit with `parent_id = NULL` regardless. Two reasons: a
wrong parent silently WIDENS a scope, which is the one mistake here that grants
access rather than withholding it; and `UNIQUE (org_id, kind, key)` makes keys
flat per kind anyway, so nesting buys nothing until the key scheme changes.
Parents are a separate, reviewed step -- open decision 2 in the plan.

THE KEY IS DERIVED, BECAUSE THERE IS NO KEY COLUMN. `agentcore_department` has
`code`, which is the natural machine name and is NULL on every row in this
estate, so the key comes from `name`. `platform_org_units.key` is `citext`, so
`HR` and `hr` are one key: two departments whose names normalise identically
would collide, and this migration REFUSES rather than dropping one silently.

IT WRITES NOTHING IT CANNOT VERIFY. If a department cannot be projected, the
migration raises and the transaction rolls back. A partial tree is worse than
no tree: it looks complete on screen and is missing the scope somebody's
binding refers to.
"""
from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0026_dept_org_units"
down_revision: Union[str, None] = "0025_helix_workspace_org_units"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, None] = None


def _ltree_label(value: str) -> str:
    """One ltree label. Must match `_ltree_label` in agentcore/api/users.py."""
    out = "".join(ch if (ch.isalnum() or ch == "_") else "_"
                  for ch in (value or "").strip().lower())
    return out or "unit"


def upgrade() -> None:
    conn = op.get_bind()

    # `agentcore_department` may not exist at all: the control plane is
    # deployable without AgentFabric, and this migration must not be the thing
    # that makes it undeployable.
    present = conn.execute(sa.text(
        "SELECT to_regclass('public.agentcore_department')")).scalar()
    if present is None:
        return

    rows = conn.execute(sa.text("""
        SELECT d.id, d.org_id, d.name, d.code, d.status,
               o.name AS org_name
          FROM agentcore_department d
          JOIN platform_organizations o ON o.id = d.org_id
         ORDER BY d.created_at
    """)).mappings().all()

    seen: dict[tuple[str, str], str] = {}
    for d in rows:
        key = _ltree_label(d["code"] or d["name"])
        org = str(d["org_id"])

        if (org, key) in seen and seen[(org, key)] != str(d["id"]):
            raise RuntimeError(
                f"Two departments in organisation {org} both derive the scope "
                f"key {key!r} -- {seen[(org, key)]} and {d['id']}. "
                f"platform_org_units.key is citext and unique per (org, kind), "
                f"so one would silently overwrite the other. Give one of them a "
                f"distinct `code` and run this again."
            )
        seen[(org, key)] = str(d["id"])

        conn.execute(sa.text("SELECT set_config('app.org_id', :o, true)"),
                     {"o": org})

        # A key already held by a DIFFERENT unit -- a Helix workspace, say --
        # is the same collision arriving from the other product.
        clash = conn.execute(sa.text("""
            SELECT id FROM platform_org_units
             WHERE org_id = :org AND kind = 'workspace' AND key = :key
               AND id <> :id
        """), {"org": org, "key": key, "id": str(d["id"])}).first()
        if clash is not None:
            raise RuntimeError(
                f"Department {d['id']} ({d['name']!r}) derives scope key "
                f"{key!r}, which org unit {clash[0]} already holds. Give the "
                f"department a distinct `code` and run this again."
            )

        conn.execute(sa.text("""
            INSERT INTO platform_org_units
                   (id, org_id, kind, parent_id, key, name, scope_path, status)
            VALUES (:id, :org, 'workspace', NULL, :key, :name,
                    text2ltree(:path), :status)
            ON CONFLICT (id) DO UPDATE
               SET name = EXCLUDED.name, status = EXCLUDED.status
        """), {
            "id": str(d["id"]), "org": org, "key": key, "name": d["name"],
            "path": f"org.{_ltree_label(d['org_name'])}.{key}",
            "status": d["status"] or "active",
        })

        conn.execute(sa.text("""
            UPDATE agentcore_department
               SET platform_scope_id = :id,
                   scope_type = 'workspace',
                   scope_path = :path
             WHERE id = :id
        """), {"id": str(d["id"]),
               "path": f"org.{_ltree_label(d['org_name'])}.{key}"})


def downgrade() -> None:
    """Unproject, without touching units this migration did not create.

    Only rows whose id is also an `agentcore_department` id are removed, so a
    workspace created by Helix or by an operator survives.
    """
    conn = op.get_bind()
    present = conn.execute(sa.text(
        "SELECT to_regclass('public.agentcore_department')")).scalar()
    if present is None:
        return

    rows = conn.execute(sa.text(
        "SELECT id, org_id FROM agentcore_department")).mappings().all()
    for d in rows:
        conn.execute(sa.text("SELECT set_config('app.org_id', :o, true)"),
                     {"o": str(d["org_id"])})
        conn.execute(sa.text(
            "DELETE FROM platform_org_units WHERE id = :id AND org_id = :org"),
            {"id": str(d["id"]), "org": str(d["org_id"])})
    conn.execute(sa.text("""
        UPDATE agentcore_department
           SET platform_scope_id = NULL, scope_type = NULL, scope_path = NULL
    """))
