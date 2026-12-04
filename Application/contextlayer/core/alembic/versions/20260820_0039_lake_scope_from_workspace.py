"""a lake's scope path descends from its workspace

Revision ID: 0039_lake_scope_path
Revises: 0038_document_pulse_application
Create Date: 2026-08-20

ORG-UNITS PLAN, PHASE 2 STEP 8.

A lake's `scope_path` was built from the CALLER'S BINDING plus the lake key.
The binding is usually at org level, so a lake living in the `default`
workspace was given `org.pwc.finance` -- a path with no `default` anywhere in
it. Three consequences, none of them loud:

  * the workspace a lake belongs to was invisible in the lake's own scope path,
    so the path and `workspace_id` could disagree and did;
  * two lakes with the same key in DIFFERENT workspaces would produce the same
    path, because the part that distinguishes them was missing;
  * `org.pwc.finance` named a node no table owned, which is fine for ltree
    ancestry and useless for granting anything AT it -- there was nothing to
    pick in the console.

The workspace is a real `platform_org_units` row now (platform 0025/0026), so
this rewrites each lake's path to descend from its workspace's path, keeping
the lake's own key as the last label.

ENFORCEMENT IS UNCHANGED, which is why this is safe to run on live data. ltree
ancestry means an org-scoped binding covers `org.pwc.default.finance` exactly as
it covered `org.pwc.finance`, and nothing filters on this column -- it is read
in two places, both of which only display it.

LAKES WHOSE WORKSPACE HAS NO ROW ARE LEFT ALONE. An estate that has not run the
platform migrations yet keeps what it has rather than being given a path
derived from nothing.
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0039_lake_scope_path"
down_revision = "0038_document_pulse_application"
branch_labels = None
depends_on = None


def upgrade() -> None:
    conn = op.get_bind()

    # The control plane's table may legitimately be absent -- Helix is
    # deployable against a database that has not been given org units, and this
    # migration must not be what makes it undeployable.
    if conn.execute(sa.text(
            "SELECT to_regclass('public.platform_org_units')")).scalar() is None:
        return

    # `subpath(scope_path, -1)` is the lake's own key -- the last label, whatever
    # the prefix happened to be. Rebuilt onto the workspace's path so the two
    # agree by construction rather than by both being written correctly.
    conn.execute(sa.text("""
        UPDATE helix_lakes l
           SET scope_path = u.scope_path || subpath(l.scope_path, -1)
          FROM platform_org_units u
         WHERE u.id = l.workspace_id
           AND l.scope_path IS NOT NULL
           AND nlevel(l.scope_path) > 0
           AND l.scope_path <> (u.scope_path || subpath(l.scope_path, -1))
    """))


def downgrade() -> None:
    """Put each lake back under its organisation root.

    The previous value was the caller's binding path plus the key, and the
    caller is not recorded, so the closest honest reconstruction is the org root
    -- which is what the binding was in every observed case.
    """
    conn = op.get_bind()
    if conn.execute(sa.text(
            "SELECT to_regclass('public.platform_org_units')")).scalar() is None:
        return
    conn.execute(sa.text("""
        UPDATE helix_lakes l
           SET scope_path = subltree(u.scope_path, 0, 2) || subpath(l.scope_path, -1)
          FROM platform_org_units u
         WHERE u.id = l.workspace_id
           AND l.scope_path IS NOT NULL
           AND nlevel(u.scope_path) >= 2
    """))
