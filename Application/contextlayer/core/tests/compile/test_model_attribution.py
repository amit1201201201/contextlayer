"""Which model produced this — recorded, or silently lost.

`usage.flush` drains the sink in place (`sink[:] = []`). Four callers read
`usage_sink[-1]["model_name"]` to record which model proposed an ontology,
enriched it, built the graph, or answered a question — and all four read it
AFTER flushing. Every one stored NULL.

The visible symptom was an empty chip in the sandbox. The real one was that
`helix_graph_ontologies.proposed_by_model`, `built_by_model` and
`enriched_by_model` were all null on a graph somebody could release: the
platform could not say which model produced the thing being shipped.
"""

from __future__ import annotations

import inspect
import re

from app.model import usage


def _completer(model: str = "gemini-2.5-flash"):
    def complete(_prompt: str) -> str:
        return ""

    complete.usage_sink = [{"model_name": model}]
    return complete


class TestModelOf:
    def test_correct_before_the_drain(self) -> None:
        assert usage.model_of(_completer()) == "gemini-2.5-flash"

    def test_correct_after_the_drain(self) -> None:
        """The regression. A caller must not have to know which side of
        `flush` it is on — that is the distinction all four got wrong."""
        c = _completer()
        c.last_model_name = c.usage_sink[-1]["model_name"]   # what flush does
        c.usage_sink[:] = []                                  # ...then drains
        assert usage.model_of(c) == "gemini-2.5-flash"

    def test_a_completer_that_never_ran_reports_nothing(self) -> None:
        def never(_p: str) -> str:
            return ""

        assert usage.model_of(never) is None

    def test_the_latest_call_wins(self) -> None:
        c = _completer("first")
        c.usage_sink.append({"model_name": "second"})
        assert usage.model_of(c) == "second"


class TestFlushRemembers:
    def test_flush_records_the_model_before_emptying(self) -> None:
        src = inspect.getsource(usage.flush)
        remember = src.index("last_model_name")
        # the drain is `pending, sink[:] = list(sink), []`
        drain = src.index("sink[:]")
        assert remember < drain, (
            "flush must remember the model BEFORE it empties the sink"
        )


class TestNoCallerReadsTheDrainedSink:
    """The guard. A fifth caller would make the same mistake."""

    def test_the_graph_modules_go_through_model_of(self) -> None:
        from app.graph import graph_answer, graph_build, graph_enrich, graph_ontology

        for mod in (graph_answer, graph_build, graph_enrich, graph_ontology):
            src = inspect.getsource(mod)
            direct = re.findall(r'usage_sink[^\n]*model_name', src)
            assert not direct, (
                f"{mod.__name__} reads the sink directly for a model name: "
                f"{direct}. Use `usage.model_of`, which is correct on both "
                f"sides of the flush."
            )
            assert "usage.model_of(" in src, f"{mod.__name__} records no model"
