"""A platform person maps to their LIVE Agent Fabric account, never one deleted at a removal.

A person removed and activated again has two `agentcore_user` rows with the same `platform_person_id`. A lookup that
did not skip the deleted one routed a department admin's approval to it, where nobody saw it (2026-11-03).
"""
from contextlib import asynccontextmanager
from types import SimpleNamespace
from uuid import uuid4

from conftest import requires_agentcore_api, run_async


@requires_agentcore_api
def test_the_department_admin_approver_is_a_live_account(monkeypatch):
    from agentcore.services import deps
    from agentcore.services.auth import dept_admin

    asked = []

    class _S:
        async def execute(self, statement, params):
            asked.append(str(statement))
            return SimpleNamespace(scalar=lambda: None)

    @asynccontextmanager
    async def scope():
        yield _S()

    monkeypatch.setattr(deps, "session_scope", scope)
    run_async(dept_admin._agentcore_user_for_principal(uuid4()))
    assert "u.deleted_at IS NULL" in asked[0]


@requires_agentcore_api
def test_the_super_admin_approver_is_a_live_account():
    from agentcore.services.auth import super_admin

    assert "u.deleted_at IS NULL" in str(super_admin._QUERY)


@requires_agentcore_api
def test_on_behalf_of_acts_as_a_live_account():
    from agentcore.services.coded_apps import identity

    asked = []

    class _S:
        async def exec(self, statement):
            asked.append(str(statement.compile(compile_kwargs={"literal_binds": False})))
            return SimpleNamespace(first=lambda: None)

    run_async(identity.person_user(_S(), str(uuid4())))
    assert "deleted_at IS NULL" in asked[0]
