"""The membership tables are views now. These are the properties that matter.

    agentfabric/backend/.venv/Scripts/python -m pytest agentfabric/tests -q

`agentcore_user_organization_membership` and
`agentcore_user_department_membership` are VIEWS over
`platform_role_bindings` (mb2dropmemb01), with INSTEAD OF triggers that
translate writes. Eighty read sites and eleven write sites were left
untouched; what changed is what they are sitting on.

EVERYTHING HERE HAS TO RUN AGAINST A DATABASE. The translation lives in
PL/pgSQL, so a source-level assertion could only check that some SQL was
written, not that PostgreSQL accepts it or that it does the right thing --
which is the same mistake that let four wrong CHECK-constraint literals ship
in a function nobody had ever executed.

Every test rolls back. They run against a real estate and a test that leaves a
live role binding behind has granted somebody something.
"""

from __future__ import annotations

import pytest
from conftest import requires_database, run_async

pytestmark = requires_database


async def _fixtures(session):
    from sqlalchemy import text

    row = (await session.execute(text("""
        SELECT u.id AS user_id, ou.id AS dept_id, ou.org_id,
               (SELECT id FROM platform_roles
                 WHERE app = 'agentcore' AND key = 'developer') AS role_id
          FROM agentcore_user u
          JOIN platform_org_units ou ON ou.kind = 'workspace'
                                    AND ou.scope_path IS NOT NULL
         WHERE u.platform_person_id IS NOT NULL AND u.deleted_at IS NULL
         LIMIT 1"""))).mappings().first()
    if not row or not row["role_id"]:
        pytest.skip("the estate has no linked user, workspace, or agentcore role")
    return row


def test_both_membership_relations_are_views_not_tables():
    """If either is a table again, there are two copies of the truth again."""
    from sqlalchemy import text

    from agentcore.services.deps import session_scope

    async def go():
        async with session_scope() as s:
            for name in ("agentcore_user_organization_membership",
                         "agentcore_user_department_membership"):
                kind = (await s.execute(text(
                    "SELECT relkind FROM pg_class WHERE relname = :n"),
                    {"n": name})).scalar()
                assert kind == "v", (
                    f"{name} is relkind {kind!r}, not a view -- the control "
                    f"plane is no longer the only copy of who belongs where")

    run_async(go())


def test_a_revoked_binding_disappears_from_agentcores_view():
    """THE HOLE THIS CLOSED, asserted where it can reopen.

    `revoke_binding` is a soft revoke: it sets `revoked_at`, and every
    control-plane read filters on it. Nothing propagated that to the old
    membership TABLES, so an operator could revoke somebody in the console, be
    told it worked, and AgentFabric would go on showing that person every
    agent, project and dashboard indefinitely.
    """
    from sqlalchemy import text

    from agentcore.services.deps import session_scope

    async def go():
        async with session_scope() as s:
            try:
                row = (await s.execute(text("""
                    SELECT b.id AS binding_id, u.id AS user_id
                      FROM platform_role_bindings b
                      JOIN platform_roles r ON r.id = b.role_id
                                           AND r.app = 'agentcore'
                      JOIN platform_principals p ON p.id = b.subject_id
                      JOIN agentcore_user u ON u.platform_person_id = p.person_id
                     WHERE b.scope_type = 'org' AND b.revoked_at IS NULL
                     LIMIT 1"""))).mappings().first()
                if row is None:
                    pytest.skip("no live organisation binding to revoke")

                before = (await s.execute(text(
                    "SELECT count(*) FROM agentcore_user_organization_membership"
                    " WHERE user_id = :u AND status = 'active'"),
                    {"u": row["user_id"]})).scalar()
                assert before >= 1, "the fixture user is not visible to start with"

                await s.execute(text(
                    "UPDATE platform_role_bindings SET revoked_at = now()"
                    " WHERE id = :i"), {"i": row["binding_id"]})

                after = (await s.execute(text(
                    "SELECT count(*) FROM agentcore_user_organization_membership"
                    " WHERE user_id = :u AND status = 'active'"),
                    {"u": row["user_id"]})).scalar()
                assert after == before - 1, (
                    "revoking the binding did not remove the membership from "
                    "AgentCore's view -- the access survives the revocation")
            finally:
                await s.rollback()

    run_async(go())


def test_insert_through_the_view_creates_a_binding():
    """The eleven write sites still write; what they write is a binding now."""
    from sqlalchemy import text

    from agentcore.services.deps import session_scope

    async def go():
        async with session_scope() as s:
            try:
                f = await _fixtures(s)
                before = (await s.execute(text(
                    "SELECT count(*) FROM platform_role_bindings"))).scalar()

                await s.execute(text("""
                    INSERT INTO agentcore_user_department_membership
                           (id, user_id, org_id, department_id, status,
                            role_id, assigned_by, assigned_at, created_at,
                            updated_at)
                    VALUES (gen_random_uuid(), :u, :o, :d, 'active', :r, :u,
                            now(), now(), now())
                """), {"u": f["user_id"], "o": f["org_id"],
                       "d": f["dept_id"], "r": f["role_id"]})

                after = (await s.execute(text(
                    "SELECT count(*) FROM platform_role_bindings"))).scalar()
                assert after == before + 1, (
                    "an INSERT through the view wrote no binding")

                seen = (await s.execute(text(
                    "SELECT status FROM agentcore_user_department_membership"
                    " WHERE user_id = :u AND department_id = :d"
                    " AND role_id = :r"),
                    {"u": f["user_id"], "d": f["dept_id"],
                     "r": f["role_id"]})).scalar()
                assert seen == "active", (
                    f"the row is not readable back through the view: {seen!r}")
            finally:
                await s.rollback()

    run_async(go())


def test_deactivating_through_the_view_revokes_the_binding():
    """Soft delete and the department move both express removal as a status."""
    from sqlalchemy import text

    from agentcore.services.deps import session_scope

    async def go():
        async with session_scope() as s:
            try:
                f = await _fixtures(s)
                await s.execute(text("""
                    INSERT INTO agentcore_user_department_membership
                           (id, user_id, org_id, department_id, status,
                            role_id, assigned_by, assigned_at, created_at,
                            updated_at)
                    VALUES (gen_random_uuid(), :u, :o, :d, 'active', :r, :u,
                            now(), now(), now())
                """), {"u": f["user_id"], "o": f["org_id"],
                       "d": f["dept_id"], "r": f["role_id"]})

                mid = (await s.execute(text(
                    "SELECT id FROM agentcore_user_department_membership"
                    " WHERE user_id = :u AND department_id = :d AND role_id = :r"),
                    {"u": f["user_id"], "d": f["dept_id"],
                     "r": f["role_id"]})).scalar()

                await s.execute(text(
                    "UPDATE agentcore_user_department_membership"
                    " SET status = 'inactive' WHERE id = :i"), {"i": mid})

                revoked = (await s.execute(text(
                    "SELECT revoked_at IS NOT NULL FROM platform_role_bindings"
                    " WHERE id = :i"), {"i": mid})).scalar()
                assert revoked is True, (
                    "deactivating the membership left the binding live -- the "
                    "person keeps the access the product thinks it removed")

                still = (await s.execute(text(
                    "SELECT count(*) FROM agentcore_user_department_membership"
                    " WHERE id = :i AND status = 'active'"), {"i": mid})).scalar()
                assert still == 0
            finally:
                await s.rollback()

    run_async(go())


def test_delete_through_the_view_removes_the_binding():
    """Hard delete must not leave an orphan grant behind."""
    from sqlalchemy import text

    from agentcore.services.deps import session_scope

    async def go():
        async with session_scope() as s:
            try:
                f = await _fixtures(s)
                before = (await s.execute(text(
                    "SELECT count(*) FROM platform_role_bindings"))).scalar()
                await s.execute(text("""
                    INSERT INTO agentcore_user_department_membership
                           (id, user_id, org_id, department_id, status,
                            role_id, assigned_by, assigned_at, created_at,
                            updated_at)
                    VALUES (gen_random_uuid(), :u, :o, :d, 'active', :r, :u,
                            now(), now(), now())
                """), {"u": f["user_id"], "o": f["org_id"],
                       "d": f["dept_id"], "r": f["role_id"]})
                mid = (await s.execute(text(
                    "SELECT id FROM agentcore_user_department_membership"
                    " WHERE user_id = :u AND department_id = :d AND role_id = :r"),
                    {"u": f["user_id"], "d": f["dept_id"],
                     "r": f["role_id"]})).scalar()

                await s.execute(text(
                    "DELETE FROM agentcore_user_department_membership"
                    " WHERE id = :i"), {"i": mid})

                after = (await s.execute(text(
                    "SELECT count(*) FROM platform_role_bindings"))).scalar()
                assert after == before, (
                    "deleting the membership left the binding behind")
            finally:
                await s.rollback()

    run_async(go())


def test_the_grant_boundary_is_still_intact():
    """agentcore_app reads the VIEWS, and still nothing underneath them.

    The window is deliberately narrow. If a later change grants AgentCore the
    table itself, the view stops being a boundary and becomes decoration.
    """
    from sqlalchemy import text

    from agentcore.services.deps import session_scope

    async def go():
        async with session_scope() as s:
            exists = (await s.execute(text(
                "SELECT 1 FROM pg_roles WHERE rolname = 'agentcore_app'"))).scalar()
            if not exists:
                pytest.skip("no agentcore_app role in this estate")

            for table in ("platform_role_bindings", "platform_principals",
                          "platform_persons"):
                for priv in ("SELECT", "INSERT", "UPDATE", "DELETE"):
                    held = (await s.execute(text(
                        "SELECT has_table_privilege('agentcore_app', :t, :p)"),
                        {"t": table, "p": priv})).scalar()
                    assert held is False, (
                        f"agentcore_app gained {priv} on {table}; the views "
                        f"exist precisely so it does not need it")

            for view in ("agentcore_user_organization_membership",
                         "agentcore_user_department_membership"):
                held = (await s.execute(text(
                    "SELECT has_table_privilege('agentcore_app', :v, 'SELECT')"),
                    {"v": view})).scalar()
                assert held is True, f"agentcore_app cannot read {view}"

    run_async(go())


def test_a_person_deleted_and_added_back_is_one_member():
    """usr0003: the deleted row stays as a tombstone with the same person, so the views showed every binding twice
    and re-adding a deleted department admin failed with "expected to update 1 row(s); 2 were matched"."""
    from sqlalchemy import text

    from agentcore.services.deps import session_scope

    async def go():
        async with session_scope() as s:
            try:
                f = await _fixtures(s)
                await s.execute(text("""
                    INSERT INTO agentcore_user (id, username, password, is_active, deleted_at, platform_person_id)
                    SELECT gen_random_uuid(), 'tombstone-probe#deleted', '!', false, now(), platform_person_id
                      FROM agentcore_user WHERE id = :u"""), {"u": f["user_id"]})
                await s.execute(text("""
                    INSERT INTO agentcore_user_department_membership
                           (id, user_id, org_id, department_id, status, role_id, assigned_by, assigned_at,
                            created_at, updated_at)
                    VALUES (gen_random_uuid(), :u, :o, :d, 'active', :r, :u, now(), now(), now())
                """), {"u": f["user_id"], "o": f["org_id"], "d": f["dept_id"], "r": f["role_id"]})
                rows = (await s.execute(text(
                    "SELECT id, user_id, assigned_by FROM agentcore_user_department_membership"
                    " WHERE department_id = :d AND role_id = :r AND user_id IN"
                    " (SELECT id FROM agentcore_user WHERE platform_person_id ="
                    "  (SELECT platform_person_id FROM agentcore_user WHERE id = :u))"),
                    {"u": f["user_id"], "d": f["dept_id"], "r": f["role_id"]})).all()
                mine = [r for r in rows if str(r.user_id) == str(f["user_id"])]
                assert len(mine) == len({r.id for r in rows}), "a binding appears once per user row of the person"
                assert all(str(r.assigned_by) == str(f["user_id"]) for r in mine), "granter is the live row"
                done = await s.execute(text(
                    "UPDATE agentcore_user_department_membership SET status = 'inactive' WHERE id = :i"),
                    {"i": mine[-1].id})
                assert done.rowcount == 1
            finally:
                await s.rollback()

    run_async(go())


def test_a_principal_is_never_named_after_its_own_email():
    """`username` holds the address, so a COALESCE onto it names everyone by it.

    The console shows `display_name` in the people list. This is asserted on
    the control-plane side too (tests/test_user_names.py); it is repeated here
    because the trigger is a second place that creates principals.
    """
    from sqlalchemy import text

    from agentcore.services.deps import session_scope

    async def go():
        async with session_scope() as s:
            named = (await s.execute(text(
                "SELECT count(*) FROM platform_principals"
                " WHERE display_name IS NOT NULL"
                "   AND lower(display_name) = lower(email::text)"))).scalar()
            assert named == 0, (
                f"{named} principal(s) are named after their own email address")

    run_async(go())
