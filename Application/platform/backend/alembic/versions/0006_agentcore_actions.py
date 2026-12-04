"""complete the AgentCore action catalogue — one catalogue, both products

THE GAP THIS CLOSES. `platform_action_catalogue` is the platform's single
vocabulary of actions for BOTH products -- it carries a `plane` column, and
`platform_roles` carries `app`, precisely so Helix does not need a parallel
set of permission tables. That is the whole reason those tables are shaped
this way.

But the AgentCore half was incomplete, measured against the live tables:

    agentcore_permission        61 keys      platform_action_catalogue   41
    agentcore_role_permission  206 grants    platform_role_actions      146
    agentcore_role               7 roles     platform_roles (agentcore)   6

So 21 keys, 60 grants and the `leader_executive` role were missing. Flipping
AUTHZ_SOURCE=control_plane against that would not have failed loudly -- it
would have silently REMOVED 60 permissions from live users, including
publish_release, hitl_approve, hitl_reject and move_uat_to_prod.

WHY IT DRIFTED, so it does not drift again. scripts/gen_seed.py builds the
seed by reading ONE AgentCore migration --
n2o3p4q5r6s7_seed_default_role_permissions_from_excel_matrix -- which carries
six roles and 41 permissions. Every AgentCore migration that added permissions
AFTER it (release management, packages, HITL, cost limits) was invisible to the
generator. The rows below are the difference, transcribed from the live tables.

THE VALUES ARE LITERAL, not a SELECT out of agentcore_*. This migration belongs
to the platform lineage and must produce the same catalogue whether or not
AgentCore has migrated yet -- deriving them would make the result depend on
which service booted first.

Revision ID: 0006_agentcore_actions
Revises: 0005_platform_releases


NOTE ADDED LATER: the environment switch this docstring refers to no longer
exists. Permissions come from the control plane unconditionally; the flag,
its three modes and the shadow comparison were deleted once both sources
were proved to give identical answers for every role. The text below is
kept as the record of why this migration was written.
"""

from __future__ import annotations

from alembic import op

revision = "0006_agentcore_actions"
down_revision = "0005_platform_releases"
branch_labels = None
depends_on = None

# (catalogue key, the AgentCore permission name it transcribes)
MISSING_ACTIONS = [
    ('agentcore.add_faq', 'add faq'),
    ('agentcore.delete_mcp', 'delete_mcp'),
    ('agentcore.delete_project', 'delete project'),
    ('agentcore.delete_vector_db_catalogue', 'delete vector db catalogue'),
    ('agentcore.edit_agents', 'edit agents'),
    ('agentcore.edit_mcp', 'edit_mcp'),
    ('agentcore.edit_projects_page', 'edit projects page'),
    ('agentcore.hitl_approve', 'hitl approve'),
    ('agentcore.hitl_reject', 'hitl reject'),
    ('agentcore.manage_cost_limits', 'manage cost limits'),
    ('agentcore.move_uat_to_prod', 'move uat to prod'),
    ('agentcore.publish_release', 'publish release'),
    ('agentcore.request_packages', 'request packages'),
    ('agentcore.tbd', 'TBD'),
    ('agentcore.view_agent_scheduler_page', 'view agent scheduler page'),
    ('agentcore.view_cost_limits', 'view cost limits'),
    ('agentcore.view_help_support_page', 'view help support page'),
    ('agentcore.view_hitl_approvals_page', 'view hitl approvals page'),
    ('agentcore.view_packages_page', 'view packages page'),
    ('agentcore.view_release_management_page', 'view release management page'),
    ('agentcore.view_settings_page', 'view settings page'),
]

# (platform_roles.key, action key)
MISSING_GRANTS = [
    ('business_user', 'agentcore.add_guardrails'),
    ('business_user', 'agentcore.move_uat_to_prod'),
    ('business_user', 'agentcore.request_packages'),
    ('business_user', 'agentcore.retire_guardrails'),
    ('business_user', 'agentcore.view_help_support_page'),
    ('business_user', 'agentcore.view_hitl_approvals_page'),
    ('business_user', 'agentcore.view_packages_page'),
    ('business_user', 'agentcore.view_release_management_page'),
    ('consumer', 'agentcore.view_dashboard'),
    ('department_admin', 'agentcore.add_faq'),
    ('department_admin', 'agentcore.delete_mcp'),
    ('department_admin', 'agentcore.delete_project'),
    ('department_admin', 'agentcore.delete_vector_db_catalogue'),
    ('department_admin', 'agentcore.edit_mcp'),
    ('department_admin', 'agentcore.edit_projects_page'),
    ('department_admin', 'agentcore.hitl_approve'),
    ('department_admin', 'agentcore.hitl_reject'),
    ('department_admin', 'agentcore.move_uat_to_prod'),
    ('department_admin', 'agentcore.request_packages'),
    ('department_admin', 'agentcore.view_help_support_page'),
    ('department_admin', 'agentcore.view_hitl_approvals_page'),
    ('department_admin', 'agentcore.view_packages_page'),
    ('department_admin', 'agentcore.view_release_management_page'),
    ('developer', 'agentcore.add_guardrails'),
    ('developer', 'agentcore.move_uat_to_prod'),
    ('developer', 'agentcore.request_packages'),
    ('developer', 'agentcore.retire_guardrails'),
    ('developer', 'agentcore.view_help_support_page'),
    ('developer', 'agentcore.view_hitl_approvals_page'),
    ('developer', 'agentcore.view_packages_page'),
    ('developer', 'agentcore.view_release_management_page'),
    ('leader_executive', 'agentcore.view_dashboard'),
    ('root', 'agentcore.add_faq'),
    ('root', 'agentcore.delete_mcp'),
    ('root', 'agentcore.delete_project'),
    ('root', 'agentcore.delete_vector_db_catalogue'),
    ('root', 'agentcore.edit_mcp'),
    ('root', 'agentcore.edit_projects_page'),
    ('root', 'agentcore.hitl_approve'),
    ('root', 'agentcore.hitl_reject'),
    ('root', 'agentcore.move_uat_to_prod'),
    ('root', 'agentcore.publish_release'),
    ('root', 'agentcore.view_help_support_page'),
    ('root', 'agentcore.view_hitl_approvals_page'),
    ('root', 'agentcore.view_packages_page'),
    ('root', 'agentcore.view_release_management_page'),
    ('super_admin', 'agentcore.add_faq'),
    ('super_admin', 'agentcore.delete_mcp'),
    ('super_admin', 'agentcore.delete_project'),
    ('super_admin', 'agentcore.delete_vector_db_catalogue'),
    ('super_admin', 'agentcore.edit_mcp'),
    ('super_admin', 'agentcore.edit_projects_page'),
    ('super_admin', 'agentcore.hitl_approve'),
    ('super_admin', 'agentcore.hitl_reject'),
    ('super_admin', 'agentcore.move_uat_to_prod'),
    ('super_admin', 'agentcore.request_packages'),
    ('super_admin', 'agentcore.view_help_support_page'),
    ('super_admin', 'agentcore.view_hitl_approvals_page'),
    ('super_admin', 'agentcore.view_packages_page'),
    ('super_admin', 'agentcore.view_release_management_page'),
]


# risk_class is 'low' for all 21, matching the 41 AgentCore keys already in the
# catalogue. That is a TRANSCRIPTION, not an assessment: agentcore_permission
# records no risk classification, so there is nothing here to carry across, and
# inventing one would put a security judgement into a migration where nobody
# would look for it. Several of these plainly are not low -- move_uat_to_prod,
# hitl_approve, hitl_reject, manage_cost_limits, publish_release -- and want a
# deliberate pass by whoever owns the risk model.


def upgrade() -> None:
    # leader_executive exists in agentcore_role and was never added here, so a
    # user holding it resolved to no actions at all.
    op.execute("""
        INSERT INTO platform_roles (app, key, display_name, min_scope_type,
                                    can_approve, is_read_only)
        VALUES ('agentcore', 'leader_executive', 'Leader / Executive',
                'org', false, true)
        ON CONFLICT DO NOTHING
    """)

    for key, source in MISSING_ACTIONS:
        op.execute(f"""
            INSERT INTO platform_action_catalogue
                   (key, plane, description, risk_class, catalogue_version)
            VALUES ({_q(key)}, 'agentcore',
                    {_q('AgentCore permission: ' + source)}, 'low', 1)
            ON CONFLICT (key) DO NOTHING
        """)

    for role, action in MISSING_GRANTS:
        op.execute(f"""
            INSERT INTO platform_role_actions (role_id, action_key)
            SELECT r.id, {_q(action)} FROM platform_roles r
             WHERE r.app = 'agentcore' AND r.key = {_q(role)}
            ON CONFLICT DO NOTHING
        """)


def _q(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def downgrade() -> None:
    for role, action in MISSING_GRANTS:
        op.execute(f"""
            DELETE FROM platform_role_actions
             WHERE action_key = {_q(action)}
               AND role_id IN (SELECT id FROM platform_roles
                                WHERE app='agentcore' AND key={_q(role)})
        """)
    for key, _source in MISSING_ACTIONS:
        op.execute(f"DELETE FROM platform_action_catalogue WHERE key = {_q(key)}")
    op.execute("DELETE FROM platform_roles "
               "WHERE app='agentcore' AND key='leader_executive'")
