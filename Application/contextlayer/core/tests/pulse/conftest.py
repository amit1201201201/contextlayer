"""A real tenant session for the product Pulse tests.

Every guarantee these tests make is a CONSTRAINT — the single-flight index, the
CHECKs that refuse a schedule which could never fire, and the RLS that keeps one
tenant's policies out of another's sweep. A double would test the double.

The fixture is duplicated from `tests/context/conftest.py` rather than hoisted
into the shared root conftest on purpose: hoisting it would give every test in
the suite a session-scoped database dependency, and most of them do not need one
and currently run without a database at all.

Rolled back at the end of each test. A leftover `enabled` policy in a shared
database has the worker refreshing somebody's product on a timer — the one kind
of test residue that does real work.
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
    # AN ORG THAT HAS WHAT THESE TESTS NEED — a lake, a product and a postgres
    # connection. Picking "the first org with a lake" chose one with no
    # connections, and every event-level test skipped: green, and testing
    # nothing. Skipping is the right outcome when no org qualifies; it is the
    # wrong outcome when one does and the fixture looked at another.
    org = session.execute(
        T(
            """
            SELECT l.org_id
              FROM helix_lakes l
             WHERE EXISTS (SELECT 1 FROM helix_context_products p
                            WHERE p.org_id = l.org_id)
               AND EXISTS (SELECT 1 FROM helix_connections c
                            WHERE c.org_id = l.org_id
                              AND c.connector_kind = 'postgres')
             LIMIT 1
            """
        )
    ).scalar()
    if org is None:
        session.close()
        pytest.skip(
            "No organisation in this database has a lake, a product and a "
            "postgres connection."
        )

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
