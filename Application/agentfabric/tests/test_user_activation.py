"""Who may deactivate or activate a person: root; a super admin, for anyone in their organisation but a super admin; a
department admin, for a developer or consumer whose departments are all theirs. Never themselves."""
from types import SimpleNamespace
from uuid import uuid4

import pytest

from conftest import requires_agentcore_api, run_async

ORG, HR, FIN = uuid4(), uuid4(), uuid4()


def _user(role):
    return SimpleNamespace(id=uuid4(), role=role, platform_person_id=uuid4())


@requires_agentcore_api
@pytest.mark.parametrize("actor, target, depts, allowed", [
    ("root", "super_admin", {HR}, True),
    ("super_admin", "developer", {HR}, True),
    ("super_admin", "department_admin", {HR}, True),
    ("super_admin", "super_admin", set(), False),          # only root
    ("department_admin", "developer", {HR}, True),          # their own department
    ("department_admin", "developer", {HR, FIN}, False),    # not all theirs
    ("department_admin", "department_admin", {HR}, False),  # developers and consumers only
    ("developer", "consumer", {HR}, False),
])
def test_who_may_switch_someone(monkeypatch, actor, target, depts, allowed):
    from fastapi import HTTPException

    from agentcore.api import user_removal
    from agentcore.services.auth import dept_admin

    async def orgs(_s, _a):
        return {ORG}

    async def administers(_s, _id):
        return [HR]

    monkeypatch.setattr(user_removal, "_actor_orgs", orgs)
    monkeypatch.setattr(dept_admin, "scopes_administered_by", administers)
    call = user_removal._may_switch(None, _user(actor), _user(target), ORG, depts, deactivating=False)
    if allowed:
        run_async(call)
    else:
        with pytest.raises(HTTPException) as refused:
            run_async(call)
        assert refused.value.status_code == 403


@requires_agentcore_api
def test_nobody_switches_themselves():
    from fastapi import HTTPException

    from agentcore.api import user_removal

    me = _user("super_admin")
    with pytest.raises(HTTPException) as refused:
        run_async(user_removal._may_switch(None, me, me, ORG, set(), deactivating=True))
    assert refused.value.status_code == 400
