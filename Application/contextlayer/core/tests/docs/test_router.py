"""Short documents whole, long documents selected — and nothing dropped silently.

The defect this replaced was `ORDER BY p.ordinal LIMIT 60` over a whole corpus.
`ordinal` is a passage's position within its OWN document, so that took the
opening chunks of every document: a long policy contributed its cover page and
table of contents while every obligation in it was dropped, and the stage
reported the same numbers either way.

The first test here is that defect, written as the thing that must not happen
again. The rest hold the properties the fix depends on — fairness across
documents, determinism, and saying out loud what did not fit.
"""

from __future__ import annotations

import json

import pytest

from app.docs import router


def _corpus(**docs):
    """`{"policy": 40, "memo": 3}` -> passages with realistic heading paths."""
    out = []
    for doc, n in docs.items():
        for i in range(n):
            out.append({
                "id": f"{doc}-{i}",
                "document": doc,
                "ordinal": i,
                # A section every five passages, so a long document has a real
                # outline and a short one is mostly one section.
                "heading_path": [f"{doc} §{i // 5}"],
            })
    return out


class TestTheDefect:
    def test_a_long_document_is_not_reduced_to_its_opening(self):
        """The whole reason this module exists.

        Taking the first N chunks of a 60-passage policy reaches section 0 and
        nothing else. The obligations are in section 8.
        """
        plan = router.plan(_corpus(policy=60), budget=12)
        chosen = plan["passage_ids"]

        opening_only = all(int(pid.split("-")[1]) < 12 for pid in chosen)
        assert not opening_only, (
            "selection returned only the opening chunks — the exact behaviour "
            "of ORDER BY ordinal LIMIT N that this replaced"
        )
        sections = {int(pid.split("-")[1]) // 5 for pid in chosen}
        assert len(sections) >= 8, (
            f"reached only {len(sections)} section(s) of 12; breadth over the "
            f"document's own outline is the point"
        )

    def test_one_long_document_does_not_starve_the_others(self):
        """The failure the naive fix arrives at more slowly.

        Spending the budget in document order lets the first long document
        consume it and leaves the rest absent — silently, again.
        """
        plan = router.plan(_corpus(long_a=100, long_b=100, memo=2), budget=30)
        docs = {pid.rsplit("-", 1)[0] for pid in plan["passage_ids"]}
        assert docs == {"long_a", "long_b", "memo"}, (
            f"only {docs} reached the model"
        )

    def test_a_short_document_is_never_partially_read(self):
        """If it fits, send it whole — any selection over it can only lose."""
        plan = router.plan(_corpus(memo=4, note=3), budget=40)
        assert len(plan["passage_ids"]) == 7
        assert plan["strategy"] == router.STRATEGY_WHOLE
        assert plan["dropped"] == 0


class TestHonesty:
    def test_what_did_not_fit_is_stated(self):
        """The truncation was invisible because nothing carried it out of the
        query. A corpus that did not fit is a fact about the evidence the model
        saw."""
        plan = router.plan(_corpus(policy=100), budget=10)
        assert plan["dropped"] == 90
        assert "did not fit" in plan["note"]
        assert "90" in plan["note"]

    def test_a_corpus_that_fits_says_so_rather_than_staying_silent(self):
        plan = router.plan(_corpus(memo=3), budget=50)
        assert plan["dropped"] == 0
        assert "every passage fitted" in plan["note"]

    def test_per_document_coverage_is_reported(self):
        plan = router.plan(_corpus(policy=60), budget=12)
        sel = plan["selections"][0]
        assert sel["sections_total"] == 12
        assert 0 < sel["sections_covered"] <= 12
        assert sel["dropped"] == 60 - sel["selected"]

    def test_an_empty_corpus_is_not_an_error(self):
        plan = router.plan([], budget=10)
        assert plan["passage_ids"] == []
        assert "no passages" in plan["note"]


class TestDeterminism:
    def test_the_same_corpus_produces_the_same_plan(self):
        """The old query had no tie-break on a non-unique `ordinal`, so which
        documents survived could change between runs — in a stage whose output
        feeds a content hash."""
        c = _corpus(a=30, b=30, c=5)
        assert router.plan(c, budget=20)["passage_ids"] == \
               router.plan(c, budget=20)["passage_ids"]

    def test_input_order_does_not_change_the_plan(self):
        c = _corpus(a=30, b=30, c=5)
        assert router.plan(c, budget=20)["passage_ids"] == \
               router.plan(list(reversed(c)), budget=20)["passage_ids"]


class TestBudget:
    def test_the_budget_is_never_exceeded(self):
        for budget in (1, 5, 13, 60):
            plan = router.plan(_corpus(a=40, b=40, c=9), budget=budget)
            assert len(plan["passage_ids"]) <= budget

    def test_a_budget_of_zero_selects_nothing_rather_than_everything(self):
        plan = router.plan(_corpus(a=10), budget=0)
        assert plan["passage_ids"] == []

    def test_spare_budget_goes_to_the_documents_that_were_cut(self):
        """A short document that needs three of its ten-passage share hands
        seven back, and the long document is where the missing evidence is."""
        plan = router.plan(_corpus(memo=2, policy=100), budget=20)
        policy = next(s for s in plan["selections"] if s["document"] == "policy")
        assert policy["selected"] > 10, (
            f"policy got {policy['selected']}; the memo's unused share was not "
            f"returned to the pool"
        )
        assert len(plan["passage_ids"]) <= 20


class TestPageIndex:
    """The model-reasoned descent over the outline.

    Every one of these holds a property that keeps a stochastic ranker safe to
    put in front of a build: it is opt-in, it is bounded, it never becomes the
    only path to a section, and it can never report a strategy it did not run.
    """

    def _long(self):
        return _corpus(manual=90)

    def test_it_is_off_unless_a_model_is_supplied(self):
        """No completer, no model call — selection stays deterministic and free."""
        out = router.plan(self._long(), budget=12, use_pageindex=True)
        assert out["strategy"] == router.STRATEGY_STRUCTURAL

    def test_it_is_off_by_default_even_with_a_model(self):
        out = router.plan(self._long(), budget=12, complete=lambda p: "[]")
        assert out["strategy"] == router.STRATEGY_STRUCTURAL

    def test_the_ranking_reorders_which_sections_are_reached_first(self):
        """The whole point: a budget too small for every section should spend
        itself on the sections the ranker judged richest."""
        corpus = self._long()
        sections = sorted({p["heading_path"][0] for p in corpus})
        preferred = sections[-3:]          # deliberately NOT the opening ones

        out = router.plan(
            corpus, budget=3, complete=lambda p: json.dumps(preferred),
            use_pageindex=True,
        )
        assert out["strategy"] == router.STRATEGY_PAGEINDEX
        reached = {int(pid.split("-")[1]) // 5 for pid in out["passage_ids"]}
        expected = {int(s.split("§")[1]) for s in preferred}
        assert reached == expected, (
            f"ranked sections {expected} but reached {reached}"
        )

    def test_a_section_the_ranker_ignored_is_still_reachable(self):
        """It must reorder, never truncate. A section the model overlooked
        becoming unreachable would make the ranker a silent filter."""
        corpus = self._long()
        sections = sorted({p["heading_path"][0] for p in corpus})
        out = router.plan(
            corpus, budget=60, complete=lambda p: json.dumps(sections[:2]),
            use_pageindex=True,
        )
        reached = {int(pid.split("-")[1]) // 5 for pid in out["passage_ids"]}
        assert len(reached) > 2, "unranked sections became unreachable"

    def test_a_hallucinated_section_is_dropped_not_followed(self):
        corpus = self._long()
        out = router.plan(
            corpus, budget=6,
            complete=lambda p: json.dumps(["a section that does not exist"]),
            use_pageindex=True,
        )
        # Nothing matched, so it must fall back and SAY structural.
        assert out["strategy"] == router.STRATEGY_STRUCTURAL
        assert len(out["passage_ids"]) == 6

    @pytest.mark.parametrize("bad", [
        lambda p: "not json at all",
        lambda p: "{}",
        lambda p: "[",
        lambda p: json.dumps({"sections": ["x"]}),
        lambda p: "",
    ])
    def test_unusable_output_degrades_to_structural_rather_than_failing(self, bad):
        out = router.plan(self._long(), budget=8, complete=bad, use_pageindex=True)
        assert out["strategy"] == router.STRATEGY_STRUCTURAL
        assert len(out["passage_ids"]) == 8

    def test_a_model_error_degrades_rather_than_failing_the_build(self):
        def boom(prompt):
            raise RuntimeError("model unavailable")

        out = router.plan(self._long(), budget=8, complete=boom, use_pageindex=True)
        assert out["strategy"] == router.STRATEGY_STRUCTURAL

    def test_it_costs_exactly_one_model_call_per_document(self):
        """Latency is the constraint. A recursive descent over a long manual is
        dozens of round trips; the outline fits in one prompt."""
        calls = []

        def counting(prompt):
            calls.append(prompt)
            return "[]"

        router.plan(_corpus(a=90, b=90, c=90), budget=30,
                    complete=counting, use_pageindex=True)
        assert len(calls) == 3, f"{len(calls)} calls for 3 documents"

    def test_the_prompt_carries_the_outline_not_the_text(self):
        """What keeps it bounded regardless of document length."""
        seen = {}

        def capture(prompt):
            seen["p"] = prompt
            return "[]"

        router.plan(self._long(), budget=8, complete=capture, use_pageindex=True)
        assert "chunk(s)" in seen["p"]
        assert len(seen["p"]) < 4000, "the prompt scales with sections, not pages"

    def test_a_short_document_never_pays_for_a_ranking(self):
        calls = []
        router.plan(_corpus(memo=4), budget=20,
                    complete=lambda p: calls.append(p) or "[]", use_pageindex=True)
        assert calls == []

    def test_a_document_with_few_sections_is_not_worth_a_call(self):
        """Below the floor, breadth reaches nearly every section anyway."""
        flat = [
            {"id": f"x-{i}", "document": "x", "ordinal": i,
             "heading_path": [f"§{i // 30}"]}          # 3 sections over 90 chunks
            for i in range(90)
        ]
        calls = []
        out = router.plan(flat, budget=10,
                          complete=lambda p: calls.append(p) or "[]",
                          use_pageindex=True)
        assert calls == []
        assert out["strategy"] == router.STRATEGY_STRUCTURAL


class TestUnstructuredDocuments:
    def test_a_document_with_no_headings_degrades_to_reading_it_in_order(self):
        """Not a special case — the right behaviour. Breadth over one section is
        sequential reading."""
        flat = [
            {"id": f"x-{i}", "document": "x", "ordinal": i, "heading_path": []}
            for i in range(40)
        ]
        plan = router.plan(flat, budget=5)
        assert plan["passage_ids"] == ["x-0", "x-1", "x-2", "x-3", "x-4"]


class TestWiring:
    def test_the_engine_profile_no_longer_orders_a_corpus_by_ordinal(self):
        """Source-level, because the defect was a property of the SQL."""
        import inspect

        from app.graph.ontology_engine import profile

        src = inspect.getsource(profile.build)
        assert "router.plan" in src, "the profile must route, not truncate"
        assert "LIMIT :lim" not in src, (
            "the corpus-wide LIMIT is back; it takes the opening chunks of "
            "every document"
        )

    def test_the_build_reports_what_it_could_not_read(self):
        import inspect

        from app.graph.ontology_engine import engine

        assert "passage_plan" in inspect.getsource(engine.synthesize)
