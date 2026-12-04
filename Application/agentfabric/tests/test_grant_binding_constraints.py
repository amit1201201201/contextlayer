"""The grant path, executed. Not inspected -- executed.

    agentfabric/backend/.venv/Scripts/python -m pytest agentfabric/tests -q

WHY THIS FILE EXISTS. `grant_role_binding` (then `grant_department_admin`)
shipped with FOUR literals the database rejects:

    kind         = 'direct'      -- CHECK allows binding|delegation|elevation
    subject_type = 'principal'   -- CHECK allows user|service_account
    source       = 'product'     -- CHECK allows manual|scim|temporary|
                                    recert|break_glass
    scope_id     never passed    -- rb_scoped_kinds_name_a_scope requires it
                                    whenever scope_type is not 'org'

It would have raised on EVERY call. Nothing noticed, because the function had
never run: there was not one AgentCore binding in any estate, so the only code
that could have surfaced the defect was code nobody had exercised.

A SOURCE-LEVEL TEST CANNOT CATCH THIS. Asserting that `kind='binding'` appears
in the file proves the literal is spelled the way the test's author expected,
which is the same belief that produced 'direct'. Only the database knows what
it accepts. So these tests run the statement and let PostgreSQL judge it, then
roll back.

They skip loudly without a database rather than failing -- see
`requires_database` in conftest.py.
"""

from __future__ import annotations

import pytest
from conftest import requires_database, run_async

# NOT a module-level `pytestmark`: the last two tests in this file are
# source-level and need no database, and gating them behind one would let the
# route-guard defect back in silently on any machine without Postgres. The
# marker is applied per test instead.


async def _fixtures(session):
    """Live ids to grant against, or None if the estate has none."""
    from sqlalchemy import text

    org = (await session.execute(text(
        "SELECT org_id FROM platform_org_units WHERE scope_path IS NOT NULL"
        " ORDER BY scope_path LIMIT 1"))).scalar()
    unit = (await session.execute(text(
        "SELECT id, scope_path::text FROM platform_org_units"
        " WHERE org_id = :o AND scope_path IS NOT NULL"
        " ORDER BY scope_path LIMIT 1"), {"o": str(org)})).first()
    role = (await session.execute(text(
        "SELECT id FROM platform_roles WHERE app = 'agentcore' LIMIT 1"))).scalar()
    actor = (await session.execute(text(
        "SELECT id, platform_person_id FROM agentcore_user"
        " WHERE platform_person_id IS NOT NULL LIMIT 1"))).first()
    if not (org and unit and role and actor):
        pytest.skip("the estate has no org unit, agentcore role, or linked user")
    return org, unit, role, actor


@requires_database
def test_a_workspace_grant_is_accepted_by_every_check_constraint():
    """The whole point. If any literal is wrong, PostgreSQL says so here."""
    from sqlalchemy import text

    from agentcore.services.auth.dept_admin import grant_role_binding
    from agentcore.services.deps import session_scope

    async def go():
        async with session_scope() as s:
            try:
                org, unit, role, actor = await _fixtures(s)
                await grant_role_binding(
                    s, org_id=org, role_id=role, scope_type="workspace",
                    scope_id=unit[0], scope_path=unit[1],
                    person_id=actor[1], actor_id=actor[0],
                    email="constraint-test@example.invalid",
                    display_name="Constraint Test",
                    reason="pytest: constraint execution")
                await s.flush()

                row = (await s.execute(text(
                    "SELECT kind, subject_type, source, scope_type,"
                    "       scope_id IS NOT NULL, granted_by IS NOT NULL"
                    "  FROM platform_role_bindings"
                    " WHERE grant_reason = 'pytest: constraint execution'"))).first()
                assert row is not None, "the grant wrote no binding"
                kind, subject_type, source, scope_type, has_scope, has_grantor = row
                assert kind == "binding", kind
                assert subject_type == "user", subject_type
                assert source == "manual", source
                assert scope_type == "workspace", scope_type
                assert has_scope, "a workspace binding must name scope_id"
                assert has_grantor, "a binding must name granted_by"
            finally:
                # NOTHING PERSISTS. This runs against a real estate; a test that
                # leaves a live authorisation grant behind has granted somebody
                # something.
                await s.rollback()

    run_async(go())


@requires_database
def test_granting_twice_does_not_stack():
    """Re-adding a member, or re-running the backfill, must not duplicate.

    Two live bindings for one (subject, role, scope) is two things to revoke
    and one that gets missed.
    """
    from sqlalchemy import text

    from agentcore.services.auth.dept_admin import grant_role_binding
    from agentcore.services.deps import session_scope

    async def go():
        async with session_scope() as s:
            try:
                org, unit, role, actor = await _fixtures(s)
                kw = dict(org_id=org, role_id=role, scope_type="workspace",
                          scope_id=unit[0], scope_path=unit[1],
                          person_id=actor[1], actor_id=actor[0],
                          email="constraint-test@example.invalid",
                          reason="pytest: idempotency")
                await grant_role_binding(s, **kw)
                await s.flush()
                await grant_role_binding(s, **kw)
                await s.flush()

                n = (await s.execute(text(
                    "SELECT count(*) FROM platform_role_bindings"
                    " WHERE grant_reason = 'pytest: idempotency'"))).scalar()
                assert n == 1, f"granting twice wrote {n} bindings"
            finally:
                await s.rollback()

    run_async(go())


@requires_database
def test_a_non_org_scope_without_an_id_is_refused_before_the_database():
    """`rb_scoped_kinds_name_a_scope` again, caught at the call instead.

    The constraint would reject it either way; a ValueError names the argument
    that is wrong, where the database names a constraint the caller has to go
    and look up.
    """
    from agentcore.services.auth.dept_admin import grant_role_binding
    from agentcore.services.deps import session_scope

    async def go():
        async with session_scope() as s:
            try:
                org, unit, role, actor = await _fixtures(s)
                with pytest.raises(ValueError, match="scope_id"):
                    await grant_role_binding(
                        s, org_id=org, role_id=role, scope_type="workspace",
                        scope_id=None, scope_path=unit[1],
                        person_id=actor[1], actor_id=actor[0])
            finally:
                await s.rollback()

    run_async(go())


@requires_database
def test_a_grant_with_no_actor_is_refused():
    """`granted_by` is NOT NULL on a binding: a grant nobody made cannot be
    asked about later, which is most of what a binding is for."""
    from agentcore.services.auth.dept_admin import grant_role_binding
    from agentcore.services.deps import session_scope

    async def go():
        async with session_scope() as s:
            try:
                org, unit, role, actor = await _fixtures(s)
                with pytest.raises(ValueError, match="actor"):
                    await grant_role_binding(
                        s, org_id=org, role_id=role, scope_type="workspace",
                        scope_id=unit[0], scope_path=unit[1],
                        person_id=actor[1], actor_id=None)
            finally:
                await s.rollback()

    run_async(go())


@requires_database
def test_the_resolved_admin_is_a_row_agentcore_can_actually_fetch():
    """Defect 3, as the caller experiences it.

    `resolve()` returned the binding's `subject_id` -- a PRINCIPAL. Every
    caller hands that to `session.get(User, ...)`, which answers None for a
    principal id, so the approval showed no approver and nothing said why.
    Asserting "not None" would not have caught it either; the value was always
    a plausible uuid. What has to hold is that it FETCHES.
    """
    from sqlalchemy import text

    from agentcore.services.auth.super_admin import resolve_super_admin_user_id
    from agentcore.services.database.models.user.model import User
    from agentcore.services.deps import session_scope

    async def go():
        async with session_scope() as s:
            org = (await s.execute(text("""
                SELECT b.org_id FROM platform_role_bindings b
                  JOIN platform_roles r ON r.id = b.role_id
                 WHERE r.app = 'agentcore' AND r.key = 'super_admin'
                   AND b.scope_type = 'org' AND b.revoked_at IS NULL
                 LIMIT 1"""))).scalar()
            if org is None:
                pytest.skip("no agentcore super_admin is bound at org scope")

            resolved = await resolve_super_admin_user_id(s, org)
            assert resolved is not None, (
                "a super admin is bound but the resolver found nobody")
            assert await s.get(User, resolved) is not None, (
                "the resolver returned an id that is not an agentcore_user -- "
                "a principal id would look exactly like this")

    run_async(go())


# ---------------------------------------------------------------------------
# Defect 2 is a defect of OMISSION -- a missing header on one side, the wrong
# dependency on the other -- so it is exactly the shape a source-level check
# does catch, and it needs no database. These two run always.

def test_the_bindings_route_accepts_a_service_caller():
    """AgentCore is a SERVICE and has no operator session to present.

    `/orgs/{id}/bindings` was guarded by `require_operator`, so every call from
    AgentCore returned 401. `resolve()` turned that into None, and None is
    indistinguishable from "this department has no admin" -- the department
    cutover looked like it worked while answering "nobody" for everyone.
    """
    from pathlib import Path

    tenancy = (Path(__file__).resolve().parents[2] / "platform" / "backend" /
               "app" / "api" / "tenancy.py")
    if not tenancy.exists():                       # pragma: no cover
        pytest.skip("the platform backend is not in this checkout")

    src = tenancy.read_text(encoding="utf-8-sig")
    body = src.split("async def bindings_at_scope", 1)
    assert len(body) == 2, "bindings_at_scope is gone from tenancy.py"
    signature = body[1].split(")", 1)[0] + ")"
    assert "require_service_or_operator" in signature, (
        "the bindings route is human-guarded again; AgentCore cannot call it")


def test_agentcore_sends_a_service_key_when_asking_who_is_bound():
    """The other half. The route may accept a key that is never sent."""
    from pathlib import Path

    dept_admin = (Path(__file__).resolve().parents[1] / "backend" / "base" /
                  "agentcore" / "services" / "auth" / "dept_admin.py")
    src = dept_admin.read_text(encoding="utf-8-sig")
    call = src.split("async def control_plane_department_admin", 1)[1]
    call = call.split("\nasync def ", 1)[0]
    assert "X-Service-Key" in call, (
        "the binding lookup sends no credential, so it will 401 and every "
        "department will resolve to no admin")
    assert "headers=headers" in call, (
        "the header dict is built but not passed to the request")
