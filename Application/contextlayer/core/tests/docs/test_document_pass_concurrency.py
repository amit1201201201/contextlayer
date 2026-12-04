"""The document pass runs its batches concurrently — in order, and bounded.

Batches are independent: each sends its own passages and gets its own JSON back,
and nothing in the prompt refers to another batch. Running them one after another
was pure wall-clock — a long manual selected down to a 60-passage budget is
fifteen sequential calls, measured as the dominant latency in a build.

Three properties make that safe to do, and each is a different failure:

* **Order.** Results assemble in batch order, never completion order. The pack
  feeds a content hash and a reviewer's diff, so order that depended on which
  network call returned first would make two identical runs produce different
  bundles and report it as a change.
* **Bounded.** Unbounded concurrency invites rate limiting, and a rate-limited
  batch does not fail loudly — it returns as a degraded batch, which is evidence
  the model never saw.
* **Isolation survives.** One slow or failing batch must still cost only itself.
"""
from __future__ import annotations

import json
import threading
import time
import uuid

from app.graph.ontology_engine import documents as D
from app.graph.ontology_engine.profile import EstateProfile, Passage


def _profile(n):
    p = EstateProfile(lake_id=uuid.uuid4(), product_id=uuid.uuid4())
    p.passages = [
        Passage(id=f"p{i}", text=f"Clause {i} states an obligation.", document="manual")
        for i in range(n)
    ]
    return p


def _record(batch_marker):
    return json.dumps({"records": [
        {"kind": "glossary_term", "title": batch_marker,
         "statement": "a definition", "passage_id": "p0", "quote": "q"}
    ]})


class TestOrder:
    def test_records_arrive_in_batch_order_not_completion_order(self):
        """The load-bearing property.

        The first batch is made the SLOWEST, so completion order is the reverse
        of submission order. If the result followed completion, the assertion
        below flips — and every re-run would produce a different bundle.
        """
        seen = []

        def complete(prompt):
            i = prompt.count("Clause")          # not meaningful; keep it simple
            marker = prompt.split("Clause ")[1].split(" ")[0]
            # Earlier batches sleep longer, so they finish last.
            time.sleep(max(0, (8 - int(marker)) * 0.02))
            seen.append(marker)
            return _record(f"batch-{marker}")

        out = D.propose_from_documents(complete, _profile(24), [], per_call=4)
        titles = [r["title"] for r in out["records"]]
        assert titles == sorted(titles, key=lambda t: int(t.split("-")[1])), (
            f"records came back in completion order: {titles}"
        )

    def test_one_batch_takes_the_sequential_path_unchanged(self):
        calls = []
        D.propose_from_documents(
            lambda p: calls.append(p) or _record("only"), _profile(3), [], per_call=4)
        assert len(calls) == 1


class TestBounded:
    def test_concurrency_never_exceeds_the_cap(self):
        live = 0
        peak = 0
        lock = threading.Lock()

        def complete(prompt):
            nonlocal live, peak
            with lock:
                live += 1
                peak = max(peak, live)
            time.sleep(0.05)
            with lock:
                live -= 1
            return _record("x")

        D.propose_from_documents(complete, _profile(80), [], per_call=4)
        assert peak <= D.MAX_CONCURRENT_BATCHES, (
            f"{peak} simultaneous calls against a cap of "
            f"{D.MAX_CONCURRENT_BATCHES}; a provider answers that with rate "
            f"limits, which arrive as lost evidence"
        )

    def test_the_cap_is_a_small_number(self):
        """Stated, because 'concurrent' with no ceiling is how a build DDoSes
        its own model endpoint."""
        assert 1 < D.MAX_CONCURRENT_BATCHES <= 12

    def test_workers_never_exceed_the_batch_count(self):
        """Spinning up six threads for two batches is waste, not speed."""
        import inspect

        src = inspect.getsource(D.propose_from_documents)
        assert "min(max_workers, len(prompts))" in src


class TestIsolationSurvives:
    def test_one_failing_batch_costs_only_itself(self):
        def complete(prompt):
            if "Clause 4 " in prompt or "Clause 5 " in prompt:
                raise RuntimeError("provider hiccup")
            return _record("ok")

        out = D.propose_from_documents(complete, _profile(24), [], per_call=4)
        assert out["degraded_batches"] >= 1
        assert out["records"], "a failing batch took the whole pass with it"

    def test_a_model_outage_is_counted_not_raised(self):
        from app.graph.induct import ModelUnavailable

        def complete(prompt):
            raise ModelUnavailable("the induction model degraded")

        out = D.propose_from_documents(complete, _profile(12), [], per_call=4)
        assert out["records"] == []
        assert out["degraded_batches"] == 3, (
            "every batch degraded, and the count is how a partial read is "
            "stated rather than passed off as a complete one"
        )

    def test_unparseable_output_is_skipped_not_fatal(self):
        out = D.propose_from_documents(
            lambda p: "the model felt chatty today", _profile(8), [], per_call=4)
        assert out["records"] == []
        assert out["degraded_batches"] == 0, (
            "a parseable-but-empty response is not a degraded call; conflating "
            "them hides a real model outage behind a formatting quirk"
        )


class TestTheFenceStillHolds:
    def test_every_prompt_is_fenced_and_guarded(self):
        prompts = []
        D.propose_from_documents(
            lambda p: prompts.append(p) or _record("x"), _profile(16), [], per_call=4)
        assert len(prompts) == 4
        for p in prompts:
            assert "<<<" in p and ">>>" in p
            assert p.index("QUOTED SOURCE TEXT") < p.index("THE PASSAGES")

    def test_an_empty_corpus_returns_early_without_a_pool(self):
        p = EstateProfile(lake_id=uuid.uuid4(), product_id=uuid.uuid4())
        p.passages = [Passage(id="e", text="   ", document="d")]
        out = D.propose_from_documents(lambda x: _record("x"), p, [])
        assert out["records"] == []
        assert out["degraded_batches"] == 0


class TestDegradationIsExplained:
    """A count without a cause sends an operator to logs they may not have.

    Six degraded batches out of fifteen is 40% of a customer's evidence that
    never reached the model. "6 degraded" alone cannot distinguish a timeout
    from a rate limit from a content refusal — and those have opposite fixes.
    """

    def test_the_reason_travels_with_the_count(self):
        def complete(prompt):
            raise TimeoutError("read timed out")

        out = D.propose_from_documents(complete, _profile(12), [], per_call=4)
        assert out["degraded_batches"] == 3
        assert out["degraded_reasons"], "the count arrived with no cause"
        assert "TimeoutError" in out["degraded_reasons"][0]["reason"]
        assert out["degraded_reasons"][0]["batches"] == 3

    def test_identical_reasons_are_tallied_not_repeated(self):
        """Fifteen identical timeouts are one fact. A list of fifteen identical
        strings buries the one that differs."""
        def complete(prompt):
            raise TimeoutError("read timed out")

        out = D.propose_from_documents(complete, _profile(40), [], per_call=4)
        assert len(out["degraded_reasons"]) == 1
        assert out["degraded_reasons"][0]["batches"] == 10

    def test_distinct_reasons_are_kept_apart(self):
        calls = {"n": 0}

        def complete(prompt):
            calls["n"] += 1
            if calls["n"] % 2:
                raise TimeoutError("read timed out")
            raise ValueError("rate limited")

        out = D.propose_from_documents(complete, _profile(16), [], per_call=4,
                                       max_workers=1)
        kinds = {r["reason"].split(":")[0] for r in out["degraded_reasons"]}
        assert kinds == {"TimeoutError", "ValueError"}

    def test_the_batch_count_is_reported_so_a_rate_is_computable(self):
        """'6 degraded' means nothing without the denominator."""
        out = D.propose_from_documents(
            lambda p: _record("x"), _profile(20), [], per_call=4)
        assert out["batches"] == 5
        assert out["degraded_batches"] == 0

    def test_a_healthy_run_reports_no_reasons(self):
        out = D.propose_from_documents(
            lambda p: _record("x"), _profile(12), [], per_call=4)
        assert out["degraded_reasons"] == []
