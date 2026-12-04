"""Deleting a project that still holds coded apps is refused (plan 3.4: every app belongs to a project).

Without the check the delete hit the coded-app foreign key and came back as a raw 500. The DELETE route now goes
through the shared deletion path (api/project_deletion.py), which also lists the apps as a blocker in the dialog.
"""
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import HTTPException

from conftest import requires_agentcore_api, run_async


class Rows:
    def __init__(self, rows):
        self.rows = rows

    def first(self):
        return self.rows[0] if self.rows else None

    def all(self):
        return self.rows


class Session:
    """Answers the queries in order: the route's project lookup, then the project's coded-app names."""

    def __init__(self, project, app_names):
        self.project, self.answers = project, [[project], app_names]
        self.deleted = []

    async def exec(self, _query):
        return Rows(self.answers.pop(0))

    async def get(self, _cls, _id):
        return self.project

    async def execute(self, *_args, **_kwargs):
        raise AssertionError("agents must not be touched when the delete is refused")

    async def delete(self, obj):
        self.deleted.append(obj)

    async def commit(self):
        pass


@requires_agentcore_api
def test_a_project_with_coded_apps_is_not_deleted(monkeypatch):
    from agentcore.api import project_deletion, projects

    async def allowed(*_a):
        return True

    async def admin(*_a):
        return project_deletion.Rights(True, True, "department_admin")

    monkeypatch.setattr(projects, "_can_access_project", allowed)
    monkeypatch.setattr(project_deletion, "project_rights", admin)
    project = SimpleNamespace(id=uuid4(), name="Payroll", user_id=None, owner_user_id=None)
    session = Session(project, ["support-desk", "hr-assist"])
    admin_user = SimpleNamespace(id=uuid4(), role="department_admin")
    with pytest.raises(HTTPException) as refused:
        run_async(projects.delete_project(session=session, project_id=project.id, current_user=admin_user))
    assert refused.value.status_code == 409
    assert "hr-assist, support-desk" in refused.value.detail
    assert session.deleted == []
