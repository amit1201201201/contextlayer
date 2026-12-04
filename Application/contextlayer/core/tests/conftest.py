"""Shared fixtures.

The database fixtures deliberately **skip** rather than pass when no database is
configured. A conformance suite that silently passes with nothing to check is
worse than no suite at all — it produces a green build that asserts nothing,
which is exactly the failure mode the tenancy suite exists to prevent.
"""
from __future__ import annotations

import os
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from sqlalchemy import Engine, create_engine, event, text

NO_DB_REASON = (
    "No PostgreSQL configured. Set HELIX_DATABASE_URL / "
    "HELIX_MIGRATION_DATABASE_URL in the repo-root .env. Helix has no "
    "SQLite fallback by design — see app/config.py."
)

#: Where the Helix frontend actually lives, defined ONCE.
#:
#: A few tests assert on frontend source, because the defect they guard was
#: rendered there and no backend test can see it. They each computed this path
#: themselves and both got it wrong: they pointed at `contextlayer/frontend/`,
#: which stopped existing when the three products were consolidated into one
#: Vite app at the repo root with a `src/contextlayer/` subtree.
#:
#: The two failure modes that produced were different and both bad —
#: `test_live_narration` raised FileNotFoundError, while `test_bulk_write_cost`
#: guarded with `.exists()` and skipped, so it reported green while asserting
#: nothing. A single definition is what stops the next move from doing this
#: again.
#:
#: parents[3] from tests/conftest.py is Core-Platform: tests -> core ->
#: contextlayer -> Core-Platform.
FRONTEND_SRC = Path(__file__).resolve().parents[3] / "frontend" / "src" / "contextlayer"


@pytest.fixture(scope="session")
def frontend_src() -> Path:
    """The Helix frontend source root, or a skip on a backend-only checkout.

    A fixture rather than a module constant because pytest inherits fixtures
    into subdirectories without `tests/` needing to be importable — which, with
    the default `prepend` import mode and no `__init__.py`, it is not.
    """
    if not FRONTEND_SRC.is_dir():  # pragma: no cover - backend-only checkouts
        pytest.skip(f"frontend not present in this checkout ({FRONTEND_SRC})")
    return FRONTEND_SRC


def _url(name: str) -> str | None:
    raw = os.environ.get(name)
    if not raw:
        # fall back to the repo .env without importing pydantic-settings, so a
        # broken settings import cannot make the whole suite skip
        from pathlib import Path

        env = Path(__file__).resolve().parents[3] / ".env"
        if env.exists():
            for line in env.read_text(encoding="utf-8").splitlines():
                line = line.strip()
                if line.startswith(f"{name}=") and not line.startswith("#"):
                    raw = line.split("=", 1)[1].strip().strip('"').strip("'")
                    break
    if not raw:
        return None
    if raw.startswith("postgresql://"):
        raw = raw.replace("postgresql://", "postgresql+psycopg://", 1)
    elif raw.startswith("postgres://"):
        raw = raw.replace("postgres://", "postgresql+psycopg://", 1)
    return raw


@pytest.fixture(scope="session")
def app_url() -> str:
    url = _url("HELIX_DATABASE_URL")
    if not url:
        pytest.skip(NO_DB_REASON)
    return url


@pytest.fixture(scope="session")
def owner_url() -> str:
    url = _url("HELIX_MIGRATION_DATABASE_URL") or _url("HELIX_DATABASE_URL")
    if not url:
        pytest.skip(NO_DB_REASON)
    return url


#: The role production serves requests as: NOBYPASSRLS, owns nothing.
APP_ROLE = "helix_app_rw"


@pytest.fixture(scope="session")
def app_engine(app_url: str) -> Engine:
    """Engine on the APPLICATION role — the one that must not bypass RLS.

    A local URL usually logs in as the superuser, which bypasses every policy, so an isolation test on it proves
    nothing (G9). Such a connection drops to the production role before it is used; a URL that already logs in as a
    non-superuser is used as it is.
    """
    eng = create_engine(app_url, future=True, pool_pre_ping=True)
    try:
        with eng.connect() as c:
            superuser = c.execute(text("SELECT rolsuper FROM pg_roles WHERE rolname = current_user")).scalar()
    except Exception as exc:  # pragma: no cover - environment dependent
        pytest.skip(f"cannot reach PostgreSQL: {exc}")
    if superuser:
        @event.listens_for(eng, "connect")
        def _as_app_role(dbapi_conn, _record):  # noqa: ANN001
            with dbapi_conn.cursor() as cur:
                cur.execute(f"SET ROLE {APP_ROLE}")
            dbapi_conn.commit()  # SET is transactional; the pool's reset would otherwise undo it

        eng.dispose()  # the probe's connection predates the switch
    return eng


@pytest.fixture(scope="session")
def owner_engine(owner_url: str) -> Engine:
    eng = create_engine(owner_url, future=True, pool_pre_ping=True)
    try:
        with eng.connect() as c:
            c.execute(text("SELECT 1"))
    except Exception as exc:  # pragma: no cover
        pytest.skip(f"cannot reach PostgreSQL as owner: {exc}")
    return eng


@pytest.fixture
def org_a() -> UUID:
    return UUID("aaaaaaaa-0000-4000-8000-000000000001")


@pytest.fixture
def org_b() -> UUID:
    return UUID("bbbbbbbb-0000-4000-8000-000000000002")


@pytest.fixture
def new_uuid():
    return uuid4
