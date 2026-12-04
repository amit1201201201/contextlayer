"""SDK plan, Phase 5: policy simulation and chargeback.

The simulation answers "what may this app use, and what would break" with the gateway's own checks, writing nothing.
Chargeback adds up what each department's apps spent through the gateway, for the admins over it.
"""
from types import SimpleNamespace
from uuid import uuid4

from conftest import requires_agentcore_api, run_async

ORG, DEPT, OTHER = uuid4(), uuid4(), uuid4()


class _App(SimpleNamespace):
    def model_dump(self):
        return dict(vars(self))


def _wire(monkeypatch, app, rows_by_stage, connector):
    from agentcore.api import coded_app_llm, coded_apps
    from agentcore.services.coded_apps import bindings

    async def none(*_a, **_k):
        return None

    async def the_app(*_a):
        return app

    async def orgs(*_a):
        return {ORG}

    async def project(_s, _u, _orgs, _id):
        return SimpleNamespace(org_id=ORG, dept_id=OTHER)

    async def models(_s, _app, _env, kind):
        return [SimpleNamespace(display_name="gpt-6.1-sol" if kind == "llm" else "text-embedding-3-large")]

    async def live(_s, _app_id, stage, kind=None):
        return rows_by_stage.get(stage, [])

    monkeypatch.setattr(coded_apps, "_require", none)
    monkeypatch.setattr(coded_apps, "_app", the_app)
    monkeypatch.setattr(coded_apps, "_orgs", orgs)
    monkeypatch.setattr(coded_apps, "_usable_project", project)
    monkeypatch.setattr(coded_app_llm, "_models", models)
    monkeypatch.setattr(bindings, "live", live)

    class _S:
        async def get(self, _cls, _id):
            return connector

        async def exec(self, _q):
            return SimpleNamespace(all=lambda: [])

    return _S()


@requires_agentcore_api
def test_the_simulation_shows_what_moving_the_app_would_break(monkeypatch):
    from agentcore.api import coded_apps

    app = _App(id=uuid4(), org_id=ORG, dept_id=DEPT, name="hr-bot")
    connector = SimpleNamespace(id=uuid4(), name="hr-db", org_id=ORG, dept_id=None, visibility="public",
                                public_scope="department", public_dept_ids=[str(DEPT)], status="connected")
    row = SimpleNamespace(resource_type="connector", resource_id=str(connector.id), resource_name="hr-db",
                          stage="uat", id=uuid4())
    session = _wire(monkeypatch, app, {"uat": [row]}, connector)
    user = SimpleNamespace(id=uuid4())

    now = run_async(coded_apps.policy(app.id, session, user, environment="uat"))
    assert now["models"] == ["gpt-6.1-sol"] and now["embeddings"] == ["text-embedding-3-large"]
    assert now["bindings"] == [{"kind": "connector", "name": "hr-db", "allowed": True, "reason": None}]
    assert "promotion" not in now

    moved = run_async(coded_apps.policy(app.id, session, user, environment="uat", project=uuid4()))
    assert moved["dept_id"] == str(OTHER) and moved["bindings"][0]["allowed"] is False
    assert "no longer shared" in moved["bindings"][0]["reason"]
    assert app.dept_id == DEPT                                          # the app itself never changed

    prod = run_async(coded_apps.policy(app.id, session, user, environment="prod"))
    assert prod["bindings"] == [] and prod["promotion"] == {"allowed": True, "needs_super_admin": False}
    prod_moved = run_async(coded_apps.policy(app.id, session, user, environment="prod", project=uuid4()))
    assert prod_moved["promotion"]["allowed"] is False and "hr-db" in prod_moved["promotion"]["errors"][0]


@requires_agentcore_api
def test_chargeback_adds_up_each_departments_apps_beside_its_limit():
    from agentcore.api import cost_limits

    app_a, app_b, app_c = uuid4(), uuid4(), uuid4()
    usage = [(ORG, DEPT, app_a, "hr-bot", 10, 1000, 0.5, 10), (ORG, DEPT, app_b, "hr-search", 4, 200, 0.25, 3),
             (ORG, None, app_c, "org-bot", 2, 50, None, 0)]
    limit = SimpleNamespace(org_id=ORG, dept_id=DEPT, limit_amount_usd=100, period_type="monthly",
                            action_on_breach="notify_and_block")
    answers = iter([usage, [SimpleNamespace(id=ORG, name="PwC")], [SimpleNamespace(id=DEPT, name="HR")], [limit]])

    class _S:
        async def exec(self, _q):
            rows = next(answers)
            return SimpleNamespace(all=lambda: rows)

    out = run_async(cost_limits.coded_app_chargeback(_S(), SimpleNamespace(id=uuid4(), role="root"), days=30))
    hr, org = out["departments"]
    assert (hr["department"], hr["cost_usd"], hr["calls"], hr["tokens"], hr["unpriced_calls"]) == ("HR", 0.75, 14, 1200, 1)
    assert [a["app"] for a in hr["apps"]] == ["hr-bot", "hr-search"]
    assert hr["limit"] == {"amount_usd": 100.0, "period": "monthly", "action": "notify_and_block"}
    assert (org["department"], org["cost_usd"], org["unpriced_calls"], org["limit"]) == ("(organisation)", 0.0, 2, None)


@requires_agentcore_api
def test_chargeback_is_for_admins_only():
    import pytest
    from fastapi import HTTPException

    from agentcore.api import cost_limits

    with pytest.raises(HTTPException) as refused:
        run_async(cost_limits.coded_app_chargeback(None, SimpleNamespace(id=uuid4(), role="developer")))
    assert refused.value.status_code == 403
