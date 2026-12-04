"""Every pass the engine announces must also be closed.

A row that can start and never finish is the defect this file exists for: the
concurrent group emitted `running` and no matching `done`, so the progress panel
span for the whole run while all three passes underneath it showed green. The
screen said "stuck at step 2" about work that had finished minutes earlier.

Asserted against the parsed CODE, not the source text -- a comment promising the
emit is exactly what this must not accept as evidence.
"""

from __future__ import annotations

import ast
import inspect
import textwrap

from app.graph.ontology_engine import engine


def _pass_events() -> list[tuple[str, str]]:
    """Every (pass_key, state) pair `synthesize` can emit, read off the AST."""
    tree = ast.parse(textwrap.dedent(inspect.getsource(engine.synthesize)))
    found: list[tuple[str, str]] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        fn = node.func
        if not (isinstance(fn, ast.Name) and fn.id == "_say"):
            continue
        kw = {k.arg: k.value for k in node.keywords if k.arg}
        key, state = kw.get("pass_key"), kw.get("state")
        if isinstance(key, ast.Constant) and isinstance(state, ast.Constant):
            found.append((str(key.value), str(state.value)))
    return found


def test_every_announced_pass_is_also_closed() -> None:
    events = _pass_events()
    assert events, "no pass events found -- the reader broke, not the engine"

    started = {k for k, s in events if s == "running"}
    finished = {k for k, s in events if s == "done"}

    assert started, "the engine announces no passes at all"
    stranded = started - finished
    assert not stranded, (
        f"pass(es) {sorted(stranded)} emit 'running' with no matching 'done'. "
        "Their row spins for the rest of the run."
    )


def test_the_concurrent_group_closes() -> None:
    """The specific regression: the group over relationships/metrics/documents."""
    events = _pass_events()
    assert ("concurrent", "running") in events, (
        "the concurrent group no longer announces itself -- if that is "
        "deliberate, delete this test rather than loosening it"
    )
    assert ("concurrent", "done") in events, (
        "the concurrent group announces itself and never closes -- this is the "
        "'stuck at step 2 for five minutes' bug returning"
    )
