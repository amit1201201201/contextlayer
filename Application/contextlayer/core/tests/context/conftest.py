"""A real tenant session for the Context Layer tests.

These tests write policies and resolve them, and both halves depend on
PostgreSQL behaviour the app relies on — RLS keyed on `helix_current_org()`,
`jsonb` containment, and the partial index the resolver reads through. A double
would test the double.

Rolled back at the end of each test rather than committed, so a failing run
leaves no policy behind. A leftover `deny` artifact in a shared database is the
one kind of test residue that makes unrelated work look broken.
"""
from __future__ import annotations

import os
import uuid

import pytest
from sqlalchemy import create_engine, text as T
from sqlalchemy.orm import sessionmaker


def _url() -> str | None:
    for key in ("HELIX_DATABASE_URL", "HELIX_MIGRATION_DATABASE_URL"):
        value = os.environ.get(key)
        if value:
            return value
    return None


@pytest.fixture()
def scoped_session():
    url = _url()
    if not url:
        pytest.skip("HELIX_DATABASE_URL is not set; these tests need PostgreSQL.")

    from app.db.session import Principal, TenantSession

    engine = create_engine(url, future=True)
    session = sessionmaker(bind=engine, future=True)()
    org = session.execute(T("SELECT org_id FROM helix_lakes LIMIT 1")).scalar()
    if org is None:
        session.close()
        pytest.skip("No organisation in this database to scope the test to.")

    session.execute(T("SELECT set_config('app.org_id', :o, true)"), {"o": str(org)})
    principal = Principal(
        user_id=uuid.uuid4(), org_id=org, scope_paths=("org",), actor_kind="user",
    )
    scoped = TenantSession(session, principal)
    try:
        yield scoped
    finally:
        session.rollback()
        session.close()
