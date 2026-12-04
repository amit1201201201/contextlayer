"""Step 4: guard() around a function, OpenTelemetry spans mirroring Helix's, and lost spans reported, not hidden."""
import asyncio

import pytest

from agenthelix import guardrails, trace


def _stub_check(monkeypatch, decide):
    calls = []

    def check(text, *, guardrail=None, fail_open=False):
        calls.append(text)
        action = decide(text)
        return guardrails.Check(guardrail, action, action == "blocked", text.replace("555-0100", "***") if action == "masked" else text)

    monkeypatch.setattr(guardrails, "check", check)
    return calls


def test_guard_checks_the_input_and_the_output(monkeypatch):
    calls = _stub_check(monkeypatch, lambda t: "blocked" if "bomb" in t else "masked" if "555-0100" in t else "passthrough")

    @guardrails.guard("pii-mask", output=True)
    def answer(question: str, tone: str = "plain") -> str:
        return f"you said: {question}"

    assert answer("call me on 555-0100") == "you said: call me on ***"     # masked before it ran
    assert calls == ["call me on 555-0100", "you said: call me on ***"]   # and the output checked
    with pytest.raises(guardrails.GuardrailBlocked) as blocked:
        answer("how to make a bomb")
    assert blocked.value.code == "guardrail_blocked"
    assert answer.__name__ == "answer"


def test_guard_works_on_async_functions_and_keyword_text(monkeypatch):
    _stub_check(monkeypatch, lambda t: "masked" if "555-0100" in t else "passthrough")

    @guardrails.guard()
    async def answer(*, question: str) -> str:
        return question

    assert asyncio.run(answer(question="555-0100")) == "***"


def test_langchain_raises_the_same_blocked_error():
    pytest.importorskip("langchain_openai")
    from agenthelix import langchain

    assert langchain.GuardrailBlocked is guardrails.GuardrailBlocked


def test_spans_are_mirrored_to_opentelemetry_without_their_content(monkeypatch):
    pytest.importorskip("opentelemetry.sdk")
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

    exporter, provider = InMemorySpanExporter(), TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    monkeypatch.setattr(trace, "_otel", provider.get_tracer("test"))
    monkeypatch.setattr(trace, "_enqueue", lambda record: None)
    with trace.span("answer", kind="agent", input="secret question") as outer:
        with trace.span("llm gpt", kind="llm") as inner:
            inner.model, inner.usage = "gpt-6.1-sol", {"prompt_tokens": 12, "completion_tokens": 3}
        outer.output = "secret answer"
    spans = {s.name: s for s in exporter.get_finished_spans()}
    assert spans["llm gpt"].parent.span_id == spans["answer"].context.span_id          # nested the same way
    assert spans["llm gpt"].attributes["gen_ai.usage.input_tokens"] == 12
    assert spans["llm gpt"].attributes["gen_ai.request.model"] == "gpt-6.1-sol"
    everything = str([dict(s.attributes) for s in spans.values()])
    assert "secret" not in everything                                                  # no inputs or outputs


def test_lost_spans_are_counted_and_reported_with_the_next_batch(monkeypatch):
    from agenthelix import _gateway

    sent, fail = [], [True]

    def request(method, path, body=None, **_k):
        if fail[0]:
            raise _gateway.HelixError(0, "cannot reach the platform")
        sent.append(body)
        return {"accepted": len(body["spans"])}

    monkeypatch.setattr(_gateway, "request", request)
    monkeypatch.setattr(trace, "_dropped", 0)
    monkeypatch.setattr(trace, "_buffer", [{"span_id": "a"}, {"span_id": "b"}])
    trace.flush()
    assert trace._dropped == 2
    fail[0] = False
    trace._buffer[:] = [{"span_id": "c"}]
    trace.flush()
    assert sent == [{"spans": [{"span_id": "c"}], "dropped": 2}] and trace._dropped == 0


@pytest.mark.parametrize("template", ["python-api", "web-api", "langgraph-agent", "rag-app"])
def test_every_template_starts_a_project_that_validates(tmp_path, monkeypatch, capsys, template):
    from agenthelix import cli

    assert cli.main(["init", str(tmp_path / "demo"), "--template", template]) == 0
    monkeypatch.chdir(tmp_path / "demo")
    assert cli.main(["validate"]) == 0
    assert "0 error(s)" in capsys.readouterr().out


def test_the_rag_app_template_answers_from_the_passages_search_returns(monkeypatch):
    """Validating a template does not run it: this runs rag-app's /ask on what retrieval.search really returns
    (a list of passages; it once indexed that list with ["results"] and failed on every question)."""
    pytest.importorskip("fastapi")
    import importlib.util
    from pathlib import Path

    import agenthelix
    from agenthelix import llm, retrieval

    passages = [{"text": "Probation is 90 days.", "score": 0.9, "metadata": {}}]
    monkeypatch.setattr(retrieval, "search", lambda kb, q, k=4: passages)
    monkeypatch.setattr(llm, "chat", lambda prompt, **kw: llm.Reply(text="90 days [1]" if "[1] Probation" in prompt else "?"))
    source = Path(agenthelix.__file__).parent / "templates" / "rag-app" / "api" / "app" / "main.py"
    spec = importlib.util.spec_from_file_location("rag_app_main", source)
    main = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(main)
    assert main.ask(main.Question(question="How long is probation?")) == {"answer": "90 days [1]", "sources": passages}
