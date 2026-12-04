"""The dashboard Connections tile counts a connection with no lake beside it.

The estate query derived reachable workspaces from `helix_lakes`, so an estate
holding a connection and no lake counted none. `tests/api/conftest.py` cannot
cover this: its fixture requires an org that has a lake.
"""
from __future__ import annotations

import inspect
import os
import uuid

import pytest
from sqlalchemy import create_engine, text as T
from sqlalchemy.orm import sessionmaker


class TestTheTileCountsLikeThePageItOpens:
    def test_the_count_carries_no_workspace_narrowing(self):
        from app.api.platform_routes import CONNECTION_ACTIVE

        assert "workspace_id" not in CONNECTION_ACTIVE
        assert "visible" not in CONNECTION_ACTIVE
        assert "helix_lakes" not in CONNECTION_ACTIVE

    def test_it_is_the_same_count_context_connect_makes(self):
        """A reader who clicks the tile must find the number they just read."""
        from app.api import catalogue_routes
        from app.api.platform_routes import CONNECTION_ACTIVE

        def norm(s: str) -> str:
            return " ".join(s.split())

        assert norm(CONNECTION_ACTIVE) == norm(
            "SELECT count(*) FROM helix_connections WHERE status = 'active'"
        )
        assert "FROM helix_connections WHERE status = 'active'" in norm(
            inspect.getsource(catalogue_routes)
        )


def _url() -> str | None:
    for key in ("HELIX_DATABASE_URL", "HELIX_MIGRATION_DATABASE_URL"):
        value = os.environ.get(key)
        if value:
            return value
    return None


@pytest.fixture()
def org_with_a_connection_and_no_lake():
    """The state a new tenant starts in; the inverse of `conftest.py`'s fixture."""
    url = _url()
    if not url:
        pytest.skip("HELIX_DATABASE_URL is not set; this test needs PostgreSQL.")

    engine = create_engine(url, future=True)
    session = sessionmaker(bind=engine, future=True)()
    org = session.execute(
        T(
            """
            SELECT c.org_id
              FROM helix_connections c
             WHERE c.status = 'active'
               AND NOT EXISTS (SELECT 1 FROM helix_lakes l
                                WHERE l.org_id = c.org_id)
             LIMIT 1
            """
        )
    ).scalar()
    if org is None:
        session.close()
        pytest.skip("No organisation here has an active connection and no lake.")

    session.execute(T("SELECT set_config('app.org_id', :o, true)"), {"o": str(org)})
    try:
        yield session, org
    finally:
        session.rollback()
        session.close()


class TestTheTileMatchesContextConnect:
    # A real sign-in carries scope_paths from the control plane, so the scoped
    # case is the one that matters; the unscoped case is the dev path.
    @pytest.mark.parametrize("scope_paths", [(), ("org",)], ids=["unscoped", "scoped"])
    def test_an_active_connection_is_counted_with_no_lake_present(
        self, org_with_a_connection_and_no_lake, scope_paths
    ):
        from app.api.platform_routes import dashboard_estate
        from app.db.session import Principal, TenantSession

        session, org = org_with_a_connection_and_no_lake

        listed = session.execute(
            T(
                "SELECT count(*) FROM helix_connections "
                " WHERE status = 'active' AND org_id = :o"
            ),
            {"o": org},
        ).scalar()
        assert listed > 0, "fixture picked an org with nothing to count"

        principal = Principal(
            user_id=uuid.uuid4(), org_id=org,
            scope_paths=scope_paths, actor_kind="user",
        )
        out = dashboard_estate(scoped=TenantSession(session, principal))

        assert out["totals"]["lakes"] == 0, "fixture picked an org that has a lake"
        assert out["totals"]["sources"] == listed
