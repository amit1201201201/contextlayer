"""Telling somebody WHY a graph is empty, and not telling them something false.

An empty records layer looks identical in Neo4j whether extraction failed, was
switched off, or had nothing to read. Only the run knows which, so the run has to
say — and when it says the wrong one, it sends somebody to redo work that was
already correct.

Both bugs here were found in a real run: a rate-limited build reported that the
ontology did not describe the corpus, and the pipeline reported the whole thing
as a success while the graph held nothing but its own schema.
"""

from __future__ import annotations

import inspect
import re

from app.graph import graph_build, graph_pipeline


class TestAnEmptyExtractionExplainsItself:
    def test_a_rate_limited_run_does_not_blame_the_ontology(self) -> None:
        """The regression this file exists for.

        Every batch exhausted its retries against a 429, so the text was never
        read. Saying "nothing matched the frozen ontology" claims knowledge of a
        comparison that never happened, and points at the one artifact the
        person had already got right.
        """
        source = inspect.getsource(graph_build)
        blame = source.index("Nothing in the text matched the frozen ontology")
        guard = source.index("if len(failed) >= len(batches):")
        assert guard < blame, (
            "the all-batches-failed case must be decided BEFORE the ontology "
            "is blamed"
        )

    def test_the_transient_case_says_to_wait_rather_than_to_rewrite(self) -> None:
        source = inspect.getsource(graph_build)
        assert "rate-limited" in source
        assert "quota window" in source

    def test_a_recorded_reason_is_judged_the_same_way_as_a_live_one(self) -> None:
        """`failed` keeps strings; the exception is long gone by then."""
        assert graph_build._is_transient_text("HTTP 429 rate limit exceeded")
        assert graph_build._is_transient_text("503 temporarily unavailable")
        assert not graph_build._is_transient_text("could not parse the response")

    def test_a_genuine_no_match_still_points_at_the_ontology(self) -> None:
        """The other half. When batches DID come back and recognised nothing,
        the ontology really is the thing to look at."""
        source = inspect.getsource(graph_build)
        assert "The model read the passages and recognised none" in source


class TestTheBuildReportsWhatItActuallyProduced:
    """`ok: True` with an empty graph is how somebody ends up asking why only
    their ontology is in Neo4j."""

    def test_a_documents_only_product_that_lost_its_records_is_schema_only(
        self,
    ) -> None:
        source = inspect.getsource(graph_pipeline.build)
        assert '"schema_only"' in source
        assert "documents_only" in source

    def test_a_database_backed_product_is_only_partial_not_schema_only(self) -> None:
        """Context standing alone IS the design for a database: the graph holds
        what the estate means and the rows stay in the source. Calling that
        `schema_only` would cry wolf on the product's normal outcome."""
        source = inspect.getsource(graph_pipeline.build)
        assert '"partial"' in source
        # `documents_only` gates schema_only, so a structured source cannot reach it.
        assert 'inventory.get("structured")' in source

    def test_the_verdict_travels_to_the_screen(self) -> None:
        """Neo4j cannot tell you why a layer is missing, so the read-back has to
        carry what the last build concluded."""
        from app.api import graph_build_routes

        source = inspect.getsource(graph_build_routes.read_graph)
        assert '"status"' in source
        assert '"records_note"' in source

    def test_status_is_stored_with_the_build_not_recomputed(self) -> None:
        source = inspect.getsource(graph_pipeline.build)
        stats_at = source.index('"status": status')
        persist_at = source.index("UPDATE helix_graph_ontologies")
        assert stats_at < persist_at, "status must be part of the persisted stats"


def test_every_stage_failure_is_reported_with_a_cause() -> None:
    """No stage may announce a failure the operator cannot act on."""
    for mod in (graph_build, graph_pipeline):
        source = inspect.getsource(mod)
        for call in re.findall(r'say\(\{[^}]*"state": "failed"[^}]*\}', source):
            assert '"why"' in call, f"{mod.__name__} reports a failure blind: {call}"
