"""A Helix page is a permission you can grant, the way an Agent Fabric page is.

**What Access Control showed before this.** Agent Fabric's catalogue carries two
kinds of action -- `view_agent_scheduler_page`, which is PAGE ACCESS, and
`start_stop_agent`, which is something you DO on that page -- so the console can
render a real list of pages with their actions underneath. Helix's catalogue had
only the second kind: 26 capabilities named `noun.verb`. The console derives its
Pages column from the `view_*_page` convention, found none, and fell back to
making every action its own page. `Access.recertify`, `Concept.write`,
`Connection.create` were listed as if they were screens.

**The visibility itself was never broken.** `_AREA_ACTIONS` in
`platform_routes.py` maps each of the nine Helix areas to the capabilities it is
built on, and the rail already hides an area whose actions the binding lacks.
That rule stays as the FALLBACK; what this adds is the ability to say "this role
may not open Operations" without also taking away `pulse.operate`, which the
any-of rule cannot express.

**GRANTED TO EXACTLY WHAT EACH ROLE SEES TODAY**, computed from that same
`_AREA_ACTIONS` rule rather than re-decided here. Nobody gains a page and nobody
loses one on the day this runs -- which is the only safe way to introduce a
permission that gates a screen somebody is already using.

Revision ID: 0032_helix_page_permission
Revises: 0031_admin_promotes_own
"""
from alembic import op
from sqlalchemy import text

revision = "0032_helix_page_permission"
down_revision = "0031_admin_promotes_own"
branch_labels = None
depends_on = None


#: The nine areas, and the rail label each one carries. Kept in step with
#: `AREAS` in the Helix shell and `_AREA_ACTIONS` in platform_routes -- a
#: tenth area added to either without a row here simply has no page permission,
#: which the fallback rule still covers.
AREAS: dict[str, str] = {
    "dashboard":      "Dashboard",
    "work":           "My Work",
    "lakes":          "Lakes",
    "catalogue":      "Catalogue",
    "operations":     "Operations",
    "observability":  "Evidence and the decision ledger",
    "governance":     "Governance",
    "administration": "Administration",
    "copilot":        "Copilot",
}

#: Which areas each role reaches TODAY, derived from `_AREA_ACTIONS` and the
#: role's current grants. Written out rather than computed at migration time so
#: the result is reviewable and cannot change under a later edit to that map.
ROLE_PAGES: dict[str, tuple[str, ...]] = {
    "consumer": ("observability", "copilot"),
    "creator": ("dashboard", "work", "lakes", "catalogue", "operations", "copilot"),
    "reviewer": ("dashboard", "work", "lakes", "observability", "governance", "copilot"),
    "workspace_admin": tuple(AREAS),
    "super_admin": tuple(AREAS),
}


def _key(area: str) -> str:
    return f"helix.view_{area}_page"


def upgrade() -> None:
    conn = op.get_bind()

    for area, label in AREAS.items():
        conn.execute(text("""
            INSERT INTO platform_action_catalogue
                   (key, plane, description, risk_class, requires_mfa_freshness)
            VALUES (:key, 'helix', :description, 'low', false)
            ON CONFLICT (key) DO NOTHING
        """), {"key": _key(area), "description": f"Open {label}"})

    for role, areas in ROLE_PAGES.items():
        for area in areas:
            conn.execute(text("""
                INSERT INTO platform_role_actions (role_id, action_key, conditions)
                SELECT r.id, :action, '{}'::jsonb
                  FROM platform_roles r
                 WHERE r.app = 'helix' AND r.key = :role
                ON CONFLICT DO NOTHING
            """), {"role": role, "action": _key(area)})

    # NOBODY MAY LOSE A PAGE SILENTLY. If a role that can reach an area today
    # has no page grant for it, the fallback would still let them in -- but the
    # console would draw an unticked box beside a page they can open, which is
    # the kind of half-truth this table exists to avoid.
    missing = conn.execute(text("""
        SELECT r.key FROM platform_roles r
         WHERE r.app = 'helix'
           AND NOT EXISTS (SELECT 1 FROM platform_role_actions a
                            WHERE a.role_id = r.id
                              AND a.action_key LIKE 'helix.view_%_page')
    """)).scalars().all()
    if missing:
        raise RuntimeError(
            f"roles {missing} received no page permission; ROLE_PAGES is out of "
            f"step with the roles that exist"
        )

    # A role's effective action set changed, so every principal bound through
    # one needs a new capability-cache key immediately.
    conn.execute(text("""
        UPDATE platform_principals p
           SET capabilities_epoch = COALESCE(capabilities_epoch, 0) + 1,
               updated_at = now()
         WHERE EXISTS (
             SELECT 1 FROM platform_role_bindings b
               JOIN platform_roles r ON r.id = b.role_id
              WHERE b.subject_id = p.id AND r.app = 'helix'
                AND b.revoked_at IS NULL
                AND (b.valid_to IS NULL OR b.valid_to > now()))
    """))


def downgrade() -> None:
    conn = op.get_bind()
    conn.execute(text(
        "DELETE FROM platform_role_actions WHERE action_key LIKE 'helix.view_%_page'"))
    conn.execute(text(
        "DELETE FROM platform_action_catalogue WHERE key LIKE 'helix.view_%_page'"))
