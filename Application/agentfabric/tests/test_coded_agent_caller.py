"""A coded agent is told who is asking: the person's id, email, name and platform person id, on every path that
calls it (orchestration chat passed only the id, so an agent could not tell whose leave balance to look up)."""
from uuid import uuid4

from conftest import requires_agentcore_api, run_async


class _Response:
    status_code = 200

    def json(self):
        return {"output": "ok"}


def _capture(monkeypatch, coded_agents):
    sent = {}

    class _Client:
        def __init__(self, *a, **k):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def post(self, url, json=None, headers=None):
            sent.update(url=url, body=json, headers=headers)
            return _Response()

    async def key(_target):
        return "hxa_test"

    monkeypatch.setattr(coded_agents.httpx, "AsyncClient", _Client)
    monkeypatch.setattr(coded_agents, "_key", key)
    return sent


def _target(coded_agents):
    return coded_agents.CodedAgentTarget(id=uuid4(), agent_id=uuid4(), agent_name="hr-bot", agent_description=None,
                                         org_id=uuid4(), dept_id=None, version_number=1, environment="uat",
                                         url="http://agent.test", deployed_by=None)


@requires_agentcore_api
def test_the_agent_hears_who_is_asking(monkeypatch):
    from agentcore.api import coded_agents

    sent = _capture(monkeypatch, coded_agents)

    async def person(user_id, email):
        return {"id": user_id, "email": "priya@pwc.test", "name": "Priya", "person_id": "p-1"}

    monkeypatch.setattr(coded_agents, "_person", person)
    uid = str(uuid4())
    out = run_async(coded_agents.call(_target(coded_agents), input_value="my leave?", session_id="s1", user_id=uid))
    assert out == ("ok", False, [])
    assert sent["body"]["user"] == {"id": uid, "email": "priya@pwc.test", "name": "Priya", "person_id": "p-1"}
    assert sent["headers"]["Authorization"] == "Bearer hxa_test"


@requires_agentcore_api
def test_a_trigger_has_nobody_asking(monkeypatch):
    from agentcore.api import coded_agents

    sent = _capture(monkeypatch, coded_agents)
    run_async(coded_agents.call(_target(coded_agents), input_value="{}", session_id="trigger-1"))
    assert sent["body"]["user"] == {"id": None, "email": None, "name": None, "person_id": None}


@requires_agentcore_api
def test_the_person_is_read_from_the_user_row():
    """Against the database: a real user's email, name and platform person come back from the id alone."""
    from sqlalchemy import text

    from agentcore.api import coded_agents
    from agentcore.services.deps import session_scope

    async def one_user():
        async with session_scope() as s:
            return (await s.execute(text(
                "SELECT id::text, platform_person_id::text FROM agentcore_user "
                " WHERE deleted_at IS NULL AND platform_person_id IS NOT NULL AND username LIKE '%@%' LIMIT 1"))).first()

    row = run_async(one_user())
    if row is None:
        import pytest
        pytest.skip("no linked user in this database")
    got = run_async(coded_agents._person(row[0], None))
    assert got["id"] == row[0] and got["person_id"] == row[1] and "@" in (got["email"] or "")
