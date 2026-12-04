"""A fixed budget of 60 meant most of a large corpus was never opened.

`profile.build` took `max_passages: int = 60` and neither call site overrode it.
The router then computes `share = max(1, budget // n_documents)`, so on a
1,000-document corpus:

* `share = max(1, 60 // 1000) = 1`;
* documents are visited shortest-first, so the 60 SHORTEST get one passage each;
* `spare` reaches zero, every remaining document gets `allowance = 0`;
* the top-up sweep is guarded by `if spare > 0` and never runs.

**940 of 1,000 documents contributed nothing**, and the ontology was proposed as
though they did not exist. Measured before the fix, on exactly that shape.

Two changes, and the second matters as much as the first: the budget now scales
with the corpus so every document is at least seen, and a document that
contributed nothing is NAMED — previously "940 files were never opened" and "a
few long files were trimmed" produced the same shape of report.
"""

from __future__ import annotations


def _corpus(n_docs: int, per_doc: int = 8):
    return [
        {"id": f"{d}-{i}", "document": f"policy_{d:05d}.pdf",
         "ordinal": i, "heading_path": ["Section"]}
        for d in range(n_docs)
        for i in range(per_doc)
    ]


def _budget_for(n_docs: int) -> int:
    from app.graph.ontology_engine.profile import (
        DEFAULT_PASSAGE_BUDGET,
        MAX_PASSAGE_BUDGET,
    )

    return min(MAX_PASSAGE_BUDGET, max(DEFAULT_PASSAGE_BUDGET, n_docs))


class TestEveryDocumentIsSeen:
    def test_the_thousand_document_corpus_no_longer_loses_most_of_itself(self):
        """THE finding. 940 of 1,000 documents contributed zero passages."""
        from app.docs import router

        items = _corpus(1000)
        out = router.plan(items, budget=_budget_for(1000), complete=None,
                          use_pageindex=False)
        assert out["documents_unread"] == 0

    def test_the_old_fixed_budget_still_reproduces_the_defect(self):
        """Guards the diagnosis, not just the fix: if this ever stops failing,
        the router changed and the budget reasoning needs revisiting."""
        from app.docs import router

        out = router.plan(_corpus(1000), budget=60, complete=None,
                          use_pageindex=False)
        assert out["documents_unread"] == 940

    def test_a_small_corpus_is_unchanged(self):
        """A handful of documents must not pay for machinery a thousand need."""
        from app.graph.ontology_engine.profile import DEFAULT_PASSAGE_BUDGET

        assert _budget_for(11) == DEFAULT_PASSAGE_BUDGET
        assert _budget_for(60) == DEFAULT_PASSAGE_BUDGET

    def test_the_budget_grows_with_the_corpus(self):
        assert _budget_for(500) == 500
        assert _budget_for(1000) == 1000

    def test_it_is_capped(self):
        """A budget that grew without bound would turn one build into an
        unbounded model spend."""
        from app.graph.ontology_engine.profile import MAX_PASSAGE_BUDGET

        assert _budget_for(100_000) == MAX_PASSAGE_BUDGET

    def test_an_explicit_budget_still_wins(self):
        """The parameter remains, for callers that genuinely know better."""
        import inspect

        from app.graph.ontology_engine import profile

        assert inspect.signature(profile.build).parameters["max_passages"].default is None


class TestUnreadDocumentsAreNamed:
    def test_the_count_is_reported(self):
        """A document with `selected: 0` and one read in full both appear in
        `selections`; the summary counted only PASSAGES, so the two cases were
        indistinguishable."""
        from app.docs import router

        out = router.plan(_corpus(1000), budget=60, complete=None,
                          use_pageindex=False)
        assert out["documents_unread"] == 940

    def test_they_are_named_not_just_counted(self):
        """A reviewer needs to know WHICH policies went unread."""
        from app.docs import router

        out = router.plan(_corpus(1000), budget=60, complete=None,
                          use_pageindex=False)
        assert out["unread_sample"]
        assert all(n.endswith(".pdf") for n in out["unread_sample"])

    def test_the_sample_is_bounded(self):
        """A list of a thousand filenames inside a summary is not a report."""
        from app.docs import router

        out = router.plan(_corpus(1000), budget=60, complete=None,
                          use_pageindex=False)
        assert len(out["unread_sample"]) <= 20

    def test_the_note_leads_with_the_worse_finding(self):
        """Unread is categorically worse than trimmed, and was previously
        reported in the same breath."""
        from app.docs import router

        out = router.plan(_corpus(1000), budget=60, complete=None,
                          use_pageindex=False)
        assert out["note"].startswith("940 of 1000 document(s) contributed NO")

    def test_a_fully_covered_corpus_says_so_and_names_nothing(self):
        """A warning that always appears is a warning nobody reads."""
        from app.docs import router

        out = router.plan(_corpus(3, per_doc=2), budget=60, complete=None,
                          use_pageindex=False)
        assert out["documents_unread"] == 0
        assert out["unread_sample"] == []
        assert "contributed NO passages" not in out["note"]

    def test_past_the_ceiling_it_still_reports_honestly(self):
        """The cap is a real limit and must read as one rather than as a
        complete answer."""
        from app.docs import router

        n = 2000
        out = router.plan(_corpus(n, per_doc=4), budget=_budget_for(n),
                          complete=None, use_pageindex=False)
        assert out["documents_unread"] > 0
        assert "contributed NO passages at all" in out["note"]


class TestTrimmingIsStillDistinctFromNotReading:
    def test_a_trimmed_document_is_not_counted_as_unread(self):
        """It contributed evidence; some of it did not fit. That is a different
        and much less serious fact."""
        from app.docs import router

        out = router.plan(_corpus(2, per_doc=100), budget=60, complete=None,
                          use_pageindex=False)
        assert out["documents_unread"] == 0
        assert out["dropped"] > 0
