"""Step 3 of the SDK work: kill switches and daily quotas.

- A suspended app is served nothing: every key and app token is refused until an admin resumes it.
- A resource switched off for the organisation refuses every app's call to it; the bindings stay.
- An admin's daily cap, per app and per binding, refuses calls past it with `quota_exceeded` until midnight UTC.
"""
from types import SimpleNamespace
from uuid import uuid4

import pytest

from conftest import requires_agentcore_api, run_async


def _app(**kw):
    return SimpleNamespace(**({"id": uuid4(), "org_id": uuid4(), "status": "active", "daily_quota": None} | kw))


def _binding(**kw):
    return SimpleNamespace(**({"id": uuid4(), "resource_type": "connector", "resource_name": "hr-db",
                               "resource_id": "c1", "config": {}} | kw))


@pytest.fixture
def gate(monkeypatch):
    from agentcore.api import coded_app_llm
    from agentcore.services.coded_apps import bindings

    switched = {}

    async def switched_off(_s, _org, binding):
        return switched.get(binding.resource_id)

    async def not_limited(*_a):
        return 0

    async def no_redis(*_a, **_k):
        raise RuntimeError("no redis here")

    monkeypatch.setattr(bindings, "switched_off", switched_off)
    monkeypatch.setattr(coded_app_llm, "_rate_limited", not_limited)
    monkeypatch.setattr(coded_app_llm, "_day_counts", {})
    import agentcore.services.cache.redis_client as redis_client
    monkeypatch.setattr(redis_client, "get_redis_client", no_redis)
    return coded_app_llm, switched


@requires_agentcore_api
def test_a_suspended_app_is_served_nothing():
    from agentcore.api import coded_app_llm

    refused = coded_app_llm._suspended(_app(status="suspended"))
    assert refused.status_code == 403 and b"app_suspended" in refused.body
    assert coded_app_llm._suspended(_app()) is None


@requires_agentcore_api
def test_a_switched_off_resource_refuses_every_app(gate):
    llm, switched = gate
    binding = _binding()
    assert run_async(llm._gate(None, _app(), "uat", binding)) is None
    switched["c1"] = SimpleNamespace(reason="credentials leaked")
    refused = run_async(llm._gate(None, _app(), "uat", binding))
    assert refused.status_code == 403 and b"resource_switched_off" in refused.body and b"credentials leaked" in refused.body
    assert run_async(llm._gate(None, _app(), "uat")) is None          # calls with no binding are not touched


@requires_agentcore_api
def test_daily_quotas_for_the_app_and_the_binding(gate):
    llm, _ = gate
    app, binding = _app(daily_quota=3), _binding(config={"daily_quota": 2})
    results = [run_async(llm._gate(None, app, "uat", binding)) for _ in range(3)]
    assert results[:2] == [None, None]
    assert results[2].status_code == 429 and b"quota_exceeded" in results[2].body and b"hr-db" in results[2].body
    assert int(results[2].headers["Retry-After"]) <= 86401
    other = _binding(config={})                                          # the app's own cap still holds
    assert run_async(llm._gate(None, app, "uat", other)) is None
    refused = run_async(llm._gate(None, app, "uat", other))
    assert refused.status_code == 429 and b"calls for today" in refused.body
    assert run_async(llm._gate(None, _app(), "uat", other)) is None      # unset: no cap


@requires_agentcore_api
def test_only_an_admin_over_the_app_suspends_it(monkeypatch):
    from fastapi import HTTPException

    from agentcore.api import coded_apps

    app = SimpleNamespace(id=uuid4(), org_id=uuid4(), status="active", updated_at=None)

    async def allowed(*_a):
        return None

    async def the_app(*_a):
        return app

    async def admin(_s, user, _app):
        return user.role == "department_admin"

    class _S:
        def add(self, _row):
            pass

        async def commit(self):
            pass

    monkeypatch.setattr(coded_apps, "_require", allowed)
    monkeypatch.setattr(coded_apps, "_app", the_app)
    monkeypatch.setattr(coded_apps, "_prod_direct", admin)
    monkeypatch.setattr(coded_apps, "_audit", lambda *a, **k: None)
    with pytest.raises(HTTPException) as refused:
        run_async(coded_apps.suspend_app(app.id, _S(), SimpleNamespace(id=uuid4(), role="developer")))
    assert refused.value.status_code == 403 and app.status == "active"
    run_async(coded_apps.suspend_app(app.id, _S(), SimpleNamespace(id=uuid4(), role="department_admin")))
    assert app.status == "suspended"
    run_async(coded_apps.resume_app(app.id, _S(), SimpleNamespace(id=uuid4(), role="department_admin")))
    assert app.status == "active"


@requires_agentcore_api
@pytest.mark.parametrize("role, dept_is_theirs, allowed", [
    ("super_admin", False, True), ("department_admin", True, True), ("department_admin", False, False),
    ("developer", True, False),
])
def test_who_may_switch_a_resource_off(monkeypatch, role, dept_is_theirs, allowed):
    from agentcore.api import coded_apps
    from agentcore.services.auth import dept_admin

    org, dept = uuid4(), uuid4()

    async def orgs(*_a):
        return {org}

    async def administers(*_a):
        return [dept] if dept_is_theirs else []

    monkeypatch.setattr(coded_apps, "_orgs", orgs)
    monkeypatch.setattr(dept_admin, "scopes_administered_by", administers)
    user = SimpleNamespace(id=uuid4(), role=role)
    assert run_async(coded_apps._may_switch_resource(None, user, org, dept)) is allowed


# ----------------------------------------------------------------------------- step 4: the policy cache, lost spans
@requires_agentcore_api
def test_binding_decisions_are_cached_until_any_process_changes_them(monkeypatch):
    from agentcore.services.coded_apps import bindings

    reads, redis = [], {"generation": 0}
    row = SimpleNamespace(model_dump=lambda: {"id": "b1", "resource_name": "hr-db", "resource_id": "c1",
                                               "resource_type": "connector", "config": {}},
                          resource_name="hr-db", resource_id="c1")

    async def live(_s, _app_id, _stage, _kind=None):
        reads.append(1)
        return [row]

    async def generation():
        return redis["generation"]

    monkeypatch.setattr(bindings, "live", live)
    monkeypatch.setattr(bindings, "_generation", generation)
    app = SimpleNamespace(id=uuid4())
    find = lambda: run_async(bindings.find(None, app, "uat", "connector", "hr-db"))  # noqa: E731
    first, again = find(), find()
    assert first.resource_id == "c1" and again is first and len(reads) == 1     # one read, then the cache
    redis["generation"] += 1                                                      # another worker bound or switched
    find()
    assert len(reads) == 2
    monkeypatch.setattr(bindings, "CACHE_SECONDS", 0)                             # and it never outlives the TTL
    find()
    assert len(reads) == 3
    monkeypatch.setattr(bindings, "CACHE_SECONDS", 30)
    redis["generation"] = None                                                    # no Redis: nothing is cached
    find(), find()
    assert len(reads) == 5


@requires_agentcore_api
def test_lost_spans_show_on_the_traces_tab(monkeypatch):
    from agentcore.api import coded_app_llm

    app = SimpleNamespace(id=uuid4(), org_id=uuid4(), dept_id=None, name="hr-bot")
    added = []

    async def caller(*_a):
        return app, "uat"

    async def body(_r):
        return {"spans": [], "dropped": 7}

    async def no_langfuse(*_a):
        return None

    class _S:
        def add_all(self, rows):
            added.extend(rows)

        async def commit(self):
            pass

    monkeypatch.setattr(coded_app_llm, "_caller", caller)
    monkeypatch.setattr(coded_app_llm, "_body", body)
    monkeypatch.setattr(coded_app_llm, "_langfuse_binding", no_langfuse)
    out = run_async(coded_app_llm.report_spans(None, _S(), SimpleNamespace(add_task=lambda *a, **k: None)))
    assert len(added) == 1 and "7 span(s) were not delivered" in added[0].name and added[0].status == "error"
    assert out["accepted"] == 1
