"""Token counts arrive on every response and were thrown away.

`Completion` has always carried `prompt_tokens`, `completion_tokens`,
`latency_ms` and `model_name`. Every consumer ended at `return out.text or ""`,
so the platform had token BUDGETS and no token ACCOUNTING — it could refuse a
call for being too large and could not say what a build had cost.

The review named it precisely: *"These are controls and raw ingredients, not
FinOps."* What was missing was not measurement but somewhere to put it, keyed to
Helix's own nouns — lake, product, build job, stage — rather than to a provider's
invoice, which can never answer "what did building this product cost?".
"""

from __future__ import annotations

import ast
import inspect
import textwrap


def _body(fn) -> str:
    src = textwrap.dedent(inspect.getsource(fn))
    tree = ast.parse(src)
    node = tree.body[0]
    if (node.body and isinstance(node.body[0], ast.Expr)
            and isinstance(node.body[0].value, ast.Constant)
            and isinstance(node.body[0].value.value, str)):
        node.body = node.body[1:]
    return ast.unparse(tree)


class _Completion:
    """Stands in for `model.client.Completion` without a provider."""

    def __init__(self, **kw):
        self.text = kw.get("text", "ok")
        self.model_name = kw.get("model_name", "gpt-5-mini")
        self.prompt_tokens = kw.get("prompt_tokens", 100)
        self.completion_tokens = kw.get("completion_tokens", 50)
        self.latency_ms = kw.get("latency_ms", 900)
        self.fallback_reason = kw.get("fallback_reason")
        self.raw = kw.get("raw", {})


class TestTheSeamRecords:
    def test_the_one_completion_closure_buffers_every_call(self):
        """Nine call sites reach this closure. A second writer elsewhere would
        be a second thing to forget, and an accounting table that is right
        except for one caller is not an accounting table."""
        from app.graph import induct

        src = inspect.getsource(induct.completer)
        assert "sink.append(" in src
        assert "usage_sink" in src

    def test_the_closure_writes_nothing_itself(self):
        """It is called from three threads by the ontology engine. A
        SQLAlchemy session written from several threads corrupts — far worse
        than being slow. The first version of this wrote the row inline and
        the suite caught it; this keeps that lesson."""
        import textwrap

        from app.graph import induct

        tree = ast.parse(textwrap.dedent(inspect.getsource(induct.completer)))
        inner = next(n for n in ast.walk(tree)
                     if isinstance(n, ast.FunctionDef) and n.name == "_complete")
        code = ast.unparse(inner)
        assert "scoped" not in code and "session" not in code

    def test_a_degraded_call_is_buffered_before_it_raises(self):
        """A degraded call still cost money — the provider billed for whatever
        was produced before it stopped — so recording only successes understates
        spend at exactly the moment something is going wrong."""
        from app.graph import induct

        src = inspect.getsource(induct.completer)
        assert src.index("sink.append(") < src.index("raise ModelUnavailable")

    def test_the_causal_keys_are_accepted(self):
        from app.graph import induct

        params = inspect.signature(induct.completer).parameters
        for key in ("lake_id", "product_id", "job_id"):
            assert key in params

    def test_they_are_optional(self):
        """A completion from a console has no job and a lake-level call has no
        product. Forcing a caller to supply one produces an invented key, which
        is worse for accounting than a null."""
        from app.graph import induct

        params = inspect.signature(induct.completer).parameters
        for key in ("lake_id", "product_id", "job_id"):
            assert params[key].default is None

    def test_the_ontology_engine_attributes_its_calls(self):
        """Synthesis is the largest single model cost in a build.

        This asserted the exact source text
        ``completer_for(scoped, lake_id=lake_id, product_id=product_id)``,
        which pinned the argument list closed: it passed for as long as the
        engine did NOT thread its job through, so it enforced the very defect
        it was written to prevent. 121 recorded calls and 463k tokens carried a
        NULL job before anyone noticed, because the test guarding attribution
        was green the whole time.

        Assert the three scopes reach the call. How they are spelled, and what
        else travels with them, is not this test's business.
        """
        import ast
        import inspect
        import textwrap

        from app.graph.ontology_engine import engine

        tree = ast.parse(textwrap.dedent(inspect.getsource(engine.synthesize)))
        calls = [
            n for n in ast.walk(tree)
            if isinstance(n, ast.Call)
            and getattr(n.func, "attr", None) == "completer_for"
        ]
        assert calls, "the engine no longer resolves a completer"

        for want in ("lake_id", "product_id", "job_id"):
            assert any(k.arg == want for c in calls for k in c.keywords), (
                f"completer_for is called without {want}, so every model call "
                f"it makes lands in the ledger unattributable by {want}"
            )

    def test_the_engine_flushes_after_the_concurrent_section(self):
        """The first safe point to write: the three passes have finished, so
        the session belongs to the caller alone again."""
        from app.graph.ontology_engine import engine

        body = _body(engine.synthesize)
        assert "flush(scoped, complete" in body
        assert body.index("ThreadPoolExecutor") < body.index("flush(scoped, complete")


class TestRecordingNeverBreaksTheCall:
    def test_a_ledger_failure_is_logged_not_raised(self):
        """A model call that succeeded and whose bookkeeping row did not land is
        an under-count. A model call rolled back because its bookkeeping row
        failed is lost work."""
        from app.model import usage

        body = _body(usage.flush)
        assert "except Exception" in body
        assert "log.warning" in body

    def test_an_empty_buffer_is_a_no_op(self):
        """A caller that made no model calls must not need a session."""
        from app.model import usage

        def nothing(_):
            return ""

        assert usage.flush(None, nothing) == 0

    def test_draining_is_destructive_so_a_reflush_cannot_double_count(self):
        """Rows leave the buffer before any write is attempted, so even a
        failing write cannot queue them for a duplicate second pass — and a
        caller that flushes in a `finally` after already flushing does not
        bill the same call twice.

        Behavioural, not textual: `session` here raises on every write, which
        is also the harsher case — the buffer must still be emptied.
        """
        from app.model import usage

        class _Boom:
            def execute(self, *a, **k):
                raise RuntimeError("no database in this test")

        class _Scoped:
            session = _Boom()

        def fn(_):
            return ""

        fn.usage_sink = [{"slot": "graph.induct"}, {"slot": "graph.induct"}]

        first = usage.flush(_Scoped(), fn)
        assert first == 0, "every write failed, so nothing was recorded"
        assert fn.usage_sink == [], "the buffer must be drained regardless"
        assert usage.flush(_Scoped(), fn) == 0, "a second flush finds nothing"

    def test_outcome_distinguishes_three_states(self):
        from app.model import usage

        body = _body(usage._write)
        for state in ("'ok'", "'degraded'", "'failed'"):
            assert state in body


class TestPricingHappensOnRead:
    def test_no_price_is_stored(self):
        """A rate changes without a code change. Multiplying at write time
        freezes one day's price into a permanent row and makes a later
        correction impossible."""
        import pathlib

        mig = pathlib.Path(
            "alembic/versions/20260816_0036_model_call_ledger.py"
        ).read_text(encoding="utf-8")
        # COLUMN NAMES, not raw text: the migration explains in prose why
        # costing happens on read, and matching the word "cost" anywhere found
        # that explanation instead of a column.
        create = mig[mig.index("CREATE TABLE"):mig.index(");", mig.index("CREATE TABLE"))]
        columns = [
            ln.strip().split()[0].lower()
            for ln in create.splitlines()[1:]
            if ln.strip() and not ln.strip().startswith("--")
        ]
        priced = [c for c in columns if "cost" in c or "price" in c or "usd" in c]
        assert not priced, f"a stored price cannot be corrected later: {priced}"
        assert "prompt_tokens" in columns and "completion_tokens" in columns

    def test_the_longest_matching_fragment_wins(self):
        """`gpt-5-mini` must not be priced as `gpt-5` — that overstates a mini
        model eightfold, and a shortest-match rule would make the answer depend
        on declaration order."""
        from app.model.usage import rate_for

        mini = rate_for("gpt-5-mini")
        full = rate_for("gpt-5")
        assert mini is not None and full is not None
        assert mini[0] < full[0]

    def test_a_deployment_suffixed_name_still_matches(self):
        """Deployments are routinely named `prod-gpt-4o-mini-eastus`."""
        from app.model.usage import rate_for

        assert rate_for("prod-gpt-4o-mini-eastus") == rate_for("gpt-4o-mini")

    def test_an_unknown_model_is_not_guessed(self):
        from app.model.usage import rate_for

        assert rate_for("some-private-llama") is None
        assert rate_for(None) is None

    def test_unpriced_models_are_named_not_folded_into_zero(self):
        """A model with no rate contributes zero to a sum, and a zero that means
        'unknown' reads as 'free'."""
        from app.model import usage

        body = _body(usage.summarise)
        assert "unpriced_models" in body


class TestReasoningTokensAreCounted:
    def test_they_have_their_own_column(self):
        """Reasoning tokens are billed as completion tokens and are NOT visible
        in the text, so a build whose cost tripled with no output change is
        otherwise unexplainable."""
        import pathlib

        mig = pathlib.Path(
            "alembic/versions/20260816_0036_model_call_ledger.py"
        ).read_text(encoding="utf-8")
        assert "reasoning_tokens" in mig

    def test_they_are_read_off_the_response(self):
        from app.graph import induct

        assert "completion_tokens_details" in _body(induct._reasoning_tokens)

    def test_a_response_without_them_does_not_break(self):
        """Not every provider reports the field."""
        from app.graph import induct

        class Bare:
            raw = {}

        assert induct._reasoning_tokens(Bare()) == 0
        assert induct._reasoning_tokens(object()) == 0


class TestTheBreakdownIsActionable:
    def test_it_groups_by_slot(self):
        """'Synthesis is 80% of a build' is a decision somebody can act on.
        'This org used four million tokens' is not."""
        from app.model import usage

        assert "GROUP BY slot" in _body(usage.summarise)

    def test_it_can_scope_to_a_product_a_job_or_a_lake(self):
        from app.model import usage

        params = inspect.signature(usage.summarise).parameters
        for key in ("product_id", "job_id", "lake_id"):
            assert key in params

    def test_the_estimate_says_it_is_one(self):
        from app.model import usage

        assert "estimates" in _body(usage.summarise)

    def test_the_route_exists(self):
        from app.api import product_routes

        src = inspect.getsource(product_routes)
        assert '"/products/{product_id}/cost"' in src

    def test_the_window_is_bounded(self):
        """An unbounded window is a full table scan on a route anybody can
        call."""
        from app.api import product_routes

        src = inspect.getsource(product_routes.product_cost)
        assert "min(max(days, 1), 90)" in src


class TestTheTableIsTenantIsolated:
    def test_tenancy_is_applied_to_the_new_table(self):
        """A NEW table applies tenancy; migration 0035 added columns to an
        existing one and must NOT re-create a policy that already exists.
        Getting this backwards fails the migration with DuplicateObject."""
        import pathlib

        mig = pathlib.Path(
            "alembic/versions/20260816_0036_model_call_ledger.py"
        ).read_text(encoding="utf-8")
        assert "helix_apply_tenancy('helix_model_calls')" in mig
        assert "helix_reconcile_grants()" in mig

    def test_writes_use_the_session_org(self):
        """Never a caller-supplied org id."""
        from app.model import usage

        assert "helix_current_org()" in _body(usage._write)

    def test_reads_are_org_scoped(self):
        from app.model import usage

        assert "org_id = helix_current_org()" in _body(usage.summarise)
