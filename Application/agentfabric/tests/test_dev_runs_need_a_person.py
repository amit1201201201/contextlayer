"""`/api/run?env=dev` executes an agent's live draft, so it needs a signed-in owner or admin (G4).

Before this, anyone who could reach the API ran any agent's draft, by id or by name, with no key and no user; and
orchestrator headers (user, org, deployment) were trusted from anyone when AGENTCORE_INTERNAL_SECRET was unset.
"""
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import HTTPException

from conftest import requires_agentcore_api, run_async


class _Session:
    def __init__(self, agent):
        self.agent = agent

    async def get(self, _cls, _id):
        return self.agent


def _request(cookie=None, bearer=None):
    headers = {"Authorization": f"Bearer {bearer}"} if bearer else {}
    return SimpleNamespace(headers=headers, cookies={"access_token_ag": cookie} if cookie else {})


@pytest.fixture
def world(monkeypatch):
    from agentcore.api import agent_deletion
    from agentcore.services.auth import utils

    me, owner = uuid4(), uuid4()
    users = {"t-owner": SimpleNamespace(id=owner, role="developer"),
             "t-colleague": SimpleNamespace(id=me, role="developer"),
             "t-admin": SimpleNamespace(id=me, role="department_admin"),
             "t-root": SimpleNamespace(id=me, role="root")}

    async def by_jwt(token, _db):
        return users[token]

    async def administers(_s, user, _a):
        return "department_admin" if user.role == "department_admin" else None

    monkeypatch.setattr(utils, "get_current_user_by_jwt", by_jwt)
    monkeypatch.setattr(agent_deletion, "administers", administers)
    return _Session(SimpleNamespace(id=uuid4(), user_id=owner, dept_id=uuid4(), org_id=uuid4()))


@requires_agentcore_api
def test_no_credentials_means_no_dev_run(world):
    from agentcore.api.endpoints import _require_dev_runner

    with pytest.raises(HTTPException) as refused:
        run_async(_require_dev_runner(_request(), world, uuid4()))
    assert refused.value.status_code == 401


@requires_agentcore_api
@pytest.mark.parametrize("token,allowed", [("t-owner", True), ("t-admin", True), ("t-root", True),
                                           ("t-colleague", False)])
def test_only_the_owner_or_an_admin_runs_the_draft(world, token, allowed):
    from agentcore.api.endpoints import _require_dev_runner

    for request in (_request(cookie=token), _request(bearer=token)):
        if allowed:
            run_async(_require_dev_runner(request, world, uuid4()))
        else:
            with pytest.raises(HTTPException) as refused:
                run_async(_require_dev_runner(request, world, uuid4()))
            assert refused.value.status_code == 403


def test_orchestrator_headers_are_trusted_only_on_internal_calls():
    from pathlib import Path

    src = (Path(__file__).resolve().parents[1] / "backend" / "base" / "agentcore" / "api" / "endpoints.py").read_text(
        encoding="utf-8")
    assert "_trust_orch_headers = _is_internal\n" in src
    assert "await _require_dev_runner(request, session, agent.id)" in src
