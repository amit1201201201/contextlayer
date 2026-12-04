"""The coded apps' LLM gateway (plan 5.1): which registry models an app may call, its rate limit, and the variables a
deployed app gets so an unmodified OpenAI-SDK or LangChain app goes through the gateway."""
from types import SimpleNamespace
from uuid import uuid4

from conftest import requires_agentcore_api, run_async


def _model(**kw):
    base = {"approval_status": "approved", "org_id": None, "environment": "uat", "environments": ["uat", "prod"],
            "visibility_scope": "organization", "dept_id": None, "public_dept_ids": None}
    return SimpleNamespace(**(base | kw))


@requires_agentcore_api
def test_an_app_calls_only_its_organisations_approved_models_for_its_environment():
    from agentcore.api.coded_app_llm import _usable

    org, dept, other = uuid4(), uuid4(), uuid4()
    app = SimpleNamespace(org_id=org, dept_id=dept)
    assert _usable(_model(org_id=org), app, "uat")
    assert not _usable(_model(org_id=other), app, "uat")                               # another organisation's
    assert not _usable(_model(org_id=org, approval_status="pending"), app, "uat")       # not approved yet
    assert not _usable(_model(org_id=org, environments=["uat"]), app, "prod")          # PROD apps: PROD models
    assert _usable(_model(org_id=org, environments=["uat"]), app, "dev")               # dev and local use UAT ones
    assert _usable(_model(org_id=org, visibility_scope="department", dept_id=dept), app, "uat")
    assert _usable(_model(org_id=org, visibility_scope="department", public_dept_ids=[str(dept)]), app, "uat")
    assert not _usable(_model(org_id=org, visibility_scope="department", dept_id=other), app, "uat")
    assert not _usable(_model(org_id=org, visibility_scope="private", dept_id=dept), app, "uat")  # a person's


@requires_agentcore_api
def _limits(monkeypatch, redis):
    from agentcore.api import coded_app_llm
    from agentcore.services.cache import redis_client

    monkeypatch.setenv("CODED_APPS_LLM_RPM", "3")
    monkeypatch.setattr(coded_app_llm, "_calls", {})
    monkeypatch.setattr(redis_client, "get_redis_client", redis)
    from agentcore.services import deps
    monkeypatch.setattr(deps, "get_settings_service", lambda: None)
    app, other = SimpleNamespace(id=uuid4()), SimpleNamespace(id=uuid4())
    call = lambda a, env: run_async(coded_app_llm._rate_limited(a, env))  # noqa: E731
    assert [call(app, "uat") for _ in range(3)] == [0, 0, 0]
    assert call(app, "uat") > 0           # the 4th call in a minute waits
    assert call(app, "prod") == 0         # each environment has its own budget
    assert call(other, "uat") == 0        # and each app


class _Redis:
    """One counter store shared by every 'replica', like the real Redis."""
    store: dict = {}

    async def incr(self, key):
        self.store[key] = self.store.get(key, 0) + 1
        return self.store[key]

    async def expire(self, key, seconds):
        return True


def test_the_per_app_rate_limit_is_counted_in_redis(monkeypatch):
    _Redis.store = {}
    _limits(monkeypatch, lambda *_a: _Redis())
    assert _Redis.store, "the limit was not counted in Redis"


def test_the_per_app_rate_limit_still_holds_without_redis(monkeypatch):
    def down(*_a):
        raise ConnectionError("no redis")
    _limits(monkeypatch, down)


@requires_agentcore_api
def test_a_deployed_app_gets_its_key_and_the_gateway(monkeypatch):
    from agentcore.services.coded_apps import pipeline

    monkeypatch.delenv("CODED_APPS_PLATFORM_URL", raising=False)
    assert pipeline.gateway() is None
    assert pipeline._platform_env({}, "ca-x-uat-helix-api-key", None) == [
        {"name": "HELIX_API_KEY", "secretRef": "helix-api-key"}]     # no reachable gateway: the key only
    monkeypatch.setenv("CODED_APPS_PLATFORM_URL", "https://agenthelix.example.com/")
    url = pipeline.gateway()
    assert url == "https://agenthelix.example.com/api/llm/v1"
    names = {e["name"] for e in pipeline._platform_env({}, "ca-x-uat-helix-api-key", url)}
    assert names == {"HELIX_API_KEY", "HELIX_LLM_BASE_URL", "OPENAI_BASE_URL", "OPENAI_API_KEY"}
    own = {e["name"] for e in pipeline._platform_env({"OPENAI_API_KEY": "${secret:openai}"}, "k", url)}
    assert own == {"HELIX_API_KEY", "HELIX_LLM_BASE_URL"}              # the app's own OpenAI key is left alone


@requires_agentcore_api
def test_embedding_input_as_text_or_token_arrays():
    import tiktoken

    from agentcore.api.coded_app_llm import _as_texts

    ids = tiktoken.get_encoding("cl100k_base").encode("hello world")
    assert _as_texts("hi", "m") == ["hi"] and _as_texts(["a", "b"], "m") == ["a", "b"]
    assert _as_texts([ids], "text-embedding-3-large") == ["hello world"]     # what LangChain sends
    assert _as_texts(ids, "text-embedding-3-large") == ["hello world"]
    assert _as_texts([1.5], "m") is None and _as_texts([], "m") is None


@requires_agentcore_api
def test_the_organisations_cost_limit_counts_agents_and_apps(monkeypatch):
    from agentcore.api import coded_app_llm, cost_limits

    org = uuid4()
    limit = SimpleNamespace(org_id=org, dept_id=None, period_type="monthly", period_start_day=1, limit_amount_usd=10)
    answers = []

    class Session:
        async def exec(self, _query):
            return answers.pop(0)

        async def get(self, _cls, _key):
            return SimpleNamespace(id=uuid4())   # the app's creator, whose view the agents' spend is read with

    async def agents_spent(*_a):
        return 6.0

    monkeypatch.setattr(cost_limits, "_fetch_cost_for_scope", agents_spent)
    app = SimpleNamespace(org_id=org, dept_id=None, created_by=uuid4())

    coded_app_llm._cost_decisions.clear()
    answers[:] = [SimpleNamespace(all=lambda: [limit]), SimpleNamespace(one=lambda: 3.0)]   # apps spent 3
    assert run_async(coded_app_llm._over_budget(Session(), app)) is None                     # 6 + 3 < 10

    coded_app_llm._cost_decisions.clear()
    answers[:] = [SimpleNamespace(all=lambda: [limit]), SimpleNamespace(one=lambda: 4.5)]   # apps spent 4.5
    breach = run_async(coded_app_llm._over_budget(Session(), app))
    assert breach and "$10.50 of a $10.00 limit" in breach                                   # 6 + 4.5 >= 10


@requires_agentcore_api
def test_reported_spans_are_checked_and_clipped():
    from agentcore.api.coded_app_llm import MAX_TEXT, _span

    app = SimpleNamespace(id=uuid4(), org_id=uuid4())
    good = {"span_id": "a1b2", "trace_id": "c3d4", "name": "answer", "kind": "agent", "start": 1_800_000_000,
            "duration_ms": 12, "input": "x" * (MAX_TEXT + 50), "usage": {"prompt_tokens": 3}}
    span = _span(app, "uat", good)
    assert span.kind == "agent" and span.prompt_tokens == 3 and span.input.endswith("[50 more characters]")
    assert _span(app, "uat", good | {"kind": "weird"}).kind == "span"
    assert _span(app, "uat", good | {"span_id": "../etc"}) is None            # ids are plain hex/alnum
    assert _span(app, "uat", good | {"start": "soon"}) is None


@requires_agentcore_api
def test_an_app_uses_global_or_its_own_organisations_guardrails():
    from agentcore.api.coded_app_llm import _guardrail_usable

    org, dept = uuid4(), uuid4()
    app = SimpleNamespace(org_id=org, dept_id=dept)

    def guard(**kw):
        return SimpleNamespace(**({"status": "active", "visibility": "public", "org_id": None, "dept_id": None,
                                   "public_dept_ids": None} | kw))

    assert _guardrail_usable(guard(), app)                                     # global
    assert _guardrail_usable(guard(org_id=org, dept_id=dept), app)
    assert not _guardrail_usable(guard(org_id=uuid4()), app)                   # another organisation's
    assert not _guardrail_usable(guard(status="draft"), app)
    assert not _guardrail_usable(guard(visibility="private"), app)
