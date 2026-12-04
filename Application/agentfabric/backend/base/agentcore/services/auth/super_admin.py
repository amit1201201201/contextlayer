"""Who is the super admin of this organisation?

ONE FUNCTION, WHERE THERE WERE SEVEN COPIES. `_resolve_super_admin_user_id`
existed verbatim in approvals.py, control_panel.py, dashboard.py,
orchestrator.py and publish.py, and again as `_resolve_super_admin_approver` in
mcp_registry.py and model_registry.py. Every copy ran the same three-table join
and every copy ended `rows[0].id if rows else None`.

Seven copies of an authorisation query is seven places to fix a defect and six
places to miss it. That is not hypothetical here: when `Role` was repointed at
`platform_roles`, all seven needed the same `app = 'agentcore'` filter, because
`super_admin` exists under Helix too and an unfiltered join would have routed
approvals to whoever sorted first.

WHAT THIS ANSWERS, AND WHAT IT DOES NOT. "Who may approve on behalf of this
organisation" -- a single person, deterministically the same one each time.
It is NOT "list the organisation's members", which is what the membership
tables are still for and what the 106 remaining query sites ask.

THE ANSWER COMES FROM THE CONTROL PLANE, as a binding. `platform_role_bindings`
is where an authorisation fact belongs: an operator can see it, revoke it, and
attest to it, none of which was true of a row in an AgentCore table. The
membership tables still exist and are still written -- `_ensure_org_membership`
mirrors each one into a binding -- but they are no longer what this question is
asked of.

DETERMINISM MATTERS MORE THAN IT LOOKS. The caller routes an approval to
whoever comes back; if two people hold the role and the order is unstable, the
same request routes to different people on retry and neither sees the whole
queue. Ordered by the grant's `valid_from`, then by principal id to break a
tie, so the answer is stable even when two grants share a timestamp.
"""

from __future__ import annotations

from uuid import UUID

from loguru import logger
from sqlalchemy import text as _sqltext

# The role key is a constant rather than a parameter because there is exactly
# one super-admin role and callers that pass a role name eventually pass the
# wrong one. `department_admin` has its own resolver in dept_admin.py, for the
# same reason and with the same shape.
_SUPER_ADMIN = "super_admin"

_QUERY = _sqltext("""
    SELECT u.id
      FROM platform_role_bindings b
      -- The role is a FOREIGN KEY on the binding; `app` and `key` live on
      -- platform_roles. `app = 'agentcore'` is load-bearing: Helix has a
      -- super_admin too, and it is a different role held by different people.
      JOIN platform_roles r
        ON r.id = b.role_id
       AND r.app = 'agentcore'
       AND r.key = :role
      JOIN platform_principals p
        ON p.id = b.subject_id
       AND p.status = 'active'
      -- BACK TO AN AGENTCORE USER. A binding names a PRINCIPAL; every caller
      -- treats this return value as an `agentcore_user.id` and hands it to
      -- `session.get(User, ...)`. The person is the only stable link between
      -- the two products' identity tables.
      JOIN agentcore_user u
        ON u.platform_person_id = p.person_id
       AND u.deleted_at IS NULL    -- the live account, never one deleted at a removal
     WHERE b.org_id = :org
       AND b.scope_type = 'org'
       AND b.revoked_at IS NULL
       AND (b.valid_to IS NULL OR b.valid_to > now())
       AND (CAST(:exclude AS uuid) IS NULL OR u.id <> CAST(:exclude AS uuid))
     ORDER BY b.valid_from, p.id
     LIMIT 1
""")


async def resolve_super_admin_user_id(
    session, org_id: UUID | None, exclude_user_id: UUID | None = None,
) -> UUID | None:
    """The organisation's super admin, as an `agentcore_user.id`.

    `exclude_user_id` keeps a requester from being handed their own approval,
    which is why it is a parameter and not the caller's job to filter after the
    fact: excluding afterwards can leave None where a second admin existed.

    Returns None when nobody is bound. That is a real state -- an organisation
    mid-handover, or one whose backfill has not run -- and the callers turn it
    into a refusal a person can act on rather than a 500.
    """
    if not org_id:
        return None

    row = (await session.execute(_QUERY, {
        "role": _SUPER_ADMIN,
        "org": str(org_id),
        "exclude": str(exclude_user_id) if exclude_user_id else None,
    })).scalar()

    if row is None:
        logger.info(
            "No agentcore.super_admin is bound at org scope for {}. Anything "
            "that needs an approver there will refuse until one is granted.",
            org_id)
    return row
