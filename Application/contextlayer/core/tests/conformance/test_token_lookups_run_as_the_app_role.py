"""The token endpoint can find a consumer's org as the production role (G9, migration 0086).

Before anyone is authenticated there is no tenant context, and the tenant policy refuses the app role every row of
`helix_service_accounts` and `helix_access_tokens`. Those lookups used to run on the superuser connection, so they
only ever worked locally. Runs as `helix_app_rw` (see `app_engine`).
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from uuid import UUID, uuid4

import pytest
from sqlalchemy import Engine, text

pytestmark = [pytest.mark.conformance, pytest.mark.requires_db]


@pytest.fixture
def a_consumer(owner_engine: Engine, org_a: UUID):
    """A service account with one live and one revoked token, written as the owner."""
    account, client_id = uuid4(), f"hlx_iso_{uuid4().hex[:8]}"
    live, revoked = uuid4().hex, uuid4().hex
    now = datetime.now(timezone.utc)
    with owner_engine.begin() as c:
        made_org = c.execute(text(
            "INSERT INTO platform_organizations (id, name) VALUES (:o, :n) ON CONFLICT (id) DO NOTHING RETURNING id"),
            {"o": org_a, "n": f"Isolation {org_a}"}).scalar()
        c.execute(text(
            "INSERT INTO helix_service_accounts (id, org_id, client_id, secret_hash, name, owner_user_id) "
            "VALUES (:id, :o, :c, 'x', 'isolation probe', :u)"), {"id": account, "o": org_a, "c": client_id,
                                                                    "u": uuid4()})
        for digest, revoked_at in ((live, None), (revoked, now)):
            c.execute(text(
                "INSERT INTO helix_access_tokens (org_id, service_account_id, token_hash, token_prefix, expires_at, "
                "revoked_at) VALUES (:o, :a, :h, 'hlxat_', :e, :r)"),
                {"o": org_a, "a": account, "h": digest, "e": now + timedelta(hours=1), "r": revoked_at})
    yield client_id, live, revoked
    with owner_engine.begin() as c:
        c.execute(text("DELETE FROM helix_service_accounts WHERE id = :id"), {"id": account})  # tokens cascade
        if made_org:
            c.execute(text("DELETE FROM platform_organizations WHERE id = :o"), {"o": made_org})


def test_the_tables_are_closed_to_the_app_role_without_a_context(app_engine: Engine, a_consumer) -> None:
    """The control: without it, the test below would pass on a connection that bypasses RLS."""
    client_id, _live, _revoked = a_consumer
    with app_engine.connect() as c, pytest.raises(Exception, match="tenant context not set"):
        c.execute(text("SELECT org_id FROM helix_service_accounts WHERE client_id = :c"), {"c": client_id}).all()


def test_the_app_role_finds_a_consumers_org(app_engine: Engine, a_consumer, org_a: UUID) -> None:
    client_id, live, revoked = a_consumer
    with app_engine.connect() as c:
        assert c.execute(text("SELECT helix_org_for_client(:c)"), {"c": client_id}).scalar() == org_a
        assert c.execute(text("SELECT helix_org_for_token(:h)"), {"h": live}).scalar() == org_a
        assert c.execute(text("SELECT helix_org_for_token(:h)"), {"h": revoked}).scalar() is None
        assert c.execute(text("SELECT helix_org_for_client('hlx_nobody')")).scalar() is None
