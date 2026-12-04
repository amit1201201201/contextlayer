"""Which organisations and departments is this user in?

ONE FUNCTION, WHERE THERE WERE TEN COPIES. `_get_scope_memberships` was
defined verbatim in agent.py, connector_catalogue.py, guardrails_catalogue.py,
knowledge_bases.py, mcp_registry.py, metrics_dashboard.py, model_registry.py,
projects.py, semantic_search.py and vector_db_catalogue.py, and called from
eighty places. Five of the ten were byte-identical; the other five differed
only in whether they returned departments as a set of ids or as a list of
(org_id, department_id) pairs, and in whether the module had imported
`select` or `sm_select`.

WHY THAT MATTERED. This is the visibility query -- it decides which agents,
projects, files, models and dashboards a person can see. Ten copies is ten
places to fix a defect and nine to miss it. When the role registry moved to
the control plane, seven copies of the super-admin resolver each needed the
same `app = 'agentcore'` filter added; that is the same shape of accident
waiting to happen here, on a query that gates more.

BOTH RETURN SHAPES ARE KEPT, deliberately. Rewriting five callers to accept a
different shape would put a behaviour change in the same commit as a
deduplication, and the two would be impossible to bisect apart. `pairs=True`
gives the (org, department) tuples; the default gives the department ids.

WHERE THE ANSWER COMES FROM, and why it is still AgentCore's own tables:

The authoritative record of a membership is a row in
`platform_role_bindings` -- that is what an operator can see, revoke and
attest to, and migration mb1bindings01 projected every membership onto it.
AgentCore cannot read that table. `agentcore_app` has no grant on any
`platform_*` relation, asserted by tests/test_db_conditions.py, and
`platform_role_bindings` carries FORCE ROW LEVEL SECURITY whose policy calls
`app_current_org()` -- a function that RAISES when the tenant context is
unset, which it always is on an AgentCore connection.

So these two tables are a local READ MODEL of the bindings, not a second
truth: `api/users.py:_mirror_membership_as_binding` writes the binding
alongside every membership it creates. Collapsing ten readers into one is
what makes moving that source a single edit rather than eighty.
"""

from __future__ import annotations

from uuid import UUID

from sqlmodel import select

from agentcore.services.database.models.user_department_membership.model import (
    UserDepartmentMembership,
)
from agentcore.services.database.models.user_organization_membership.model import (
    UserOrganizationMembership,
)

#: An organisation membership counts when it is either. `accepted` is what the
#: invitation flow writes and `active` is what direct provisioning writes; a
#: query that checks only one silently hides half the estate's users.
ACTIVE_ORG_STATUSES = ("accepted", "active")

#: Departments have no invitation step, so there is only the one state.
ACTIVE_DEPT_STATUS = "active"


async def scope_memberships(session, user_id: UUID, *, pairs: bool = False):
    """The organisations and departments this user belongs to.

    Returns `(org_ids, department_ids)` by default, or
    `(org_ids, [(org_id, department_id), ...])` when `pairs=True`.

    The department list is NOT filtered to the organisations returned
    alongside it. That was true of all ten copies and it is deliberate: a
    department membership is its own grant, and dropping one because the
    matching organisation row is missing would hide a department from
    somebody who was explicitly placed in it.
    """
    org_rows = (await session.exec(
        select(UserOrganizationMembership.org_id).where(
            UserOrganizationMembership.user_id == user_id,
            UserOrganizationMembership.status.in_(list(ACTIVE_ORG_STATUSES)),
        )
    )).all()

    dept_stmt = select(
        UserDepartmentMembership.org_id, UserDepartmentMembership.department_id
    ).where(
        UserDepartmentMembership.user_id == user_id,
        UserDepartmentMembership.status == ACTIVE_DEPT_STATUS,
    )
    dept_rows = (await session.exec(dept_stmt)).all()

    # `.all()` yields bare scalars for a single-column select and Row tuples
    # otherwise, and which one you get has changed between SQLModel versions.
    # Every copy of this function carried the same defensive unwrap; it is
    # kept rather than tidied because the alternative is a TypeError that only
    # appears after a dependency bump.
    org_ids = {r if isinstance(r, UUID) else r[0] for r in org_rows}

    if pairs:
        return org_ids, [(row[0], row[1]) for row in dept_rows]
    return org_ids, {row[1] for row in dept_rows}
