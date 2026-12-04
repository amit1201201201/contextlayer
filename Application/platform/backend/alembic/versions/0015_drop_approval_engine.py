"""drop the platform approval engine — approvals live in the products

REMOVED ON REQUEST, and this docstring records what went with them so the
decision is findable rather than archaeological.

    platform_approval_requests      78 rows   all written by tests
    platform_approval_decisions     39 rows   all written by tests
    platform_approval_policies       0 rows   never written by anything
    platform_approval_escalations    0 rows   never written by anything
    platform_policy_floors          22 rows   seeded governance minimums

NOTHING IN EITHER PRODUCT CALLED IT. The only caller outside the control plane
and its own tests was the operator console's dashboard, and the 78 requests
came from tests/test_identity_approvals.py, which created two on every run and
cleaned up none.

WHAT IS LOST, stated plainly. `platform_policy_floors` held 22 minimums a
product could not lower -- `maker_ne_checker` on twelve actions, and
`min_approvals = 2` on `agentcore.prod_publish_approval_required` and
`agentcore.retire_guardrails`. They covered BOTH products:

    agentcore.add_new_model, agentcore.share_agent, agentcore.add_connector,
    agentcore.retire_model, agentcore.retire_mcp, helix.access.recertify, ...

AgentCore's own approval tables carry no floors, no maker-not-checker rule, no
SLA and no escalation, so after this migration those 22 rules are enforced by
nothing. Approvals become whatever each product implements for itself, which
is the arrangement that was asked for.

They were not enforcing anything today either: `decide()` took `approver_id`
from the request body, so any authenticated caller could record a decision as
any approver -- maker-not-checker was already bypassable by naming somebody
else. Removing an unenforced rule is honest; leaving it in place while it
cannot be relied on is not.

Revision ID: 0015_drop_approval_engine
Revises: 0014_model_registry_cutover
"""

from __future__ import annotations

from alembic import op

revision = "0015_drop_approval_engine"
down_revision = "0014_model_registry_cutover"
branch_labels = None
depends_on = None

# Children before parents: decisions and escalations both reference requests.
TABLES = [
    "platform_approval_decisions",
    "platform_approval_escalations",
    "platform_approval_policies",
    "platform_approval_requests",
    "platform_policy_floors",
]


def upgrade() -> None:
    # platform_count_scoped() counts open approvals; the function is replaced
    # BEFORE the table goes, or the dashboard's next call fails on a missing
    # relation rather than on anything a reader could act upon.
    op.execute("DROP FUNCTION IF EXISTS platform_count_scoped()")
    op.execute("""
        CREATE OR REPLACE FUNCTION platform_count_scoped()
        RETURNS TABLE (
            scope_units      bigint,
            scope_agentcore  bigint,
            scope_helix      bigint,
            role_bindings    bigint,
            active_sessions  bigint
        )
        LANGUAGE sql
        STABLE
        SECURITY DEFINER
        SET search_path = public
        AS $$
            SELECT
              (SELECT COUNT(*) FROM platform_org_units WHERE archived_at IS NULL),
              (SELECT COUNT(*) FROM platform_org_units u
                 JOIN platform_organizations o ON o.id = u.org_id
                WHERE u.archived_at IS NULL AND 'agentcore' = ANY(o.products)),
              (SELECT COUNT(*) FROM platform_org_units u
                 JOIN platform_organizations o ON o.id = u.org_id
                WHERE u.archived_at IS NULL AND 'helix' = ANY(o.products)),
              (SELECT COUNT(*) FROM platform_role_bindings
                WHERE revoked_at IS NULL
                  AND (valid_to IS NULL OR valid_to > now())),
              (SELECT COUNT(*) FROM platform_sessions
                WHERE revoked_at IS NULL AND expires_at > now())
        $$
    """)
    op.execute("REVOKE ALL ON FUNCTION platform_count_scoped() FROM PUBLIC")
    for role in ("platform_app_rw", "platform_app_ro", "platform_app_secrets"):
        op.execute(f'GRANT EXECUTE ON FUNCTION platform_count_scoped() TO "{role}"')

    # platform_role_bindings.approval_request_id pointed at the request table.
    # The column is KEPT and only its constraint dropped: it records which
    # approval produced a live binding, and deleting that would rewrite history
    # for bindings granted before this ran.
    op.execute("ALTER TABLE platform_role_bindings "
               "DROP CONSTRAINT IF EXISTS "
               "fk_platform_role_bindings_approval_request_id")

    for table in TABLES:
        op.execute(f"DROP TABLE IF EXISTS {table} CASCADE")


def downgrade() -> None:
    msg = ("0015 removes the approval engine and its 22 seeded policy floors. "
           "The tables could be recreated empty, but the floors were data and "
           "restoring them would claim rules nobody re-approved. Revert the "
           "commit instead.")
    raise NotImplementedError(msg)
