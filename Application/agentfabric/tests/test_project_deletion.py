"""Deleting a project with every agent in it (docs/agent-product-deletion-plan.md, D3): who may, all or nothing, and
an owner's project with agents in PROD waiting -- whole -- for approval."""
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import HTTPException

from conftest import requires_agentcore_api, run_async


def _project(**kw):
    return SimpleNamespace(**({"id": uuid4(), "name": "HR Bots", "owner_user_id": uuid4(), "user_id": None,
                               "org_id": uuid4(), "dept_id": uuid4()} | kw))


def _user(role="developer", **kw):
    return SimpleNamespace(**({"id": uuid4(), "role": role, "display_name": "Dev", "username": "dev"} | kw))


def _version(env, n, did=None):
    return {"deployment_id": did or str(uuid4()), "environment": env, "version": n, "serving": True,
            "default": True, "status": "PUBLISHED"}


def _item(name, versions=(), *, may=True, direct=False):
    return {"agent": SimpleNamespace(id=uuid4(), name=name), "id": str(uuid4()), "name": name, "owner_name": "Dev",
            "versions": list(versions), "may_delete": may, "prod_direct": direct,
            "reason": None if may else "Only the agent's owner ..."}


class _Session:
    def __init__(self, project, request=None):
        self.project, self.request, self.added, self.deleted, self.committed = project, request, [], [], False

    async def get(self, cls, _id):
        return self.request if cls.__name__ == "ProjectDeletionRequest" else self.project

    async def execute(self, _stmt):
        pass

    def add(self, row):
        self.added.append(row)

    async def delete(self, row):
        self.deleted.append(row)

    async def flush(self):
        pass

    async def commit(self):
        self.committed = True


def _patch(monkeypatch, items, *, direct, pending=None, approver=uuid4()):
    from agentcore.api import project_deletion as pd

    done = {"removed": [], "agents": [], "finished": None}

    async def may(_s, _u, _p):
        return pd.Rights(True, direct, "department_admin" if direct else "owner")

    async def contents(*_a):
        return items

    async def remove(_s, _a, v, _u, _how):
        done["removed"].append(v["deployment_id"])

    async def delete_agent(_s, a, _u, _how):
        done["agents"].append(a.name)

    async def nothing(*_a, **_k):
        return None

    async def waiting(*_a):
        return pending

    async def approver_of(*_a):
        return approver

    async def finish(_pid, d):
        done["finished"] = [a.name for a, _ in d]

    async def no_coded_apps(*_a):    # test_project_delete_keeps_coded_apps.py covers a project that has some
        return []

    for name, fn in (("project_rights", may), ("_contents", contents), ("_remove_version", remove),
                     ("_delete_agent", delete_agent), ("_notify", nothing), ("_pending", waiting),
                     ("_approver", approver_of), ("_finish", finish), ("_coded_apps_in", no_coded_apps)):
        monkeypatch.setattr(pd, name, fn)
    return done


@requires_agentcore_api
def test_who_may_delete_a_project(monkeypatch):
    from agentcore.api import project_deletion
    from agentcore.services.auth import dept_admin, scope_membership

    project = _project()

    def scope(*, perms=("delete_project",), depts=(), orgs=()):
        async def permissions(_role):
            return list(perms)

        async def administered(_s, _u):
            return list(depts)

        async def memberships(_s, _u, **_k):
            return list(orgs), []

        monkeypatch.setattr(project_deletion, "get_permissions_for_role", permissions)
        monkeypatch.setattr(dept_admin, "scopes_administered_by", administered)
        monkeypatch.setattr(scope_membership, "scope_memberships", memberships)

    rights = lambda user: run_async(project_deletion.project_rights(None, user, project))  # noqa: E731
    scope()
    assert rights(_user(id=project.owner_user_id)).__dict__ == {"can_delete": True, "prod_direct": False,
                                                                "acting_as": "owner", "reason": None}
    assert not rights(_user()).can_delete                                              # a stranger
    scope(depts=[project.dept_id])
    assert rights(_user("department_admin")).prod_direct                               # its department's admin
    scope(depts=[uuid4()])
    assert not rights(_user("department_admin")).can_delete                            # another department's admin
    scope(orgs=[project.org_id])
    assert rights(_user("super_admin")).acting_as == "super_admin"
    assert not rights(_user("root")).can_delete                                        # never root
    scope(perms=())
    assert "delete_project" in rights(_user(id=project.owner_user_id)).reason


@requires_agentcore_api
def test_nothing_is_deleted_when_anything_blocks_it(monkeypatch):
    from agentcore.api.project_deletion import ProjectDeletionIn, delete_project_completely

    project = _project()
    done = _patch(monkeypatch, [_item("Leave Bot"), _item("Ravi's Bot", may=False)], direct=False)
    with pytest.raises(HTTPException) as blocked:              # a colleague's agent keeps the project
        run_async(delete_project_completely(project.id, ProjectDeletionIn(), _Session(project), _user()))
    assert blocked.value.status_code == 409 and "Ravi's Bot" in blocked.value.detail
    _patch(monkeypatch, [], direct=True)
    starter = _project(name="Starter Project")
    with pytest.raises(HTTPException) as protected:
        run_async(delete_project_completely(starter.id, ProjectDeletionIn(), _Session(starter), _user()))
    assert protected.value.status_code == 409
    assert done["removed"] == [] and done["agents"] == []


@requires_agentcore_api
def test_an_owner_with_agents_in_prod_asks_and_deletes_nothing_yet(monkeypatch):
    from agentcore.api.project_deletion import ProjectDeletionIn, ProjectDeletionRequest, delete_project_completely

    project = _project()
    p2, u1 = _version("prod", 2), _version("uat", 1)
    done = _patch(monkeypatch, [_item("Leave Bot", [p2, u1]), _item("Payroll Bot")], direct=False)
    session = _Session(project)
    with pytest.raises(HTTPException) as no_name:              # PROD involved: the name must be typed
        run_async(delete_project_completely(project.id, ProjectDeletionIn(), session, _user()))
    assert no_name.value.status_code == 400
    out = run_async(delete_project_completely(project.id, ProjectDeletionIn(confirm_name="HR Bots", reason="retired"),
                                              session, _user()))
    request = next(r for r in session.added if isinstance(r, ProjectDeletionRequest))
    assert request.prod == [{"id": request.prod[0]["id"], "name": "Leave Bot",
                             "versions": [{"deployment_id": p2["deployment_id"], "version": 2}]}]
    assert [a["name"] for a in request.agents] == ["Leave Bot", "Payroll Bot"]
    assert not out["project_deleted"] and out["requested"] and session.committed
    assert done["removed"] == [] and done["agents"] == [] and session.deleted == []   # all or nothing: not yet
    _patch(monkeypatch, [_item("Leave Bot", [p2])], direct=False, pending=request)
    with pytest.raises(HTTPException) as twice:
        run_async(delete_project_completely(project.id, ProjectDeletionIn(confirm_name="HR Bots"), _Session(project),
                                            _user()))
    assert twice.value.status_code == 409


@requires_agentcore_api
def test_an_admin_deletes_everything_at_once(monkeypatch):
    from agentcore.api.project_deletion import ProjectDeletionIn, delete_project_completely

    project = _project()
    p2, u1 = _version("prod", 2), _version("uat", 1)
    done = _patch(monkeypatch, [_item("Leave Bot", [p2, u1], direct=True), _item("Payroll Bot", direct=True)],
                  direct=True)
    session = _Session(project)
    out = run_async(delete_project_completely(project.id, ProjectDeletionIn(confirm_name="HR Bots"), session,
                                              _user("department_admin")))
    assert out["project_deleted"] and out["agents_deleted"] == 2 and out["requested"] is None
    assert set(done["removed"]) == {p2["deployment_id"], u1["deployment_id"]}
    assert done["agents"] == ["Leave Bot", "Payroll Bot"] == done["finished"] and session.deleted == [project]


@requires_agentcore_api
def test_the_request_is_decided_by_someone_else(monkeypatch):
    from agentcore.api.project_deletion import PENDING, ProjectDeletionRequest, decide

    project, owner = _project(), _user()
    request = ProjectDeletionRequest(project_id=project.id, project_name=project.name, requested_by=owner.id,
                                     agents=[{"id": "a", "name": "Leave Bot"}], prod=[], status=PENDING)
    p2 = _version("prod", 2)
    done = _patch(monkeypatch, [_item("Leave Bot", [p2], direct=True)], direct=True)
    with pytest.raises(HTTPException) as self_approval:
        run_async(decide(_Session(project, request), owner, str(request.id), approve=True, comment=""))
    assert self_approval.value.status_code == 403
    session = _Session(project, request)
    out = run_async(decide(session, _user("department_admin"), str(request.id), approve=True, comment="ok"))
    assert out.newStatus == "approved" and done["removed"] == [p2["deployment_id"]] and session.deleted == [project]
    assert run_async(decide(_Session(project, None), _user(), str(uuid4()), approve=True, comment="")) is None
