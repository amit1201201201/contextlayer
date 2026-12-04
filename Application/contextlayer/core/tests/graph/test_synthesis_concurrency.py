"""Metrics and documents run concurrently, after entities. Relationships waits.

The original design ran all three together: each read the entity list from step
one and none read another's output, so serialising them bought nothing and cost
three model calls of wall-clock.

**Relationships was moved out of that group deliberately.** Running it
concurrently meant it closed over the SCHEMA entity list, while document-derived
entities are merged in after the barrier — so a document entity could never be
an endpoint, by construction. On the reference product that left every one of
the 25 business relationships sourced from a foreign key and the three
document-derived entities at degree 0 for ever. Relationships now runs after the
document pass and is handed both its entities and its passages.

Entities stays sequential and must: everything below is meaningless without it.

What these hold is that the reordering did not cost correctness — the dependency
is still respected, the reported stage order is still the pipeline's order, and
one pass failing still cannot take the others down.
"""
from __future__ import annotations

import inspect
import re


class TestTheDependencyIsRespected:
    def test_entities_is_not_inside_the_pool(self):
        """Relationships and metrics take `proposed_entities` as an argument, so
        starting them alongside entities would pass an empty list."""
        from app.graph.ontology_engine import engine

        src = inspect.getsource(engine.synthesize)
        ent = src.index("passes.propose_entities")
        pool = src.index("ThreadPoolExecutor")
        assert ent < pool, "entities must complete before the pool opens"

    def test_the_two_independent_passes_are_submitted_together(self):
        from app.graph.ontology_engine import engine

        src = inspect.getsource(engine.synthesize)
        for fn in ("_metrics", "_documents"):
            assert f"pool.submit(_safe, {fn}" in src

    def test_relationships_runs_after_the_documents_pass(self):
        """The whole point of the reordering. Submitted into the pool, this
        pass cannot see a single document-derived entity."""
        from app.graph.ontology_engine import engine

        src = inspect.getsource(engine.synthesize)
        assert "pool.submit(_safe, _relationships" not in src, (
            "relationships must not run concurrently with documents — it would "
            "close over the schema entity list again"
        )
        pool_end = src.index("doc_raw = f_doc.result()")
        rel_call = src.index("_relationships(rel_entities)")
        assert pool_end < rel_call, "relationships must wait for the documents"

    def test_relationships_is_offered_the_document_entities(self):
        """Not merely ordered after — actually handed them."""
        from app.graph.ontology_engine import engine

        src = inspect.getsource(engine.synthesize)
        assert "rel_entities" in src
        assert "doc_entity_names" in src

    def test_the_pool_is_sized_to_the_work(self):
        """Two independent passes: more threads than work is waste, fewer
        leaves the win on the table.

        The ceiling used to be the literal `max_workers=2`. It is now
        `min(2, pace)` -- still two for any model that will take two, and one
        for a rate-limited free tier, where a second in-flight request buys
        nothing and costs a 429. The bound is what matters, so that is what is
        asserted; the literal was only ever a proxy for it.
        """
        from app.graph.ontology_engine import engine

        src = inspect.getsource(engine.synthesize)
        assert "min(2, pacing.pace_of(complete).max_concurrency)" in src, (
            "the pool is no longer bounded at two independent passes"
        )

    def test_the_pool_narrows_on_a_rate_limited_model(self):
        """A free tier is rate-limited, and this pool MULTIPLIES the document
        pass's own fan-out -- two here and six there is seven requests on one
        key. See `model/pacing.py`."""
        from app.model import pacing

        assert pacing.pace_for("x:free", "openrouter").max_concurrency == 1
        assert min(2, pacing.pace_for("x:free", "openrouter").max_concurrency) == 1
        assert min(2, pacing.pace_for("gpt-5-mini", "openai").max_concurrency) == 2


class TestReportingIsUnchanged:
    def test_stages_are_reported_in_pipeline_order(self):
        """Completion order is now non-deterministic. The narration a person
        reads must not be — a build whose stage list reshuffles run to run
        cannot be compared with the last one."""
        from app.graph.ontology_engine import engine

        src = inspect.getsource(engine.synthesize)
        order = re.findall(r'"stage": "(\w+)"', src)
        assert order == ["entities", "relationships", "metrics", "documents",
                         "predicates"]


class TestFailureIsolation:
    def test_every_concurrent_pass_is_wrapped(self):
        """A raised exception inside a worker surfaces at `.result()` and would
        take the completed passes with it. Documents already had this ('belt as
        well as braces'); concurrency makes it necessary for all three."""
        from app.graph.ontology_engine import engine

        src = inspect.getsource(engine.synthesize)
        assert src.count("pool.submit(_safe,") == 2
        # Relationships left the pool but kept the wrapper: it can still raise,
        # and it now runs after two passes whose results would be lost with it.
        assert '_safe(lambda: _relationships(' in src

    def test_a_failed_pass_reports_its_error_rather_than_vanishing(self):
        from app.graph.ontology_engine import engine

        src = inspect.getsource(engine.synthesize)
        assert 'rel_raw.get("error")' in src
        assert 'met_raw.get("error")' in src

    def test_a_failed_documents_pass_still_yields_a_records_key(self):
        """Downstream reads `doc_raw['records']` unconditionally; an error dict
        without it would turn one pass failing into a KeyError for the run."""
        from app.graph.ontology_engine import engine

        src = inspect.getsource(engine.synthesize)
        assert '"records" not in doc_raw' in src


class TestTheCompleterIsSafeToShare:
    def test_the_completer_closure_holds_no_session(self):
        """The whole scheme rests on this. A completer that touched a
        SQLAlchemy session from three threads would corrupt it, which is far
        worse than being slow."""
        import ast
        import textwrap

        from app.graph import induct

        # THE CLOSURE'S CODE, not the text around it. Slicing the raw source
        # from `def _complete` also swept up the comments after it, and a
        # comment that merely NAMES `scoped` — explaining that the caller
        # flushes with `usage.flush(scoped, ...)` — failed a test about what the
        # closure touches. Same trap this suite has hit elsewhere: assert on
        # code, never on prose.
        tree = ast.parse(textwrap.dedent(inspect.getsource(induct.completer)))
        inner = next(
            n for n in ast.walk(tree)
            if isinstance(n, ast.FunctionDef) and n.name == "_complete"
        )
        # Drop the docstring too, for the same reason.
        if (inner.body and isinstance(inner.body[0], ast.Expr)
                and isinstance(inner.body[0].value, ast.Constant)):
            inner.body = inner.body[1:]
        code = ast.unparse(inner)

        for forbidden in ("scoped", "session", "vault.get"):
            assert forbidden not in code, (
                f"the completer closure references {forbidden!r}; it is called "
                f"from several threads and must close over plain values only"
            )
