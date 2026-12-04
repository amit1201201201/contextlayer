"""One super-admin resolver, reading the control plane. Not seven reading a copy.

    agentfabric/backend/.venv/Scripts/python -m pytest agentfabric/tests -q

`_resolve_super_admin_user_id` was duplicated verbatim in approvals.py,
control_panel.py, dashboard.py, orchestrator.py and publish.py, and again as
`_resolve_super_admin_approver` in mcp_registry.py and model_registry.py. All
seven joined `agentcore_user_organization_membership` to `agentcore_role` and
returned the first row.

They now delegate to `services/auth/super_admin.py`, which asks
`platform_role_bindings` instead. The properties below are the ones that go
wrong QUIETLY -- each returns a plausible id rather than an error, so an
approval lands on the wrong desk and nothing in a log says so.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

AGENTCORE = (Path(__file__).resolve().parents[1] / "backend" / "base" /
             "agentcore")
SHARED = AGENTCORE / "services" / "auth" / "super_admin.py"

DELEGATES = [
    "api/approvals.py",
    "api/control_panel.py",
    "api/dashboard.py",
    "api/mcp_registry.py",
    "api/model_registry.py",
    "api/orchestrator.py",
    "api/publish.py",
]


def _src(path: Path) -> str:
    # utf-8-sig: api/approvals.py carries a BOM and ast.parse rejects U+FEFF.
    return path.read_text(encoding="utf-8-sig")


@pytest.mark.parametrize("rel", DELEGATES)
def test_no_module_keeps_its_own_copy_of_the_query(rel: str) -> None:
    """The seven copies must stay collapsed.

    A reintroduced local join would look right and behave right in the estate
    it was written against -- which is exactly how seven copies happened.
    """
    src = _src(AGENTCORE / rel)
    assert "_shared_super_admin" in src, (
        f"{rel} no longer delegates to the shared super-admin resolver")
    assert "UserOrganizationMembership.status" not in src.split(
        "async def _resolve_super_admin")[-1].split("\nasync def ")[0], (
        f"{rel} has its own membership join in the super-admin resolver again")


def test_the_shared_resolver_filters_by_product() -> None:
    """`super_admin` exists under Helix too, and it is a different role.

    Without `app = 'agentcore'` the join matches both and the resolver returns
    whichever sorted first -- a Helix role holder routed an AgentCore approval.
    """
    src = _src(SHARED)
    assert "r.app = 'agentcore'" in src, (
        "the shared resolver no longer filters platform_roles by app; Helix's "
        "super_admin would match")


def test_the_shared_resolver_returns_an_agentcore_user() -> None:
    """A binding names a principal; every caller wants an agentcore_user.id.

    Callers pass the result to `session.get(User, ...)`, which answers None for
    a principal id -- an approval with no approver and no error explaining it.
    """
    src = _src(SHARED)
    assert "JOIN agentcore_user u" in src and "u.platform_person_id = p.person_id" in src, (
        "the shared resolver no longer translates the principal back to an "
        "AgentCore user")
    assert "SELECT u.id" in src, "the resolver returns something other than a user id"


def test_revoked_and_expired_grants_do_not_answer() -> None:
    """A revoked super admin must stop being one.

    This is the whole reason the answer moved to the control plane: a local
    membership row could not express revocation, so it kept answering.
    """
    src = _src(SHARED)
    assert "b.revoked_at IS NULL" in src, (
        "the resolver would return revoked grants")
    assert "b.valid_to IS NULL OR b.valid_to > now()" in src, (
        "the resolver would return expired grants")


def test_the_answer_is_deterministic() -> None:
    """Two admins must not mean two different answers on retry.

    The caller routes an approval to whoever comes back. An unstable order
    splits one queue across two people and neither sees all of it.
    """
    src = _src(SHARED)
    tail = src.split("ORDER BY")[-1]
    assert "b.valid_from" in tail and "p.id" in tail, (
        "the resolver's ORDER BY no longer breaks ties, so the same request "
        "can route to different people")
    assert "LIMIT 1" in src


def test_the_scope_is_the_organisation_not_a_department() -> None:
    """An org-level grant is what makes somebody the organisation's admin.

    Without the scope filter a department_admin binding at a workspace would
    be indistinguishable from an org-wide one.
    """
    src = _src(SHARED)
    assert "b.scope_type = 'org'" in src, (
        "the resolver no longer restricts to organisation-scoped bindings")


def test_membership_writes_reach_the_control_plane_through_the_view() -> None:
    """The mirror is gone, and its absence is the point.

    `_mirror_membership_as_binding` wrote the binding in Python beside every
    membership INSERT. It could never have worked in production: it wrote
    `platform_role_bindings` directly, and `agentcore_app` holds no privilege
    on that table at all -- it succeeded in development only because dev
    connects as `postgres`.

    Both membership tables are VIEWS now (mb2dropmemb01) with INSTEAD OF
    triggers that do the translation inside the database, in the caller's
    transaction, through SECURITY DEFINER functions carrying the privilege
    AgentCore does not have. So the write path is the plain INSERT again --
    and a second mirror in Python would now write the binding twice.
    """
    src = _src(AGENTCORE / "api" / "users.py")
    assert "_mirror_membership_as_binding" not in src, (
        "the Python-side mirror is back; the view's INSTEAD OF trigger already "
        "writes the binding, and it writes platform_role_bindings directly, "
        "which agentcore_app has no privilege to do")
    assert "UserOrganizationMembership(" in src and "UserDepartmentMembership(" in src, (
        "the membership writers no longer INSERT; the view's trigger is what "
        "turns that INSERT into a binding")


# ---------------------------------------------------------------------------
# The same duplication, one layer down. `_get_scope_memberships` was defined
# TEN times and called from eighty places -- and unlike the super-admin
# resolver, this one decides what a person can SEE: agents, projects, files,
# models, dashboards. Ten copies is nine places to miss a fix.

SCOPE_DELEGATES = [
    "api/agent.py",
    "api/connector_catalogue.py",
    "api/guardrails_catalogue.py",
    "api/knowledge_bases.py",
    "api/mcp_registry.py",
    "api/metrics_dashboard.py",
    "api/model_registry.py",
    "api/projects.py",
    "api/semantic_search.py",
    "api/vector_db_catalogue.py",
]


@pytest.mark.parametrize("rel", SCOPE_DELEGATES)
def test_no_module_keeps_its_own_visibility_query(rel: str) -> None:
    """A reintroduced local copy would work, and drift silently."""
    src = _src(AGENTCORE / rel)
    body = src.split("async def _get_scope_memberships", 1)
    assert len(body) == 2, f"{rel} no longer defines _get_scope_memberships"
    fn = body[1].split("\nasync def ", 1)[0].split("\ndef ", 1)[0]

    assert "scope_memberships" in fn, (
        f"{rel} no longer delegates to the shared visibility helper")
    assert "UserOrganizationMembership" not in fn, (
        f"{rel} has its own membership query back inside "
        f"_get_scope_memberships")
    assert "UserDepartmentMembership" not in fn, (
        f"{rel} has its own department query back inside "
        f"_get_scope_memberships")


def test_the_shared_helper_keeps_both_return_shapes() -> None:
    """Five callers want department ids, five want (org, department) pairs.

    Collapsing them onto one shape would be a behaviour change riding along in
    a deduplication, and the two would not be separable by bisect.
    """
    src = _src(AGENTCORE / "services" / "auth" / "scope_membership.py")
    assert "pairs: bool = False" in src, (
        "the shared helper no longer offers the pairs shape")
    assert "return org_ids, [(row[0], row[1]) for row in dept_rows]" in src
    assert "return org_ids, {row[1] for row in dept_rows}" in src


def test_both_org_membership_states_still_count() -> None:
    """`accepted` and `active` are both live.

    The invitation flow writes one and direct provisioning writes the other.
    A helper checking only `active` would hide every invited user at once --
    from ten call sites that previously each got this right.
    """
    src = _src(AGENTCORE / "services" / "auth" / "scope_membership.py")
    assert '("accepted", "active")' in src, (
        "the shared helper no longer counts both organisation membership "
        "states; invited users would vanish from every visibility query")
