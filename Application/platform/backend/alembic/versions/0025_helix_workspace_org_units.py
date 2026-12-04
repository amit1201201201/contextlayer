"""give every Helix workspace a real control-plane row

Revision ID: 0025_helix_workspace_org_units
Revises: 0024_person_first_last_name
Create Date: 2026-08-20

ORG-UNITS PLAN, PHASE 1. Helix has no `helix_workspaces` table and says so in
its own code: "a workspace is a control-plane entity, not a Helix table"
(`contextlayer/core/app/api/build_routes.py`). Ten `helix_*` tables carry a
`workspace_id`, none of them constrained, and because nothing ever created a
workspace, Helix DERIVED one:

    uuid.uuid5(_WORKSPACE_NS, f"helix:workspace:{org_id}")

So every Helix object in the estate already points at an id the control plane
has never heard of. This creates those rows.

IT REUSES THE DERIVED ID RATHER THAN MINTING A NEW ONE. That is what makes this
lossless: not one Helix row is rewritten, because every `workspace_id` they
already hold becomes a valid `platform_org_units.id` the moment these rows
exist. Verified against the estate before writing: the derivation reproduces
exactly, and solely, the workspace ids present in `helix_lakes`,
`helix_connections` and `helix_consumers`.

`_WORKSPACE_NS` IS COPIED, NOT IMPORTED, and that is deliberate. A migration
must produce the same rows in five years whatever the application code has
become; importing from `build_routes` would make this file's behaviour change
when that constant changes, which is the one thing a migration may never do.
The `downgrade` is safe precisely because the value is pinned here.

THE PATH IS `org.<slug>.default`, NOT `org.<slug>`. The organisation's own path
is `org.<slug>` and role bindings already sit on it; giving a workspace the same
ltree would make an org-scoped grant and a workspace-scoped grant the same node,
and would collide with `UNIQUE (org_id, scope_path)` the moment a second unit
wanted the root.

TENANT CONTEXT IS SET PER ORG. `platform_org_units` has FORCE ROW LEVEL
SECURITY with `WITH CHECK (org_id = app_current_org())`, so an INSERT is refused
unless `app.org_id` names that org. A superuser bypasses RLS and would not
notice; the migration user in a real deployment is not one. Setting it
explicitly makes this work in both.
"""
from __future__ import annotations

import uuid
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0025_helix_workspace_org_units"
down_revision: Union[str, None] = "0024_person_first_last_name"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, None] = None

#: PINNED. Must equal `_WORKSPACE_NS` in contextlayer build_routes.py, and must
#: never be changed here -- these ids are already in ten Helix tables.
_WORKSPACE_NS = uuid.UUID("6f1b6a2e-0d3a-5a9f-9c1e-3b7d5a2f4c88")

_KEY = "default"


def _derived(org_id) -> uuid.UUID:
    return uuid.uuid5(_WORKSPACE_NS, f"helix:workspace:{org_id}")


def _slug(name: str) -> str:
    """The org's label inside an ltree.

    ltree labels allow letters, digits and underscore only, so anything else
    becomes an underscore. This mirrors `org_slug_from_name` closely enough for
    a path; the path is also written into `scope_path` by the API for units
    created later, and both must agree.
    """
    out = "".join(ch if (ch.isalnum() or ch == "_") else "_"
                  for ch in (name or "").strip().lower())
    return out or "org"


def upgrade() -> None:
    conn = op.get_bind()
    orgs = conn.execute(sa.text(
        "SELECT id, name, COALESCE(products, ARRAY[]::text[]) AS products "
        "  FROM platform_organizations")).mappings().all()

    for org in orgs:
        # ONLY ORGS THAT ACTUALLY HAVE HELIX. Creating a "Default workspace"
        # inside an AgentCore-only organisation puts a node in the console that
        # nothing will ever use. An org that adds Helix later still works: the
        # product keeps its derivation as a fallback for exactly that case, and
        # the row can be created then.
        if "helix" not in list(org["products"]):
            continue

        # Per-org tenant context; see the module docstring.
        conn.execute(sa.text("SELECT set_config('app.org_id', :o, true)"),
                     {"o": str(org["id"])})

        conn.execute(sa.text("""
            INSERT INTO platform_org_units
                   (id, org_id, kind, parent_id, key, name, scope_path, status)
            VALUES (:id, :org, 'workspace', NULL, :key, :name,
                    text2ltree(:path), 'active')
            ON CONFLICT (id) DO NOTHING
        """), {
            "id": str(_derived(org["id"])),
            "org": str(org["id"]),
            "key": _KEY,
            "name": "Default workspace",
            "path": f"org.{_slug(org['name'])}.{_KEY}",
        })


def downgrade() -> None:
    """Remove only the rows this migration could have created.

    Matched on the DERIVED id, so a workspace an operator created by hand is
    never touched -- its id is random and cannot collide with a uuid5 of this
    namespace. Helix rows that reference the id are left alone: they held that
    value before this migration ran and are no worse off after it is undone.
    """
    conn = op.get_bind()
    orgs = conn.execute(sa.text(
        "SELECT id FROM platform_organizations")).mappings().all()
    for org in orgs:
        conn.execute(sa.text("SELECT set_config('app.org_id', :o, true)"),
                     {"o": str(org["id"])})
        conn.execute(sa.text(
            "DELETE FROM platform_org_units WHERE id = :id AND org_id = :org"),
            {"id": str(_derived(org["id"])), "org": str(org["id"])})
