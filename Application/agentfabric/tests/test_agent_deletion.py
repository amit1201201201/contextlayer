"""Deleting agents and their deployed versions (docs/agent-product-deletion-plan.md, D1): who may, what takes over,
and how a request is split between "now" and "waits for approval"."""
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import HTTPException

from conftest import requires_agentcore_api, run_async


def _agent(**kw):
    return SimpleNamespace(**({"id": uuid4(), "name": "hr-bot", "user_id": uuid4(), "org_id": uuid4(),
                               "dept_id": uuid4()} | kw))


def _user(role="developer", **kw):
    return SimpleNamespace(**({"id": uuid4(), "role": role, "display_name": "Dev", "username": "dev"} | kw))


def _patch_scope(monkeypatch, *, perms=("delete_agent",), depts=(), orgs=()):
    from agentcore.api import agent_deletion
    from agentcore.services.auth import dept_admin, scope_membership

    async def permissions(_role):
        return list(perms)

    async def administered(_session, _uid):
        return list(depts)

    async def memberships(_session, _uid, **_kw):
        return list(orgs), []

    monkeypatch.setattr(agent_deletion, "get_permissions_for_role", permissions)
    monkeypatch.setattr(dept_admin, "scopes_administered_by", administered)
    monkeypatch.setattr(scope_membership, "scope_memberships", memberships)


@requires_agentcore_api
def test_who_may_delete(monkeypatch):
    from agentcore.api.agent_deletion import rights

    agent = _agent()
    owner = _user(id=agent.user_id)
    _patch_scope(monkeypatch)
    assert run_async(rights(None, owner, agent)).__dict__ == {"can_delete": True, "prod_direct": False,
                                                            "acting_as": "owner", "reason": None}
    stranger = run_async(rights(None, _user(), agent))
    assert not stranger.can_delete and "owner" in stranger.reason
    _patch_scope(monkeypatch, depts=[agent.dept_id])                       # admin of the agent's own department
    assert run_async(rights(None, _user("department_admin"), agent)).prod_direct
    _patch_scope(monkeypatch, depts=[uuid4()])                             # admin of another department
    assert not run_async(rights(None, _user("department_admin"), agent)).can_delete
    _patch_scope(monkeypatch, orgs=[agent.org_id])                         # super admin of its organisation
    assert run_async(rights(None, _user("super_admin"), agent)).acting_as == "super_admin"
    _patch_scope(monkeypatch, orgs=[uuid4()])                              # ... of another organisation
    assert not run_async(rights(None, _user("super_admin"), agent)).can_delete
    _patch_scope(monkeypatch, orgs=[agent.org_id])
    assert not run_async(rights(None, _user("root"), agent)).can_delete    # never root
    _patch_scope(monkeypatch, perms=())
    no_perm = run_async(rights(None, owner, agent))
    assert not no_perm.can_delete and "delete_agent" in no_perm.reason


@requires_agentcore_api
def test_what_takes_over_when_the_default_version_goes():
    from agentcore.api.agent_deletion import after

    rows = [{"deployment_id": "p3", "environment": "prod", "version": 3, "serving": True, "default": True},
            {"deployment_id": "p2", "environment": "prod", "version": 2, "serving": True},
            {"deployment_id": "p1", "environment": "prod", "version": 1, "serving": False},   # unpublished: never back
            {"deployment_id": "u2", "environment": "uat", "version": 2, "serving": True, "default": True},
            {"deployment_id": "u1", "environment": "uat", "version": 1, "serving": False}]
    assert after(rows, {"p3"}) == {"prod": 2}                   # the next version already running
    assert after(rows, {"p3", "p2"}) == {"prod": None}          # nothing left running; v1 is not re-activated
    assert after(rows, {"u2"}) == {"uat": None}
    assert after(rows, {"p1", "u1"}) == {}                      # defaults untouched: nothing changes for callers


class _Session:
    def __init__(self, agent, pending=None):
        self.agent, self.pending, self.added, self.committed = agent, pending, [], False

    async def get(self, _cls, _id):
        return self.agent

    async def exec(self, _query):
        return SimpleNamespace(first=lambda: self.pending)

    def add(self, row):
        self.added.append(row)

    async def flush(self):
        pass

    async def commit(self):
        self.committed = True


def _patch_engine(monkeypatch, rows, *, prod_direct, approver=uuid4()):
    from agentcore.api import agent_deletion

    done = {"removed": [], "agent_deleted": False, "manifest": None}

    async def may(_s, _u, _a):
        return agent_deletion.Rights(True, prod_direct, "department_admin" if prod_direct else "owner")

    async def versions(_s, _id):
        return rows

    async def remove(_s, _a, v, _u, _how):
        done["removed"].append(v["deployment_id"])

    async def delete_agent(_s, _a, _u, _how):
        done["agent_deleted"] = True

    async def nothing(*_a, **_k):
        return None

    async def approver_of(*_a):
        return approver

    async def after_commit(_a, removed, deleted):
        done["manifest"] = [v["deployment_id"] for v in removed]

    for name, fn in (("rights", may), ("versions", versions), ("_remove_version", remove),
                     ("_delete_agent", delete_agent), ("_notify", nothing), ("_approver", approver_of),
                     ("_after_commit", after_commit)):
        monkeypatch.setattr(agent_deletion, name, fn)
    return done


P2, U2, U1 = (str(uuid4()) for _ in range(3))
ROWS = [{"deployment_id": P2, "environment": "prod", "version": 2, "serving": True, "default": True, "status": "PUBLISHED"},
        {"deployment_id": U2, "environment": "uat", "version": 2, "serving": True, "default": True, "status": "PUBLISHED"},
        {"deployment_id": U1, "environment": "uat", "version": 1, "serving": False, "status": "UNPUBLISHED"}]


@requires_agentcore_api
def test_an_owner_deletes_uat_now_and_asks_for_prod(monkeypatch):
    from agentcore.api.agent_deletion import AgentDeletionRequest, DeletionIn, delete_versions

    agent = _agent()
    done = _patch_engine(monkeypatch, ROWS, prod_direct=False)
    session = _Session(agent)
    with pytest.raises(HTTPException) as no_name:                 # PROD involved: the name must be typed
        run_async(delete_versions(agent.id, DeletionIn(deployment_ids=[P2, U1]), session, _user(id=agent.user_id)))
    assert no_name.value.status_code == 400
    out = run_async(delete_versions(agent.id, DeletionIn(deployment_ids=[P2, U1], confirm_name="hr-bot"),
                                    session, _user(id=agent.user_id)))
    assert done["removed"] == [U1] and done["manifest"] == [U1] and not out["agent_deleted"]   # UAT v1 now
    request = next(r for r in session.added if isinstance(r, AgentDeletionRequest))
    assert request.versions == [{"deployment_id": P2, "version": 2}] and out["requested"]["versions"][0]["version"] == 2
    assert out["after"] == {} and session.committed                # u1 was not the default: nothing changes
    with pytest.raises(HTTPException) as twice:                    # one waiting request per agent
        run_async(delete_versions(agent.id, DeletionIn(deployment_ids=[P2], confirm_name="hr-bot"),
                                  _Session(agent, pending=request), _user(id=agent.user_id)))
    assert twice.value.status_code == 409


@requires_agentcore_api
def test_an_admin_deletes_prod_directly_and_everything_with_delete_completely(monkeypatch):
    from agentcore.api.agent_deletion import DeletionIn, delete_versions

    agent = _agent()
    done = _patch_engine(monkeypatch, ROWS, prod_direct=True)
    out = run_async(delete_versions(agent.id, DeletionIn(deployment_ids=[P2], confirm_name="hr-bot"),
                                    _Session(agent), _user("department_admin")))
    assert done["removed"] == [P2] and out["requested"] is None and out["after"] == {"prod": None}
    done = _patch_engine(monkeypatch, ROWS, prod_direct=True)
    out = run_async(delete_versions(agent.id, DeletionIn(delete_agent=True, confirm_name="hr-bot"),
                                    _Session(agent), _user("super_admin")))
    assert set(done["removed"]) == {P2, U2, U1} and done["agent_deleted"] and out["agent_deleted"]


@requires_agentcore_api
def test_someone_without_rights_is_refused(monkeypatch):
    from agentcore.api import agent_deletion
    from agentcore.api.agent_deletion import DeletionIn, delete_versions

    agent = _agent()
    _patch_engine(monkeypatch, ROWS, prod_direct=False)

    async def refuse(*_a):
        return agent_deletion.Rights(False, False, None, "Only the agent's owner ...")

    monkeypatch.setattr(agent_deletion, "rights", refuse)
    with pytest.raises(HTTPException) as no:
        run_async(delete_versions(agent.id, DeletionIn(deployment_ids=[U1]), _Session(agent), _user()))
    assert no.value.status_code == 403
