"""Model calls through the platform: the organisation's models and limits, every call counted for this app and
traced as a child of the current span.

    from agenthelix import llm

    print(llm.chat("Summarise this: ...", model="gpt-6.1-sol"))
    for piece in llm.stream([{"role": "user", "content": "Tell me a story"}]):   # model from HELIX_MODEL
        print(piece, end="")

Any OpenAI chat parameter (temperature, max_tokens, tools, response_format, ...) can be passed through.
"""
from __future__ import annotations

import json
import os
from collections.abc import Iterator
from dataclasses import dataclass, field

from . import _gateway, trace
from ._gateway import HelixError

__all__ = ["HelixError", "Reply", "chat", "models", "stream"]


@dataclass
class Reply:
    text: str
    usage: dict = field(default_factory=dict)
    raw: dict = field(default_factory=dict)       # the full OpenAI-format response (tool calls, finish reason ...)

    def __str__(self) -> str:
        return self.text


def _messages(prompt) -> list[dict]:
    return [{"role": "user", "content": prompt}] if isinstance(prompt, str) else list(prompt)


def _model(model: str | None) -> str:
    chosen = model or os.environ.get("HELIX_MODEL")
    if not chosen:
        raise HelixError(400, "say which model to use: llm.chat(..., model=...) or set HELIX_MODEL")
    return chosen


def models() -> list[str]:
    """The chat models this app may call here (embedding models: `catalog.list("embeddings")`)."""
    return [m["id"] for m in _gateway.request("GET", "/models")["data"] if m.get("type") == "chat"]


def chat(prompt, *, model: str | None = None, **params) -> Reply:
    """One reply. `prompt` is a string or a list of OpenAI-format messages."""
    messages, model = _messages(prompt), _model(model)
    with trace.span(f"llm {model}", kind="llm", input=messages[-1].get("content")) as span:
        raw = _gateway.request("POST", "/chat/completions", {"model": model, "messages": messages, **params})
        message = (raw.get("choices") or [{}])[0].get("message") or {}
        span.model, span.usage, span.output = model, raw.get("usage") or {}, message.get("content") or message
    return Reply(message.get("content") or "", raw.get("usage") or {}, raw)


def stream(prompt, *, model: str | None = None, **params) -> Iterator[str]:
    """The reply as it is written, piece by piece."""
    messages, model = _messages(prompt), _model(model)
    with trace.span(f"llm {model}", kind="llm", input=messages[-1].get("content")) as span:
        span.model, parts, usage = model, [], {}
        response = _gateway.request("POST", "/chat/completions",
                                    {"model": model, "messages": messages, "stream": True, **params}, stream=True)
        with response:
            for raw_line in response:
                line = raw_line.decode("utf-8").strip()
                if not line.startswith("data: ") or line == "data: [DONE]":
                    continue
                chunk = json.loads(line[6:])
                if "error" in chunk:
                    raise HelixError(500, (chunk["error"] or {}).get("message") or str(chunk["error"]))
                usage = chunk.get("usage") or usage
                for choice in chunk.get("choices") or []:
                    if piece := (choice.get("delta") or {}).get("content"):
                        parts.append(piece)
                        yield piece
        span.output, span.usage = "".join(parts), usage
