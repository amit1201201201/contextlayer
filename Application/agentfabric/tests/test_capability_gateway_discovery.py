"""SDK plan, Phase 1, on the gateway side: the /api/helix/v1 name, what an app may discover (`GET /catalog/{kind}`),
and app traces forwarded to the app's Langfuse project so they show in Observability."""
from datetime import datetime, timezone
from types import SimpleNamespace
from uuid import uuid4

from conftest import requires_agentcore_api, run_async


@requires_agentcore_api
def test_the_gateway_answers_under_both_names():
    from agentcore.api.router import router

    paths = {getattr(r, "path", "") for r in router.routes}
    for prefix in ("/api/llm/v1", "/api/helix/v1"):           # deployed apps call the first; the plan names the second
        assert {f"{prefix}/chat/completions", f"{prefix}/catalog/{{kind}}", f"{prefix}/traces"} <= paths


class _Rows:
    def __init__(self, rows):
        self.rows = rows

    def all(self):
        return self.rows

    def first(self):
        return self.rows[0] if self.rows else None


class _Session:
    def __init__(self, rows=()):
        self.rows, self.added = list(rows), []

    async def exec(self, _query):
        return _Rows(self.rows)

    def add_all(self, rows):
        self.added += rows

    async def commit(self):
        pass


def _catalog(monkeypatch, kind, session, models=()):
    from agentcore.api import coded_app_llm

    app = SimpleNamespace(id=uuid4(), org_id=uuid4(), dept_id=uuid4(), name="hr-bot", created_by=uuid4())

    async def caller(_request, _session):
        return app, "uat"

    async def usable_models(_s, _a, _e, kind_=None):
        return [m for m in models if m.model_type == kind_]

    monkeypatch.setattr(coded_app_llm, "_caller", caller)
    monkeypatch.setattr(coded_app_llm, "_models", usable_models)
    return run_async(coded_app_llm.catalog(kind, None, session)), app


@requires_agentcore_api
def test_an_app_discovers_only_what_it_may_call(monkeypatch):
    chat = SimpleNamespace(id=uuid4(), display_name="gpt-6.1-sol", provider="azure", model_name="gpt", model_type="llm")
    emb = SimpleNamespace(id=uuid4(), display_name="te3", provider="azure", model_name="te3", model_type="embedding")
    out, _app = _catalog(monkeypatch, "models", _Session(), [chat, emb])
    assert [m["name"] for m in out["data"]] == ["gpt-6.1-sol"] and out["environment"] == "uat"
    out, _app = _catalog(monkeypatch, "embeddings", _Session(), [chat, emb])
    assert [m["name"] for m in out["data"]] == ["te3"]


@requires_agentcore_api
def test_guardrails_are_listed_by_the_rule_the_check_uses(monkeypatch):
    from agentcore.api import coded_app_llm

    rows = [SimpleNamespace(id=uuid4(), name=n, description=None) for n in ("pii-mask", "someone-elses")]
    monkeypatch.setattr(coded_app_llm, "_guardrail_usable", lambda row, _app: row.name == "pii-mask")
    out, _app = _catalog(monkeypatch, "guardrails", _Session(rows))
    assert [g["name"] for g in out["data"]] == ["pii-mask"]
    out, _app = _catalog(monkeypatch, "secrets", _Session())
    assert out.status_code == 404


def _span(span_id, parent=None, kind="span", **kw):
    base = dict(span_id=span_id, trace_id="t" * 32, parent_id=parent, name=span_id, kind=kind, status="ok",
                started_at=datetime(2026, 10, 30, tzinfo=timezone.utc), duration_ms=1500, input="in", output="out",
                model=None, prompt_tokens=None, completion_tokens=None, attributes=None)
    return SimpleNamespace(**(base | kw))


@requires_agentcore_api
def test_app_traces_become_langfuse_events_owned_by_the_app_owner():
    from agentcore.api.coded_app_llm import _langfuse_events

    app = SimpleNamespace(id=uuid4(), name="hr-bot", created_by=uuid4())
    spans = [_span("root"), _span("call", parent="root", kind="llm", model="gpt", prompt_tokens=5, completion_tokens=2,
                                  status="error")]
    events = _langfuse_events(app, "prod", spans)
    trace = next(e["body"] for e in events if e["type"] == "trace-create")
    assert trace["userId"] == str(app.created_by)                      # who Observability shows it to
    assert trace["name"] == "hr-bot: root" and trace["environment"] == "prod" and "app:hr-bot" in trace["tags"]
    gen = next(e["body"] for e in events if e["type"] == "generation-create")
    assert gen["parentObservationId"] == "root" and gen["model"] == "gpt" and gen["level"] == "ERROR"
    assert gen["usage"] == {"input": 5, "output": 2, "unit": "TOKENS"}
    assert gen["endTime"].startswith("2026-10-30T00:00:01.5")
    assert [e["type"] for e in events].count("span-create") == 1


@requires_agentcore_api
def test_reported_spans_are_forwarded_only_when_the_app_has_a_langfuse_project(monkeypatch):
    from fastapi import BackgroundTasks

    from agentcore.api import coded_app_llm
    from agentcore.services.observability import provisioning

    app = SimpleNamespace(id=uuid4(), org_id=uuid4(), dept_id=uuid4(), name="hr-bot", created_by=uuid4())

    async def caller(_request, _session):
        return app, "uat"

    class _Request:
        async def json(self):
            return {"spans": [{"span_id": "a1", "trace_id": "b2", "name": "x", "start": 1_700_000_000}]}

    monkeypatch.setattr(coded_app_llm, "_caller", caller)
    monkeypatch.setattr(provisioning, "get_langfuse_provisioning_service",
                        lambda: SimpleNamespace(decrypt_secret=lambda v: f"plain-{v}"))
    for binding, forwarded in ((None, 0), (SimpleNamespace(langfuse_host="https://lf", public_key_encrypted="pk",
                                                           secret_key_encrypted="sk"), 1)):
        async def found(_s, _a, binding=binding):
            return binding

        monkeypatch.setattr(coded_app_llm, "_langfuse_binding", found)
        background, session = BackgroundTasks(), _Session()
        out = run_async(coded_app_llm.report_spans(_Request(), session, background))
        assert out == {"accepted": 1, "rejected": 0} and len(session.added) == 1    # stored either way
        assert len(background.tasks) == forwarded
        if forwarded:
            assert background.tasks[0].args[:3] == ("https://lf", "plain-pk", "plain-sk")
