"""Pull a JSON object out of what a model actually returns.

Ten call sites in this codebase each wrote the same three lines::

    start, end = text.find("{"), text.rfind("}")
    ...
    json.loads(text[start:end + 1])

which is right for a model that answers with JSON and a little prose around it,
and wrong for a REASONING model.

WHY IT BREAKS
-------------
A reasoning model's `content` carries its working. That working discusses the
very JSON it is about to emit, so it contains braces::

    First I should decide what goes in {"description": ...}. The user asked
    for a summary, so:
    {"description": "A performance framework...", "sections": [...]}

`find("{")` lands in the SENTENCE and `rfind("}")` at the end of the real
object, so the span is prose-then-JSON and parses as neither. The caller reports
"The model's summary could not be parsed as JSON" -- accurate, unhelpful, and
indistinguishable from a model that returned nonsense.

Some models also wrap the working in `<think>...</think>`, and some fence the
answer in ```json blocks. All three are the same problem: the object is in
there, and a first-brace-to-last-brace slice is not how to find it.

WHAT THIS DOES INSTEAD
----------------------
1. Strip the wrappers that are known to be working, not answer.
2. Try the whole thing. If it parses, that shape is the model's answer,
   whatever it is -- an array is not "an object with brackets around it", and
   returning its first element would discard the rest and report success.
3. Only when the response is NOT valid JSON, scan for BALANCED objects,
   respecting strings and escapes, and return the first that parses and
   satisfies the caller.

Deliberately NOT a repair. It does not close brackets, strip trailing commas or
guess at truncation: a JSON object that was cut off mid-way is missing data, and
completing it invents content the model never produced. Something unparseable
still returns None, and the caller still says so.
"""

from __future__ import annotations

import json
import re
from typing import Any, Callable

#: Chain-of-thought wrappers. The content between them is the model's working,
#: never its answer, so it is removed before anything looks for an object --
#: otherwise a brace inside the reasoning is found first.
_THINKING = re.compile(
    r"<(think|thinking|reasoning)\b[^>]*>.*?</\1\s*>",
    re.DOTALL | re.IGNORECASE,
)

#: ```json ... ``` and bare ``` ... ```. When a model fences its answer, the
#: fence is the most reliable signal in the response about where the answer is.
_FENCE = re.compile(r"```(?:json|JSON)?\s*(.*?)```", re.DOTALL)


#: Distinguishes "parsed to None" from "did not parse".
_NOT_JSON = object()


def _candidates(text: str):
    """Every balanced `{...}` span, outermost first, longest first.

    Brace counting is string-aware: a `{` inside a JSON string value is not a
    nesting level, and `\\"` inside that string does not end it. Counting raw
    braces gets both wrong and produces spans that end in the middle of a value.
    """
    spans: list[tuple[int, int]] = []
    depth = 0
    start = -1
    in_string = False
    escaped = False
    for i, ch in enumerate(text):
        if in_string:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_string = False
            continue
        if ch == '"':
            in_string = True
        elif ch == "{":
            if depth == 0:
                start = i
            depth += 1
        elif ch == "}":
            if depth:
                depth -= 1
                if depth == 0 and start >= 0:
                    spans.append((start, i + 1))
    # Longest first: a model that emits a small object then the real one (or
    # discusses a fragment before answering) should not win with the fragment.
    spans.sort(key=lambda s: s[1] - s[0], reverse=True)
    for a, b in spans:
        yield text[a:b]


def parse_object(
    raw: Any,
    *,
    require: Callable[[dict], bool] | None = None,
) -> dict[str, Any] | None:
    """The JSON object a model meant to return, or None.

    `require` lets a caller say which object it wants when a response contains
    several -- "the one with a `records` key" -- rather than taking the largest
    and hoping. Without it, the first object that parses wins.
    """
    text = getattr(raw, "text", None) or str(raw or "")
    text = _THINKING.sub(" ", text).strip()
    if not text:
        return None

    def _ok(value: Any) -> dict[str, Any] | None:
        if not isinstance(value, dict):
            return None
        if require is not None and not require(value):
            return None
        return value

    # A fenced block is an explicit statement about where the answer is, so it
    # is tried before the surrounding prose.
    for fenced in _FENCE.findall(text):
        try:
            found = _ok(json.loads(fenced.strip()))
        except (ValueError, TypeError):
            found = None
        if found is not None:
            return found

    try:
        whole = json.loads(text)
    except (ValueError, TypeError):
        whole = _NOT_JSON
    if whole is not _NOT_JSON:
        # The whole response IS valid JSON. Whatever shape it has is the shape
        # the model chose, complete and unambiguous -- so if it is not the
        # object the caller wants, that is the answer, and mining inside it is
        # wrong. `[{"a": 1}, {"b": 2}]` is not "an object with some brackets
        # around it"; returning its first element would silently discard the
        # rest and report success.
        return _ok(whole)

    for candidate in _candidates(text):
        try:
            found = _ok(json.loads(candidate))
        except (ValueError, TypeError):
            continue
        if found is not None:
            return found
    return None
