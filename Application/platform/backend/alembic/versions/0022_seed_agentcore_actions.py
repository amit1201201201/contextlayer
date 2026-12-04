"""seed the AgentCore role/action matrix so AUTHZ_SOURCE=control_plane is safe

Revision ID: 0022_seed_agentcore_actions
Revises: 0021_tenancy_gaps
Create Date: 2026-08-13

THE GATE THIS OPENS. `AUTHZ_SOURCE` has three settings -- `legacy` (today),
`shadow` (ask both, serve AgentCore's, count disagreements) and
`control_plane`. Flipping to `control_plane` while the control plane's copy of
the matrix is short does not 403 anybody: only four distinct permission keys
are used as a `PermissionChecker` guard across all 47 guarded routes. The rest
of the matrix is consumed by the FRONTEND, so a short seed silently REMOVES
MENU ITEMS -- a failure mode that is harder to notice, not easier.

WHAT WAS MISSING, measured against `agentcore.services.auth.permissions`
with `PERMISSION_ALIASES` expanded (the control-plane side did not expand them,
so alias keys were never served):

    role                 AgentCore   control plane   missing
    root                        67              55        18
    super_admin                 66              49        18
    department_admin            66              49        18
    developer                   38              30         9
    business_user               38              30         9
    consumer                     6               7         1
    leader_executive             1               1         0
                                                    --------
                                                          73

73 role-action rows, of which 17 name actions the catalogue did not carry at
all. `TBD` -- a permission literally named that in AgentCore's root set -- is
deliberately NOT seeded.

WHAT IS DELIBERATELY LEFT ALONE. The control plane grants MORE than AgentCore
in six places, and this revision does not remove them, because taking a
permission away is a product decision and not a reconciliation:

    root      prod_publish_approval_required / _not_required,
              view_approval_page, view_hitl_approvals_page
    consumer  view_knowledge_base, add_new_knowledge

Under `control_plane` those roles GAIN those keys. That is the one behaviour
change a reader of this migration needs to know about.

IDEMPOTENT. Every insert is ON CONFLICT DO NOTHING, so re-running is a no-op
and a partially-seeded database converges.


NOTE ADDED LATER: the environment switch this docstring refers to no longer
exists. Permissions come from the control plane unconditionally; the flag,
its three modes and the shadow comparison were deleted once both sources
were proved to give identical answers for every role. The text below is
kept as the record of why this migration was written.
"""
from __future__ import annotations

from alembic import op

revision = "0022_seed_agentcore_actions"
down_revision = "0021_tenancy_gaps"
branch_labels = None
depends_on = None

#: Actions the catalogue did not carry.
#:
#: `plane` is 'agentcore' -- the column names the PRODUCT, and the only two
#: values in use are 'agentcore' and 'helix'. `risk_class` is 'low' and the
#: column carries a CHECK admitting low|medium|high|dual_control; every one of
#: these is a view or an ordinary edit, and the genuinely risky keys
#: (approvals, promotion) were already in the catalogue at their own class.
NEW_ACTIONS = [
    'agentcore.add_guardrail',
    'agentcore.approve_reject_page',
    'agentcore.connector_page',
    'agentcore.delete_guardrails',
    'agentcore.delete_mcp_registry',
    'agentcore.delete_mcp_server',
    'agentcore.delete_model',
    'agentcore.edit_mcp_registry',
    'agentcore.edit_mcp_server',
    'agentcore.edit_model',
    'agentcore.edit_project',
    'agentcore.retire_guardrail',
    'agentcore.retire_vector_db',
    'agentcore.view_connector_page',
    'agentcore.view_connectors_page',
    'agentcore.view_project_page',
    'agentcore.view_registry_agent',
]

#: role key -> the action keys it was missing, alias-expanded.
GRANTS: dict[str, list[str]] = {
    'business_user': [
        'agentcore.add_guardrail',
        'agentcore.connector_page',
        'agentcore.delete_guardrails',
        'agentcore.retire_guardrail',
        'agentcore.view_agent_scheduler_page',
        'agentcore.view_connector_page',
        'agentcore.view_connectors_page',
        'agentcore.view_project_page',
        'agentcore.view_registry_agent',
    ],
    'consumer': [
        'agentcore.view_registry_agent',
    ],
    'department_admin': [
        'agentcore.add_guardrail',
        'agentcore.approve_reject_page',
        'agentcore.connector_page',
        'agentcore.delete_guardrails',
        'agentcore.delete_mcp_registry',
        'agentcore.delete_mcp_server',
        'agentcore.delete_model',
        'agentcore.edit_mcp_registry',
        'agentcore.edit_mcp_server',
        'agentcore.edit_model',
        'agentcore.edit_project',
        'agentcore.retire_guardrail',
        'agentcore.retire_vector_db',
        'agentcore.view_agent_scheduler_page',
        'agentcore.view_connector_page',
        'agentcore.view_connectors_page',
        'agentcore.view_project_page',
        'agentcore.view_registry_agent',
    ],
    'developer': [
        'agentcore.add_guardrail',
        'agentcore.connector_page',
        'agentcore.delete_guardrails',
        'agentcore.retire_guardrail',
        'agentcore.view_agent_scheduler_page',
        'agentcore.view_connector_page',
        'agentcore.view_connectors_page',
        'agentcore.view_project_page',
        'agentcore.view_registry_agent',
    ],
    'root': [
        'agentcore.add_guardrail',
        'agentcore.approve_reject_page',
        'agentcore.connector_page',
        'agentcore.delete_guardrails',
        'agentcore.delete_mcp_registry',
        'agentcore.delete_mcp_server',
        'agentcore.delete_model',
        'agentcore.edit_mcp_registry',
        'agentcore.edit_mcp_server',
        'agentcore.edit_model',
        'agentcore.edit_project',
        'agentcore.retire_guardrail',
        'agentcore.retire_vector_db',
        'agentcore.view_agent_scheduler_page',
        'agentcore.view_connector_page',
        'agentcore.view_connectors_page',
        'agentcore.view_project_page',
        'agentcore.view_registry_agent',
    ],
    'super_admin': [
        'agentcore.add_guardrail',
        'agentcore.approve_reject_page',
        'agentcore.connector_page',
        'agentcore.delete_guardrails',
        'agentcore.delete_mcp_registry',
        'agentcore.delete_mcp_server',
        'agentcore.delete_model',
        'agentcore.edit_mcp_registry',
        'agentcore.edit_mcp_server',
        'agentcore.edit_model',
        'agentcore.edit_project',
        'agentcore.retire_guardrail',
        'agentcore.retire_vector_db',
        'agentcore.view_agent_scheduler_page',
        'agentcore.view_connector_page',
        'agentcore.view_connectors_page',
        'agentcore.view_project_page',
        'agentcore.view_registry_agent',
    ],
}


def upgrade() -> None:
    from sqlalchemy import text as sqltext
    conn = op.get_bind()

    for key in NEW_ACTIONS:
        conn.execute(sqltext("""
            INSERT INTO platform_action_catalogue (key, plane, description, risk_class)
            VALUES (:k, 'agentcore', :d, 'low')
            ON CONFLICT (key) DO NOTHING
        """), {"k": key, "d": f"AgentCore permission {key.split('.', 1)[1]}"})

    added = 0
    for role, keys in GRANTS.items():
        for key in keys:
            r = conn.execute(sqltext("""
                INSERT INTO platform_role_actions (role_id, action_key, conditions)
                SELECT r.id, :k, '{}'::jsonb
                  FROM platform_roles r
                 WHERE r.app = 'agentcore' AND r.key = :role
                ON CONFLICT DO NOTHING
            """), {"k": key, "role": role})
            added += r.rowcount or 0
    print(f"seed: {len(NEW_ACTIONS)} action(s), {added} role-action row(s)")

    _assert_no_gap(conn)


def _assert_no_gap(conn) -> None:
    """Every key this revision names must now be granted.

    Asserted against the database rather than trusted from the inserts above:
    a role whose `key` had been renamed would make every insert a silent
    no-op -- the `SELECT ... WHERE r.key = :role` simply matches nothing --
    and the migration would report success having granted nothing at all.
    """
    from sqlalchemy import text as sqltext

    missing = []
    for role, keys in GRANTS.items():
        have = set(conn.execute(sqltext("""
            SELECT a.action_key FROM platform_roles r
              JOIN platform_role_actions a ON a.role_id = r.id
             WHERE r.app = 'agentcore' AND r.key = :role
        """), {"role": role}).scalars().all())
        missing += [f"{role}:{k}" for k in keys if k not in have]
    if missing:
        raise RuntimeError(
            f"{len(missing)} grant(s) did not land: {missing[:8]}... "
            f"AUTHZ_SOURCE=control_plane would silently remove these from the "
            f"UI. Check that platform_roles still carries the app='agentcore' "
            f"rows this revision names."
        )


def downgrade() -> None:
    from sqlalchemy import text as sqltext
    conn = op.get_bind()
    for role, keys in GRANTS.items():
        conn.execute(sqltext("""
            DELETE FROM platform_role_actions a
             USING platform_roles r
             WHERE a.role_id = r.id AND r.app = 'agentcore'
               AND r.key = :role AND a.action_key = ANY(:keys)
        """), {"role": role, "keys": keys})
    conn.execute(sqltext(
        "DELETE FROM platform_action_catalogue WHERE key = ANY(:keys)"),
        {"keys": NEW_ACTIONS})
