"""Coded agents and apps get three AgentCore permissions.

Agent Fabric's "Coded Agent / App" feature (bring-your-own code, deployed to Azure
Container Apps) needs its own actions: they are new screens and new powers, and
overloading an existing key such as `move_uat_to_prod` would grant them to
everyone who can promote a canvas agent without anyone deciding that.

    agentcore.view_coded_apps     see the Apps page, versions, logs, URLs   low
    agentcore.deploy_coded_apps   deploy to dev/UAT, roll back, set secrets medium
    agentcore.promote_coded_apps  ask for a PROD release (approval still   high
                                  required; approving uses the existing
                                  approve_reject_page)

WHO GETS THEM. View mirrors `view_projects_page` exactly. Deploy and promote go
to the roles that write code -- developer and the admin roles -- and NOT to
business_user: coded apps are code-first, and business users keep the canvas.
That is the one product decision in this revision; widening it later is a new
migration, not an edit to this one.

`risk_class` is descriptive (the RBAC API shows it; nothing enforces it), so it
records the honest class rather than the catalogue's uniform 'low'.

IDEMPOTENT, and asserted against the database afterwards like 0022: a role key
that had been renamed would otherwise make every grant a silent no-op.
"""
from __future__ import annotations

from alembic import op

revision = "0038_coded_apps"
down_revision = "0037_developer_everywhere"
branch_labels = None
depends_on = None

#: key -> (description, risk_class)
NEW_ACTIONS = {
    "agentcore.view_coded_apps": ("See coded agents and apps: versions, logs and URLs", "low"),
    "agentcore.deploy_coded_apps": ("Deploy coded apps to dev and UAT, roll back, manage their secrets", "medium"),
    "agentcore.promote_coded_apps": ("Request a production release of a coded app", "high"),
}

_CODERS = ["root", "super_admin", "department_admin", "developer"]
GRANTS: dict[str, list[str]] = {
    "agentcore.view_coded_apps": _CODERS + ["business_user"],
    "agentcore.deploy_coded_apps": _CODERS,
    "agentcore.promote_coded_apps": _CODERS,
}


def upgrade() -> None:
    from sqlalchemy import text as sqltext
    conn = op.get_bind()

    for key, (description, risk) in NEW_ACTIONS.items():
        conn.execute(sqltext("""
            INSERT INTO platform_action_catalogue (key, plane, description, risk_class)
            VALUES (:k, 'agentcore', :d, :r)
            ON CONFLICT (key) DO NOTHING
        """), {"k": key, "d": description, "r": risk})

    for key, roles in GRANTS.items():
        for role in roles:
            conn.execute(sqltext("""
                INSERT INTO platform_role_actions (role_id, action_key, conditions)
                SELECT r.id, :k, '{}'::jsonb
                  FROM platform_roles r
                 WHERE r.app = 'agentcore' AND r.key = :role
                ON CONFLICT DO NOTHING
            """), {"k": key, "role": role})

    missing = []
    for key, roles in GRANTS.items():
        have = set(conn.execute(sqltext("""
            SELECT r.key FROM platform_role_actions a
              JOIN platform_roles r ON r.id = a.role_id
             WHERE r.app = 'agentcore' AND a.action_key = :k
        """), {"k": key}).scalars().all())
        missing += [f"{role}:{key}" for role in roles if role not in have]
    if missing:
        raise RuntimeError(f"{len(missing)} coded-app grant(s) did not land: {missing}. "
                           "Check platform_roles still has these app='agentcore' role keys.")


def downgrade() -> None:
    from sqlalchemy import text as sqltext
    conn = op.get_bind()
    keys = list(NEW_ACTIONS)
    conn.execute(sqltext("DELETE FROM platform_role_actions WHERE action_key = ANY(:keys)"), {"keys": keys})
    conn.execute(sqltext("DELETE FROM platform_action_catalogue WHERE key = ANY(:keys)"), {"keys": keys})
