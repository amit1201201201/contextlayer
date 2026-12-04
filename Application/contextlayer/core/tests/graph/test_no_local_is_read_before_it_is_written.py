"""`synthesize` read `v` before `v` existed, and only a live run could tell.

A stage annotation was placed beside the `stages.append({"stage":
"relationships"...})` it describes -- which runs BEFORE verification. So the
function referenced the `Verified` object roughly sixty lines before it was
assigned, and every synthesis died with

    UnboundLocalError: cannot access local variable 'v'

Nothing caught it. It is not a syntax error, no import fails, no type checker
flags it, and the only test that exercises this function end to end needs a live
model. It cost a real run to find.

So the check is static: within one function, a local that is assigned EXACTLY
ONCE at the top level of the body must not be read before that assignment. That
is narrow on purpose --

  * once-assigned only, so a name rebuilt in a loop or reassigned in branches is
    not judged by line order, which would be wrong;
  * top level of the body only, so a name first bound inside an `if` or a `for`
    is skipped rather than guessed at;
  * reads inside nested functions are ignored -- a closure legitimately refers
    to a name defined later.

What is left is the case that actually bites: a straight-line function where
somebody moved a statement above the thing it depends on.
"""
from __future__ import annotations

import ast
import inspect
import pathlib

import pytest

pytestmark = pytest.mark.graph

#: The modules where this bit, plus their neighbours. Kept explicit rather than
#: walking all of `app/`: this is a fast structural check and a slow one that
#: everybody skips protects nothing.
MODULES = [
    "app/graph/ontology_engine/engine.py",
    "app/graph/ontology_engine/verify.py",
    "app/graph/ontology_engine/passes.py",
    "app/build/accept.py",
]

ROOT = pathlib.Path(inspect.getfile(ast)).parent  # placeholder, replaced below


def _app_root() -> pathlib.Path:
    import app
    return pathlib.Path(app.__file__).resolve().parent.parent


def _offenders_in(fn: ast.FunctionDef) -> list[str]:
    """Names read above their only top-level assignment.

    DELIBERATELY NARROW. The first draft walked everything and drowned in false
    positives -- comprehension targets (their own scope since Python 3), names
    in type annotations, and nested-function parameters all looked like
    assignments. A check that reports thirty non-problems to find one is a check
    people delete.

    So: only a bare `name = ...` written as a STATEMENT of the function body,
    and only when it appears exactly once. Everything conditional, looped,
    nested or comprehended is skipped rather than guessed at.
    """
    import builtins

    assigned: dict[str, list[int]] = {}
    for stmt in fn.body:
        targets = []
        if isinstance(stmt, ast.Assign):
            targets = stmt.targets
        elif isinstance(stmt, ast.AnnAssign) and stmt.value is not None:
            targets = [stmt.target]
        for t in targets:
            if isinstance(t, ast.Name):
                assigned.setdefault(t.id, []).append(stmt.lineno)

    once = {n: ls[0] for n, ls in assigned.items()
            if len(ls) == 1 and not hasattr(builtins, n)}
    if not once:
        return []

    # Anything inside a nested scope is a legitimate forward reference: a
    # closure may name what is defined after it, and a comprehension binds its
    # own variables.
    skip: set[int] = set()
    for node in ast.walk(fn):
        nested = isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef,
                                   ast.Lambda, ast.ListComp, ast.SetComp,
                                   ast.DictComp, ast.GeneratorExp))
        if nested and node is not fn:
            for sub in ast.walk(node):
                skip.add(id(sub))
    # Annotations are evaluated in the enclosing scope but never bind, and with
    # `from __future__ import annotations` they are not evaluated at all.
    for node in ast.walk(fn):
        ann = getattr(node, "annotation", None)
        if ann is not None:
            for sub in ast.walk(ann):
                skip.add(id(sub))

    bad = []
    for node in ast.walk(fn):
        if not isinstance(node, ast.Name) or id(node) in skip:
            continue
        if not isinstance(node.ctx, ast.Load):
            continue
        first = once.get(node.id)
        if first is not None and node.lineno < first:
            bad.append(f"{node.id} read at line {node.lineno}, assigned at {first}")
    return sorted(set(bad))


@pytest.mark.parametrize("relative", MODULES)
def test_no_function_reads_a_local_before_assigning_it(relative):
    path = _app_root() / relative
    if not path.exists():
        pytest.skip(f"{relative} is not in this checkout")

    tree = ast.parse(path.read_text(encoding="utf-8", errors="replace"))
    problems: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for bad in _offenders_in(node):
                problems.append(f"{relative}::{node.name}: {bad}")

    assert not problems, (
        "a local is read above its only assignment — this raises "
        "UnboundLocalError at runtime and nothing else catches it:\n  "
        + "\n  ".join(problems)
    )


def test_the_check_finds_the_bug_it_was_written_for():
    """A test that cannot fail guards nothing. This is the shape of the defect."""
    src = (
        "def f():\n"
        "    if v.islands:\n"
        "        pass\n"
        "    v = compute()\n"
    )
    fn = ast.parse(src).body[0]
    assert _offenders_in(fn), "the check does not detect a read-before-assign"


def test_a_name_assigned_in_a_loop_is_not_flagged():
    """Rebuilt each pass; line order says nothing about it."""
    src = (
        "def f():\n"
        "    total = 0\n"
        "    for x in xs:\n"
        "        total = total + x\n"
        "    return total\n"
    )
    fn = ast.parse(src).body[0]
    assert not _offenders_in(fn)


def test_a_closure_may_refer_to_a_name_defined_later():
    src = (
        "def f():\n"
        "    def inner():\n"
        "        return later\n"
        "    later = 1\n"
        "    return inner\n"
    )
    fn = ast.parse(src).body[0]
    assert not _offenders_in(fn)
