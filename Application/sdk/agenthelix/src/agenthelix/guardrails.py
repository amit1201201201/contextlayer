"""The organisation's guardrails, the same ones canvas agents use, checked through the platform.

    from agenthelix import guardrails

    result = guardrails.check(user_message, guardrail="NeMo Guardrails")
    if result.blocked:
        return "I can't help with that."
    text = result.text            # possibly masked or rewritten

`fail_open=True` lets the text through (and says so in the trace) when the guardrail service is unavailable;
by default that is an error, so nothing unchecked slips through.

Or around a whole function: its first text argument is checked before it runs (and its text result after, with
`output=True`); masked or rewritten text replaces the original, and a block raises GuardrailBlocked.

    @guardrails.guard("pii-mask", output=True)
    def answer(question: str) -> str: ...
"""
from __future__ import annotations

import functools
import inspect
from dataclasses import dataclass

from . import _gateway, trace
from ._gateway import HelixError

__all__ = ["Check", "GuardrailBlocked", "HelixError", "check", "guard"]


@dataclass
class Check:
    guardrail: str | None
    action: str            # passthrough | blocked | masked | rewritten | unavailable
    blocked: bool
    text: str              # what to use from here on (masked/rewritten when the guardrail changed it)


def check(text: str, *, guardrail: str | None = None, fail_open: bool = False) -> Check:
    with trace.span(f"guardrail {guardrail or ''}".strip(), kind="guardrail", input=text) as span:
        try:
            raw = _gateway.request("POST", "/guardrails/check", {"text": text, "guardrail": guardrail})
        except HelixError as exc:
            if not (fail_open and exc.status in (0, 503)):
                raise
            span.output = f"unavailable, allowed through (fail_open): {exc}"
            return Check(guardrail, "unavailable", False, text)
        span.output = raw.get("action")
        return Check(raw.get("guardrail"), raw.get("action") or "passthrough", bool(raw.get("blocked")),
                     raw.get("output_text") or text)


class GuardrailBlocked(HelixError):
    """A guardrail blocked the text. `check` says which guardrail and what it decided."""

    def __init__(self, check: Check):
        super().__init__(403, f"blocked by guardrail {check.guardrail}", "guardrail_blocked")
        self.check = check


def _passed(text: str, guardrail: str | None, fail_open: bool) -> str:
    result = check(text, guardrail=guardrail, fail_open=fail_open)
    if result.blocked:
        raise GuardrailBlocked(result)
    return result.text


def guard(guardrail: str | None = None, *, output: bool = False, fail_open: bool = False):
    """Decorator: check the function's first text argument before it runs and, with `output=True`, its text result
    after. Sync and async functions alike."""

    def checked(args: tuple, kwargs: dict) -> tuple[tuple, dict]:
        args = list(args)
        for i, value in enumerate(args):
            if isinstance(value, str):
                args[i] = _passed(value, guardrail, fail_open)
                return tuple(args), kwargs
        for key, value in kwargs.items():
            if isinstance(value, str):
                return tuple(args), kwargs | {key: _passed(value, guardrail, fail_open)}
        return tuple(args), kwargs

    def wrap(fn):
        if inspect.iscoroutinefunction(fn):
            @functools.wraps(fn)
            async def run_async(*args, **kwargs):
                import asyncio

                args, kwargs = await asyncio.to_thread(checked, args, kwargs)
                result = await fn(*args, **kwargs)
                if output and isinstance(result, str):
                    result = await asyncio.to_thread(_passed, result, guardrail, fail_open)
                return result
            return run_async

        @functools.wraps(fn)
        def run(*args, **kwargs):
            args, kwargs = checked(args, kwargs)
            result = fn(*args, **kwargs)
            return _passed(result, guardrail, fail_open) if output and isinstance(result, str) else result
        return run

    return wrap
