"""Agent API keys open an agent's UAT/PROD endpoint, so only its owner or an admin over it may manage them (G5).

Before this, any signed-in user could list, mint (rotate) or revoke a PROD key for any agent.
"""
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import HTTPException

from conftest import requires_agentcore_api, run_async


def _agent(owner):
    return SimpleNamespace(id=uuid4(), user_id=owner, dept_id=uuid4(), org_id=uuid4())


@requires_agentcore_api
@pytest.mark.parametrize("role,owner,admin_of,allowed", [
    ("developer", "me", None, True),                    # the owner
    ("developer", "someone-else", None, False),         # a colleague who merely signed in
    ("department_admin", "someone-else", "department_admin", True),
    ("super_admin", "someone-else", "super_admin", True),
    ("root", "someone-else", None, True),
    ("business_user", "someone-else", None, False),
])
def test_who_may_manage_an_agents_api_keys(monkeypatch, role, owner, admin_of, allowed):
    from agentcore.api import agent_deletion, api_key

    me = uuid4()

    async def administers(_s, _u, _a):
        return admin_of

    monkeypatch.setattr(agent_deletion, "administers", administers)
    user = SimpleNamespace(id=me, role=role)
    agent = _agent(me if owner == "me" else uuid4())
    if allowed:
        run_async(api_key._may_manage(None, user, agent))
    else:
        with pytest.raises(HTTPException) as refused:
            run_async(api_key._may_manage(None, user, agent))
        assert refused.value.status_code == 403


def test_every_key_route_checks_it():
    from pathlib import Path

    src = (Path(__file__).resolve().parents[1] / "backend" / "base" / "agentcore" / "api" / "api_key.py").read_text(
        encoding="utf-8")
    assert src.count("await _may_manage(") == 3      # list, rotate, revoke
