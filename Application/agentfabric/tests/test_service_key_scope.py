"""The service key is bounded to what the region-gateway calls. DECO-10 / G4.

    agentfabric/backend/.venv/Scripts/python -m pytest agentfabric/tests -q

`backend_service_api_key` resolves to `User(role="root", is_superuser=True)`
and is validated inside the GENERIC `get_current_user` dependency, so a single
static shared secret used to administer every route depending on it -- 332 on
this deployment -- rather than the six the gateway actually calls.

TWO KINDS OF ASSERTION, BECAUSE THE FIRST KIND CANNOT FAIL LOUDLY ENOUGH. The
table below pins the matching rule, including the two cases that make a prefix
allowlist dangerous when written casually: `/api/packages-admin` must NOT be
inside a grant on `/api/packages`, and a method must be compared, or a GET
grant silently authorises DELETE.

The second kind is the mutation test at the bottom: it reads the dependency's
own code and fails if the call to `is_in_scope` is not there. A scope module
that nothing consults passes every unit test in this file and protects nothing.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from conftest import code_of, requires_agentcore

AUTH_DIR = (Path(__file__).resolve().parents[1] / "backend" / "base" /
            "agentcore" / "services" / "auth")
UTILS_PY = AUTH_DIR / "utils.py"


# (method, path, is allowed) -- every True entry names a real gateway caller.
CASES = [
    # proxy.check_health
    ("GET", "/health", True),
    # main.proxy_dashboard -> /api/dashboard/sections/{section}
    ("GET", "/api/dashboard/sections/cost-financial", True),
    ("GET", "/api/dashboard/sections/department-hitl/invocation-series", True),
    # NOT proxied: the gateway serves its own /api/regions.
    ("GET", "/api/dashboard/regions", False),
    # main.proxy_releases / proxy_release_create
    ("GET", "/api/releases", True),
    ("GET", "/api/releases/v2/document/download", True),
    ("POST", "/api/releases/bump-with-document", True),
    # A release is not CREATED through the gateway, only bumped.
    ("POST", "/api/releases", False),
    # main.proxy_packages_get / proxy_packages_post
    ("GET", "/api/packages", True),
    ("GET", "/api/packages/managed", True),
    ("POST", "/api/packages/requests/abc-123/approve", True),
    # A trailing slash is the same resource.
    ("GET", "/api/packages/", True),
    # THE PREFIX TRAP: a sibling that merely starts with the same characters.
    ("GET", "/api/packages-admin", False),
    # THE METHOD TRAP: a read grant is not a write grant.
    ("DELETE", "/api/packages", False),
    # Everything else on the product.
    ("GET", "/api/users", False),
    ("POST", "/api/agents", False),
    ("GET", "/api/settings", False),
]


@requires_agentcore
@pytest.mark.parametrize("method,path,allowed", CASES)
def test_scope_matches_only_the_gateway_surface(method, path, allowed):
    from agentcore.services.auth.service_key_scope import is_in_scope
    assert is_in_scope(method, path) is allowed


@requires_agentcore
def test_method_comparison_is_case_insensitive():
    """ASGI hands the method up in upper case, but nothing guarantees it."""
    from agentcore.services.auth.service_key_scope import is_in_scope
    assert is_in_scope("get", "/api/packages") is True


@requires_agentcore
def test_no_prefix_grants_the_whole_api():
    """A bare `/` or `/api` entry would restore exactly what this removes."""
    from agentcore.services.auth.service_key_scope import ALLOWED_PREFIXES
    for _, prefix in ALLOWED_PREFIXES:
        assert prefix not in ("", "/", "/api"), (
            f"{prefix!r} authorises the whole product")
        assert prefix.startswith("/")


def test_the_dependency_actually_consults_the_scope():
    """The mutation test: neuter the check and this fails.

    Every assertion above passes against a scope module that no request ever
    reaches, so this one reads `get_current_user` itself. It walks the AST for
    a CALL to `is_in_scope` rather than searching the text for the name --
    which was the first version of this test, and it did not work: replacing
    the check with `if False:` left the import line behind, the name was still
    present, and the test went green against a completely disabled guard.

    A call node cannot be satisfied by an import, a comment, or a docstring.
    """
    import ast

    tree = ast.parse(UTILS_PY.read_text(encoding="utf-8"))

    fn = next((n for n in ast.walk(tree)
               if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
               and n.name == "get_current_user"), None)
    assert fn is not None, "get_current_user is gone -- this test needs rewriting"

    calls = [n for n in ast.walk(fn)
             if isinstance(n, ast.Call)
             and isinstance(n.func, ast.Name)
             and n.func.id == "is_in_scope"]
    assert calls, (
        "get_current_user does not CALL is_in_scope -- the service key is "
        "authorised on every route again (an import alone does not guard "
        "anything)")

    raises = [n for n in ast.walk(fn) if isinstance(n, ast.Raise)]
    assert raises, "get_current_user refuses nothing at all"
