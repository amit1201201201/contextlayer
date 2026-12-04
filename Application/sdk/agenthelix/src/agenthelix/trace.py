"""Spans for this app's traces in Agent Fabric (the app page's Traces tab).

    from agenthelix import trace

    with trace.span("answer", kind="agent", input=question) as s:
        ...                      # llm / embeddings / guardrails calls in here become child spans
        s.output = answer

Spans are buffered and sent in the background every few seconds and when the process exits. Tracing never breaks
the app: when the platform cannot be reached, spans are dropped, counted, and the count goes with the next batch
that arrives (the Traces tab shows it).

OpenTelemetry: with `OTEL_EXPORTER_OTLP_ENDPOINT` set (and `agenthelix[otel]` installed), or a tracer provider the
app configured itself, every span is also an OpenTelemetry span, nested the same way. Names, kinds, models, token
counts and status go; inputs and outputs do not, since they may carry personal data.
"""
from __future__ import annotations

import atexit
import contextvars
import os
import secrets
import sys
import threading
import time
from contextlib import contextmanager, nullcontext

from . import _gateway

_current: contextvars.ContextVar[Span | None] = contextvars.ContextVar("helix_span", default=None)
_buffer: list[dict] = []
_lock = threading.Lock()
_started = False
_dropped = 0          # spans that could not be sent; reported with the next batch that is
_otel = None          # OpenTelemetry's tracer; False once looked for and not there
BATCH = 200


class Span:
    """One step. Set `output`, `model` and `usage` (dict of prompt_tokens / completion_tokens) as it runs."""

    def __init__(self, name: str, kind: str, input, attributes: dict, parent: Span | None):
        self.parent = parent
        self.span_id = secrets.token_hex(8)
        self.trace_id = parent.trace_id if parent else secrets.token_hex(16)
        self.parent_id = parent.span_id if parent else None
        self.name, self.kind, self.input, self.attributes = name, kind, input, dict(attributes)
        self.output = self.model = self.usage = None
        self.status, self.start = "ok", time.time()

    def set(self, **attributes) -> None:
        self.attributes.update(attributes)

    def record(self, duration_ms: int) -> dict:
        return {"span_id": self.span_id, "trace_id": self.trace_id, "parent_id": self.parent_id, "name": self.name,
                "kind": self.kind, "status": self.status, "start": self.start, "duration_ms": duration_ms,
                "input": self.input, "output": self.output, "model": self.model, "usage": self.usage,
                "attributes": self.attributes or None}


def current() -> Span | None:
    return _current.get()


def _otel_tracer():
    """OpenTelemetry's tracer when the app exports with it; None otherwise. A provider the app set up is used as it
    is; with only `OTEL_EXPORTER_OTLP_ENDPOINT` set, one exporting over OTLP/HTTP is set up here, once."""
    global _otel
    if _otel is not None:
        return _otel or None
    _otel = False
    try:
        from opentelemetry import trace as ot
    except ImportError:
        return None
    if type(ot.get_tracer_provider()).__name__ in ("ProxyTracerProvider", "NoOpTracerProvider"):
        if not (os.environ.get("OTEL_EXPORTER_OTLP_ENDPOINT") or os.environ.get("OTEL_EXPORTER_OTLP_TRACES_ENDPOINT")):
            return None
        try:
            from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
            from opentelemetry.sdk.resources import Resource
            from opentelemetry.sdk.trace import TracerProvider
            from opentelemetry.sdk.trace.export import BatchSpanProcessor
        except ImportError:
            print("agenthelix.trace: OTEL_EXPORTER_OTLP_ENDPOINT is set but the OpenTelemetry SDK is not installed "
                  "(pip install 'agenthelix[otel]')", file=sys.stderr)
            return None
        provider = TracerProvider(resource=Resource.create({"service.name": os.environ.get(
            "OTEL_SERVICE_NAME") or os.environ.get("HELIX_APP_NAME") or "agenthelix-app"}))
        provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter()))
        ot.set_tracer_provider(provider)
    _otel = ot.get_tracer("agenthelix")
    return _otel


def _otel_finish(o, s: Span) -> None:
    attributes = {"helix.kind": s.kind, "helix.span_id": s.span_id}
    if s.model:
        attributes["gen_ai.request.model"] = str(s.model)
    for key, name in (("prompt_tokens", "gen_ai.usage.input_tokens"), ("completion_tokens", "gen_ai.usage.output_tokens")):
        if isinstance(s.usage, dict) and isinstance(s.usage.get(key), int):
            attributes[name] = s.usage[key]
    o.set_attributes(attributes)
    if s.status == "error":
        from opentelemetry.trace import Status, StatusCode

        o.set_status(Status(StatusCode.ERROR))


@contextmanager
def span(name: str, *, kind: str = "span", input=None, **attributes):
    """A span, nested under the current one. kind: agent, chain, tool, retrieval, llm, embedding, guardrail, span."""
    s = Span(name, kind, input, attributes, _current.get())
    token = _current.set(s)
    tracer = _otel_tracer()
    with (tracer.start_as_current_span(name, record_exception=False, set_status_on_exception=False)
          if tracer else nullcontext()) as o:
        try:
            yield s
        except BaseException as exc:
            s.status = "error"
            s.output = s.output or f"{type(exc).__name__}: {exc}"
            raise
        finally:
            try:
                _current.reset(token)
            except ValueError:   # a generator resumed in another context (e.g. a streamed web response)
                _current.set(s.parent)
            if o is not None:
                try:
                    _otel_finish(o, s)
                except Exception:  # noqa: BLE001 -- tracing must never break the app
                    pass
            _enqueue(s.record(int((time.time() - s.start) * 1000)))


def _enqueue(record: dict) -> None:
    global _started
    if os.environ.get("HELIX_TRACE", "on").lower() in ("0", "off", "false") or not _gateway.configured():
        return
    with _lock:
        _buffer.append(record)
        if not _started:
            _started = True
            threading.Thread(target=_flush_every, args=(2.0,), daemon=True, name="helix-trace").start()
            atexit.register(flush)


def _flush_every(seconds: float) -> None:
    while True:
        time.sleep(seconds)
        flush()


def flush() -> None:
    """Send what is buffered now (also runs every 2 s and at exit)."""
    global _dropped
    with _lock:
        batch, _buffer[:] = list(_buffer), []
    for i in range(0, len(batch), BATCH):
        body = {"spans": batch[i:i + BATCH]} | ({"dropped": _dropped} if _dropped else {})
        try:
            _gateway.request("POST", "/traces", body, attempts=3, timeout=30)
            _dropped -= body.get("dropped", 0)
        except Exception as exc:  # noqa: BLE001 -- tracing must never break the app
            _dropped += len(batch) - i
            print(f"agenthelix.trace: {len(batch) - i} spans not sent ({_dropped} waiting to be reported): {exc}",
                  file=sys.stderr)
            return
