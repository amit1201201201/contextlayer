"""Platform features for coded apps (plan 6.6): the HITL approval inbox, and email/folder triggers that call the app's
agent. Canvas triggers and canvas HITL are not touched (their own tests cover them)."""
import json
from contextlib import asynccontextmanager
from types import SimpleNamespace
from uuid import uuid4

from conftest import requires_agentcore_api, run_async


class _Request:
    def __init__(self, body):
        self.headers, self._body = {"authorization": "Bearer hxa_x"}, body

    async def json(self):
        return self._body


class _Session:
    def __init__(self, found=None):
        self.added, self.found = [], found

    def add(self, row):
        self.added.append(row)

    async def exec(self, _query):
        return SimpleNamespace(first=lambda: self.found)

    async def commit(self):
        pass


@requires_agentcore_api
def test_an_apps_question_lands_in_the_hitl_inbox_and_the_decision_comes_back(monkeypatch):
    from agentcore.api import coded_app_llm, coded_apps
    from agentcore.services import approval_notifications
    from agentcore.services.database.models.hitl_request.model import HITLStatus

    app, admin, notes = SimpleNamespace(id=uuid4(), name="offer-66", org_id=uuid4(), dept_id=uuid4()), uuid4(), []

    async def caller(_request, _session):
        return app, "uat"

    async def approver(_session, _app, requester):
        assert requester.id is None          # nobody is excluded: the department admin decides, as for canvas
        return admin

    async def notify(_session, **kw):
        notes.append(kw)

    monkeypatch.setattr(coded_app_llm, "_caller", caller)
    monkeypatch.setattr(coded_apps, "_approver", approver)
    monkeypatch.setattr(approval_notifications, "upsert_approval_notification", notify)

    session = _Session()
    out = run_async(coded_app_llm.request_approval(_Request({"question": "Send the letter?", "context": "Dear Priya"}),
                                                   session))
    row = session.added[0]
    assert out == {"id": row.thread_id, "status": "pending"} and row.thread_id.startswith(coded_app_llm.APPROVAL_THREAD)
    assert (row.agent_id, row.assigned_to, row.org_id, row.is_deployed_run) == (app.id, admin, app.org_id, True)
    assert row.interrupt_data["actions"] == ["Approve", "Reject"] and row.interrupt_data["context"] == "Dear Priya"
    assert notes[0]["recipient_user_id"] == admin and notes[0]["link"] == "/hitl-approvals"

    bad = run_async(coded_app_llm.request_approval(_Request({"question": "x", "actions": ["a"] * 6}), _Session()))
    assert bad.status_code == 400

    row.status, row.decision = HITLStatus.APPROVED, {"action": "Approve", "feedback": "ok"}
    got = run_async(coded_app_llm.approval_decision(row.thread_id, _Request(None), _Session(found=row)))
    assert got["status"] == "approved" and got["decision"]["action"] == "Approve"
    assert run_async(coded_app_llm.approval_decision("coded-other", _Request(None), _Session())).status_code == 404


@requires_agentcore_api
def test_helix_yaml_triggers_become_the_platforms_monitor_settings():
    from agenthelix.spec import parse

    from agentcore.api.coded_agents import _monitor

    manifest = parse("name: offer\nservices: { api: { path: ., route: /, agent: true } }\ntriggers:\n"
                     "  inbox: { email: { connector: hr-mail, from: hr@x.com, subject: offer }, every: 120 }\n"
                     "  drop: { folder: { connector: requests, types: [txt], trigger-on: both } }\n")
    blob = SimpleNamespace(id=uuid4(), provider="azure_blob")
    kind, email = _monitor(manifest.triggers["inbox"], SimpleNamespace(id=uuid4(), provider="outlook"))
    assert kind == "email_monitor" and email["filter_sender"] == "hr@x.com" and email["filter_subject"] == "offer"
    assert email["poll_interval_seconds"] == 120 and email["mail_folder"] == "inbox" and email["unread_only"]
    kind, folder = _monitor(manifest.triggers["drop"], blob)
    assert kind == "folder_monitor" and folder["storage_type"] == "Azure Blob Storage"
    assert folder["connector_id"] == str(blob.id) and folder["trigger_on"] == "Both" and folder["file_types"] == ["txt"]
    assert folder["move_processed"] is False     # the platform never moves the team's files


@requires_agentcore_api
def test_a_trigger_hands_the_event_to_the_coded_agent(monkeypatch):
    from agentcore.api import coded_agents
    from agentcore.services import deps

    app = SimpleNamespace(id=uuid4(), name="offer-66")
    calls = []

    @asynccontextmanager
    async def scope():
        async def get(_cls, key):
            return app if key == app.id else None
        yield SimpleNamespace(get=get)

    async def targets(_session, user, *_a, app_id=None, environment=None):
        assert user is None and app_id == app.id      # the platform calls; no person's access list applies
        return [SimpleNamespace(agent_name=app.name)] if environment == "uat" else []

    async def call(target, *, input_value, session_id):
        calls.append((target.agent_name, json.loads(input_value), session_id.startswith("trigger-")))

    monkeypatch.setattr(deps, "session_scope", scope)
    monkeypatch.setattr(coded_agents, "_targets", targets)
    monkeypatch.setattr(coded_agents, "call", call)
    monkeypatch.setattr(coded_agents.azure, "enabled", lambda: True)

    event = {"files": [{"name": "request-1.txt"}], "storage_type": "Azure Blob Storage"}
    assert run_async(coded_agents.run_for_trigger(app.id, "uat", event)) is True
    assert calls == [("offer-66", event, True)]
    assert run_async(coded_agents.run_for_trigger(uuid4(), "uat", event)) is False    # a canvas agent's id: not ours
    try:
        run_async(coded_agents.run_for_trigger(app.id, "prod", event))
        raise AssertionError("a stopped or missing agent must fail the trigger run")
    except RuntimeError as exc:
        assert "no live agent in PROD" in str(exc)
