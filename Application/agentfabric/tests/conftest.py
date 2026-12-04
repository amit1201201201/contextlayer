"""AgentCore's first test harness. DECO-00.4.

AgentCore has had NO tests of any kind. That is not laziness — it was
structurally impossible, and the two reasons are worth recording because they
are the thing this file fixes:

  1. `agentcore/services/__init__.py:1` does `from .manager import
     service_manager`, and `manager.py:134` instantiates `ServiceManager()` AT
     MODULE IMPORT TIME, which registers every service factory. So importing
     any module under `agentcore.services.*` boots the entire service registry.

  2. The auth factory then calls `importlib.metadata` to find AgentCore's own
     version and raises `ValueError: Package not found from options
     [('agentcore', ...)]` when AgentCore is not pip-installed. It was not
     installed in its own venv — `pip list` showed no agentcore and no
     dist-info directory.

Together those make `import agentcore.anything` fail on a developer machine,
which is why "did we break it?" has never been answerable. The fix is an
editable install into the existing venv:

    agentfabric/backend/.venv/Scripts/python -m pip install \
        -e agentfabric/backend --no-deps --no-build-isolation

(it also needs `hatchling` and `editables`, neither of which was present).

RUN THESE TESTS WITH THAT INTERPRETER, not the repo default:

    agentfabric/backend/.venv/Scripts/python -m pytest agentcore/tests -q

The repo's own Python has neither AgentCore's dependencies nor the package, so
every test here would skip — and a suite that skips silently is the failure
mode this whole workstream exists to prevent. `requires_agentcore` therefore
SKIPS LOUDLY with the reason, and `scripts/verify.sh` reports the skip rather
than swallowing it.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[1] / "backend" / "base"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))


def _import_reason() -> str | None:
    """None when AgentCore imports; otherwise why it does not."""
    try:
        import agentcore.services.auth.permissions  # noqa: F401
    except Exception as exc:                                    # noqa: BLE001
        return f"{type(exc).__name__}: {str(exc)[:160]}"
    return None


IMPORT_ERROR = _import_reason()

requires_agentcore = pytest.mark.skipif(
    IMPORT_ERROR is not None,
    reason=(f"AgentCore does not import here ({IMPORT_ERROR}). Run with "
            "agentfabric/backend/.venv/Scripts/python -- see this file's "
            "docstring."),
)


def _api_reason() -> str | None:
    """The API layer imports separately, and currently does not.

    `agentcore.api.*` pulls in fastapi-pagination, which imports
    `get_body_field` from `fastapi.dependencies.utils` -- removed in fastapi
    0.140. The venv holds fastapi 0.140.7 and fastapi-pagination 0.15.15, AND
    BOTH SATISFY THE PROJECT'S OWN RANGES (`fastapi>=0.115.2,<1.0.0`,
    `fastapi-pagination>=0.13.1,<1.0.0`, pyproject.toml:9 and :53).

    So a fresh `pip install` of AgentCore today can produce a product that does
    not import. That is a real defect in the pins and it is NOT fixed here --
    changing a live product's dependency floor is a release decision, not a
    side effect of adding tests. It is reported instead.

    Tests that need the router skip loudly; the static assertions below do not
    need it and always run.
    """
    if IMPORT_ERROR is not None:
        return IMPORT_ERROR
    try:
        import agentcore.api.cache  # noqa: F401
    except Exception as exc:                                    # noqa: BLE001
        return f"{type(exc).__name__}: {str(exc)[:160]}"
    return None


API_IMPORT_ERROR = _api_reason()

requires_agentcore_api = pytest.mark.skipif(
    API_IMPORT_ERROR is not None,
    reason=f"agentcore.api does not import: {API_IMPORT_ERROR}",
)


@pytest.fixture(scope="session")
def permissions():
    """`agentcore.services.auth.permissions`, imported once."""
    import agentcore.services.auth.permissions as p
    return p


@pytest.fixture(scope="session")
def role_names(permissions) -> list[str]:
    """The roles this product actually has. Seven, not the four a hardcoded
    list in api/cache.py assumes."""
    return sorted(permissions.ROLE_PERMISSIONS)


class FakeRedis:
    """Records what was deleted, so a test can assert the KEY, not just the call.

    The permission-cache defect is invisible to any test that only checks
    "delete was called" — the call happens, it simply names a key that does not
    exist. Only the key text distinguishes working from broken.
    """

    def __init__(self, present: dict[str, str] | None = None) -> None:
        self.store = dict(present or {})
        self.deleted: list[str] = []

    async def delete(self, key: str) -> int:
        self.deleted.append(key)
        return 1 if self.store.pop(key, None) is not None else 0

    async def get(self, key: str):
        return self.store.get(key)

    async def set(self, key: str, value: str, **_: object) -> None:
        self.store[key] = value


@pytest.fixture
def fake_redis() -> FakeRedis:
    return FakeRedis()


def literals_of(path: Path) -> list[str]:
    """Every string literal in a module, f-string pieces included.

    Needed because "does this module build a cache key?" is a question about
    STRING LITERALS, and asking it of raw text gets the wrong answer twice
    over: a docstring explaining the old key matches, and so does the type
    annotation `role: str | None`, which is not a string at all.

    Docstrings are excluded -- prose about a key is not a key.
    """
    import ast

    # utf-8-sig, not utf-8: api/approvals.py carries a UTF-8 BOM, and read as
    # plain utf-8 the BOM survives as U+FEFF so ast.parse rejects the file with
    # "invalid non-printable character" at line 1. A source-level check that
    # cannot read the file it guards is worse than no check.
    tree = ast.parse(path.read_text(encoding="utf-8-sig"))
    docstrings = set()
    for node in ast.walk(tree):
        body = getattr(node, "body", None)
        if (isinstance(body, list) and body and isinstance(body[0], ast.Expr)
                and isinstance(body[0].value, ast.Constant)
                and isinstance(body[0].value.value, str)):
            docstrings.add(id(body[0].value))

    out = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            if id(node) not in docstrings:
                out.append(node.value)
        elif isinstance(node, ast.JoinedStr):
            for part in node.values:
                if isinstance(part, ast.Constant) and isinstance(part.value, str):
                    out.append(part.value)
    return out


def code_of(path: Path) -> str:
    """A module's CODE, with comments and docstrings removed.

    Source-level assertions keep matching their own explanation. It has now
    happened three times in this repository:

      * prefix_transform.py's `unconverted()` reported two correct files as
        FAIL because the comments discuss the table names by name;
      * gen_seed.py's selftest fired on the comment that describes the
        hardcoded list it was asserting is gone;
      * and here -- the docstring on `clear_permission_cache` quotes the wrong
        key pattern in order to explain why it is no longer used.

    Every one of those is a FALSE ALARM against correct code, which is the
    corrosive kind: the next person switches the check off. So do it once,
    properly. `ast.unparse` drops comments entirely, and removing the docstring
    nodes first drops those too -- what is left is exactly what executes.
    """
    import ast

    tree = ast.parse(path.read_text(encoding="utf-8-sig"))
    for node in ast.walk(tree):
        if not isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef,
                                 ast.AsyncFunctionDef)):
            continue
        body = getattr(node, "body", [])
        if (body and isinstance(body[0], ast.Expr)
                and isinstance(body[0].value, ast.Constant)
                and isinstance(body[0].value.value, str)):
            body.pop(0)
    return ast.unparse(tree)


# ---------------------------------------------------------------------------
# A LIVE DATABASE, for the tests that cannot prove anything without one.
#
# Most checks here are source-level, deliberately: they assert a clause is
# present, which is what catches a MISSING filter. That is the right shape for
# a defect of omission, and it is useless against a defect of VALUE.
#
# `grant_role_binding` shipped with four wrong literals -- kind='direct',
# subject_type='principal', source='product', and no scope_id -- every one of
# them rejected by a CHECK constraint, and every one of them invisible to a
# source-level test, which would happily assert that a literal is there without
# knowing the database refuses it. Nothing surfaced them because the function
# had never executed: no AgentCore binding existed in any estate.
#
# So the guard for that class of defect has to RUN the statement. This marker
# is how such a test skips loudly when there is no database rather than failing
# in an environment that never claimed to have one.
def _database_reason() -> str | None:
    if IMPORT_ERROR is not None:
        return IMPORT_ERROR
    import os
    import re

    url = os.getenv("AGENTCORE_DATABASE_URL") or os.getenv("DATABASE_URL")
    if not url:
        env = BACKEND.parent / ".env"
        if env.exists():
            m = re.search(r'DATABASE_URL="?([^"\n]+)', env.read_text(encoding="utf-8"))
            url = m.group(1) if m else None
    if not url:
        return "no DATABASE_URL"

    try:
        import psycopg

        with psycopg.connect(url.replace("postgresql+psycopg://", "postgresql://"),
                             connect_timeout=3) as conn, conn.cursor() as cur:
            cur.execute("SELECT to_regclass('public.platform_role_bindings')")
            if cur.fetchone()[0] is None:
                return "platform_role_bindings does not exist"
        os.environ.setdefault("AGENTCORE_DATABASE_URL", url)
        os.environ.setdefault("DATABASE_URL", url)
    except Exception as exc:                                    # noqa: BLE001
        return f"{type(exc).__name__}: {str(exc)[:120]}"
    return None


DATABASE_ERROR = _database_reason()

requires_database = pytest.mark.skipif(
    DATABASE_ERROR is not None,
    reason=f"no usable database: {DATABASE_ERROR}",
)


def run_async(coro):
    """`asyncio.run`, on a loop psycopg will actually work with.

    psycopg refuses Windows' default ProactorEventLoop in async mode, and
    pytest gives us no running loop, so every DB-backed test here would fail
    with an InterfaceError that says nothing about the test.
    """
    import asyncio
    import selectors

    return asyncio.run(
        coro, loop_factory=lambda: asyncio.SelectorEventLoop(selectors.SelectSelector()))
