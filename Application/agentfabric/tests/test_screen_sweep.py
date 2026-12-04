"""The 500s a six-role sweep of every screen found. DECO-ACCEPT.

    agentfabric/backend/.venv/Scripts/python -m pytest agentcore/tests -q

WHY THESE ARE HERE. The acceptance list's first item is "log in as each of the
six roles; every screen that worked still works". Nobody had run it. Doing so
-- 135 parameterless GET routes x 6 roles against a real database -- turned up
two 500s that no check in this repository could see, because neither is a
schema, import or naming fault. They are ordinary Python mistakes on branches
that only some roles reach:

  * api/packages.py, GET /requests: the handler declares a query parameter
    named `status`, which shadows the `fastapi.status` module it then uses for
    `status.HTTP_403_FORBIDDEN`. With no ?status= in the query the name is
    None, so the AUTHORISATION BRANCH raised AttributeError. Every non-root
    role got a 500 where the code meant to answer 403.

  * api/metrics_dashboard.py, GET /analytics/summary: `select(func.literal(1))`
    renders as a call to a Postgres function named `literal`, which does not
    exist. developer and business_user are the roles whose scope falls to that
    branch, and both got "UndefinedFunction".

Both are asked here as questions about the whole codebase rather than about
the one line that was wrong, because the line is not the interesting part --
the shape is. A test that pinned `packages.py:278` would pass forever once
that line moved.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

from conftest import requires_agentcore

BACKEND = (Path(__file__).resolve().parents[1] / "backend" / "base" /
           "agentcore")


def _modules():
    for py in sorted(BACKEND.rglob("*.py")):
        if ".venv" in py.as_posix():
            continue
        try:
            yield py, ast.parse(py.read_text(encoding="utf-8"))
        except (SyntaxError, UnicodeDecodeError):
            continue


def _shadowers() -> list[str]:
    """Functions with a parameter named `status` that also use status.HTTP_*.

    ast.unparse rather than raw text: a comment or docstring mentioning
    status.HTTP_403_FORBIDDEN is not a use of it, and matching one's own
    explanation is the single most repeated mistake in this repository's
    checks.
    """
    out = []
    for py, tree in _modules():
        for fn in ast.walk(tree):
            if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            params = {a.arg for a in fn.args.args + fn.args.kwonlyargs
                      + fn.args.posonlyargs}
            if "status" not in params:
                continue
            if "status.HTTP_" in ast.unparse(fn):
                out.append(f"{py.relative_to(BACKEND.parent)}:{fn.lineno} {fn.name}")
    return out


def _func_literal_uses() -> list[str]:
    """`func.literal(...)` anywhere. There is no Postgres function `literal`."""
    out = []
    for py, tree in _modules():
        for node in ast.walk(tree):
            if (isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Attribute)
                    and node.func.attr == "literal"
                    and isinstance(node.func.value, ast.Name)
                    and node.func.value.id == "func"):
                out.append(f"{py.relative_to(BACKEND.parent)}:{node.lineno}")
    return out


@requires_agentcore
def test_no_parameter_shadows_the_status_module() -> None:
    """A route may name a parameter `status`; it may not then use the module.

    Not "packages.py must not do this" -- ANY handler doing it has an
    exception where it meant to have a status code, and the branch that breaks
    is usually the error branch, which is the one least likely to be exercised
    before a customer finds it.
    """
    bad = _shadowers()
    assert not bad, (
        "these functions shadow fastapi.status with a parameter of the same "
        "name and still call status.HTTP_*, so the call raises AttributeError "
        f"whenever the parameter is None: {bad}")


@requires_agentcore
def test_nothing_calls_a_postgres_function_named_literal() -> None:
    bad = _func_literal_uses()
    assert not bad, (
        "func.literal(x) renders as a CALL to a Postgres function named "
        "`literal`, which does not exist -- every query reaching it returns "
        f"UndefinedFunction. sqlalchemy.literal(x) is the bind parameter: {bad}")


@requires_agentcore
def test_the_two_spellings_really_do_differ() -> None:
    """The claim above, checked rather than asserted from memory.

    If these compiled the same way the test above would be noise, and a guard
    that is noise gets deleted.
    """
    from sqlalchemy import func, literal, select
    from sqlalchemy.dialects import postgresql

    d = postgresql.dialect()
    wrong = str(select(func.literal(1)).compile(dialect=d))
    right = str(select(literal(1)).compile(dialect=d))

    assert "literal(" in wrong, wrong          # emits a function call
    assert "literal(" not in right, right      # emits a bind parameter


@requires_agentcore
@pytest.mark.parametrize("route", ["/requests"])
def test_the_packages_guard_denies_instead_of_raising(route) -> None:
    """The specific branch, at runtime, with the parameter at its default.

    The guards above are structural. This one runs the thing: a non-root user
    must get an HTTPException carrying 403, not an AttributeError.
    """
    import asyncio
    from types import SimpleNamespace

    from fastapi import HTTPException

    from agentcore.api import packages

    async def _no_proxy(**_kw):
        return None

    real_proxy = packages._proxy_package_json
    packages._proxy_package_json = _no_proxy
    try:
        with pytest.raises(HTTPException) as exc:
            asyncio.run(packages.get_package_requests_for_root(
                request=SimpleNamespace(headers={}, cookies={}),
                current_user=SimpleNamespace(id=None, role="developer",
                                             username="x", is_superuser=False),
                session=None,
                status=None,          # the default -- this is the whole point
            ))
    finally:
        packages._proxy_package_json = real_proxy

    assert exc.value.status_code == 403, exc.value
