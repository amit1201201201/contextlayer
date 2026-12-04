"""What the estate dashboard narrows by a binding's scope, and what it cannot.

`helix_lakes` is the only table carrying a `scope_path`. Everything reached
through a lake narrows with the binding; `helix_connections` and
`helix_service_accounts` carry `workspace_id` and no scope path, so their counts
are organisation-wide for every role.

That gap is DELIBERATE and recorded here rather than left to be rediscovered.
Deriving the workspace set from lakes is what made the Connections tile read 0
for an estate that had a connection and no lake -- see
`test_a_connection_counts_before_a_lake_exists.py`. Closing it properly needs a
scope_path on those tables, which is a migration, not a query.
"""
from __future__ import annotations

import inspect

import pytest


SCOPED_BY_LAKE = ("workspaces", "lakes", "products", "people")
ORG_WIDE = ("sources", "sources_failing", "consumers")


class TestWhatNarrowsWithTheBinding:
    def test_every_lake_backed_total_is_inside_the_visible_cte(self):
        """Each of these counts rows reached through `visible`, the lakes the
        binding may read. A total that stops referencing it has silently become
        organisation-wide, which no assertion on the RESULT would catch on a
        database where the caller can see everything anyway."""
        from app.api.platform_routes import dashboard_estate

        src = " ".join(inspect.getsource(dashboard_estate).split())
        for fragment in (
            "(SELECT count(*) FROM visible) AS lakes",
            # a deleted product is not counted either (deletion plan D2)
            "WHERE lake_id IN (SELECT id FROM visible) AND deleted_at IS NULL) AS products",
            "AND lake_id IN (SELECT id FROM visible)) AS people",
            "AND lake_id IN (SELECT id FROM visible)) AS review_items",
            "AND lake_id IN (SELECT id FROM visible)) AS proposals",
            "AND lake_id IN (SELECT id FROM visible)) AS grant_requests",
        ):
            assert fragment in src, f"no longer scoped: {fragment}"

    def test_the_scope_clause_still_reaches_the_lake_cte(self):
        """The narrowing enters through one `{where}`. If that interpolation
        goes, every total silently widens to the organisation."""
        from app.api.platform_routes import dashboard_estate

        src = inspect.getsource(dashboard_estate)
        assert "scope_clause(scoped.principal" in src
        # ...and a deleted lake leaves the set (deletion plan D4) without widening it.
        assert "FROM helix_lakes WHERE ({where}) AND deleted_at IS NULL" in src


class TestWhatDoesNotNarrow:
    def test_connection_counts_are_organisation_wide(self):
        """Stated so a reader does not assume otherwise, and so a future change
        that scopes them has to change this test on purpose."""
        from app.api.platform_routes import CONNECTION_ACTIVE, CONNECTION_FAILING

        for sql in (CONNECTION_ACTIVE, CONNECTION_FAILING):
            assert "visible" not in sql
            assert "scope_path" not in sql
            assert "workspace_id" not in sql

    def test_the_dashboard_says_so_on_a_departmental_binding(self):
        """The tile carries the caveat rather than looking departmental. Pinned
        here because the backend gap is invisible from the screen otherwise."""
        from pathlib import Path

        dashboard = (
            Path(__file__).resolve().parents[4]
            / "frontend/src/contextlayer/pages/areas/Dashboard.tsx"
        )
        if not dashboard.exists():
            pytest.skip("frontend not present in this checkout")
        text = dashboard.read_text(encoding="utf-8")
        assert "org-wide" in text, "the org-wide caveat left the Connections tile"


class TestPeopleAreHiddenFromNonAdmins:
    def test_the_area_that_gates_the_users_tile_needs_an_admin_action(self):
        """`administration` resolves from `role.grant` / `access.recertify`.
        Only super_admin and workspace_admin hold either, so a reviewer or
        creator resolves to `none` and the frontend drops the tile."""
        from app.api.deps import _ROLE_ACTIONS
        from app.api.platform_routes import _AREA_ACTIONS

        gate = set(_AREA_ACTIONS["administration"])
        assert gate == {"role.grant", "access.recertify"}

        for role in ("reviewer", "creator", "consumer"):
            held = set(_ROLE_ACTIONS[role])
            assert not (held & gate), f"{role} would be shown the Users tile"

        assert set(_ROLE_ACTIONS["workspace_admin"]) & gate
        assert _ROLE_ACTIONS["super_admin"] == ["*"]

    def test_reviewer_and_creator_still_reach_the_dashboard(self):
        """Hiding one tile must not hide the screen. Both hold `lake.read`,
        which is what the `dashboard` area is built on."""
        from app.api.deps import _ROLE_ACTIONS
        from app.api.platform_routes import _AREA_ACTIONS, _areas_for

        assert _AREA_ACTIONS["dashboard"] == ("lake.read",)
        for role in ("reviewer", "creator"):
            areas = _areas_for(_ROLE_ACTIONS[role], scope_paths=("org.acme.hr",))
            assert areas["dashboard"] == "scoped"
            assert areas["administration"] == "none"

    def test_an_org_scoped_admin_reads_full_and_a_department_reads_scoped(self):
        """Breadth comes from the binding's depth, never from the role."""
        from app.api.platform_routes import _areas_for

        admin = ["role.grant", "lake.read"]
        assert _areas_for(admin, scope_paths=("org.acme",))["administration"] == "full"
        assert _areas_for(admin, scope_paths=("org.acme.hr",))["administration"] == "scoped"


class TestOnlyApproversSeeTheApprovalsBand:
    """A Creator was shown three approval cards reading 0, above a queue they
    cannot act on. The band is gated on holding an approve capability."""

    def _held(self, role: str) -> set[str]:
        from app.api.deps import _ACTION_ALIASES, _ROLE_ACTIONS

        held = set(_ROLE_ACTIONS[role])
        for name in list(held):
            held.update(_ACTION_ALIASES.get(name, ()))
        return held

    def test_a_creator_can_decide_nothing_so_the_band_is_empty(self):
        held = self._held("creator")
        assert "release.approve" not in held
        assert "role.grant" not in held
        # The request end is theirs; the approve end is not. That separation is
        # the maker/checker rule, not an oversight.
        assert "release.request" in held

    def test_a_reviewer_decides_releases_but_not_models(self):
        """Stated because it is easy to assume a reviewer approves nothing.
        `promotion.approve` aliases to `release.approve` -- the reviewer IS the
        checker half of maker/checker."""
        held = self._held("reviewer")
        assert "release.approve" in held
        assert "role.grant" not in held

    def test_both_admin_roles_decide_both(self):
        for role in ("workspace_admin",):
            held = self._held(role)
            assert "release.approve" in held
            assert "role.grant" in held
        from app.api.deps import _ROLE_ACTIONS

        assert _ROLE_ACTIONS["super_admin"] == ["*"]

    def test_the_dashboard_draws_no_band_without_a_capability(self):
        from pathlib import Path

        dashboard = (
            Path(__file__).resolve().parents[4]
            / "frontend/src/contextlayer/pages/areas/Dashboard.tsx"
        )
        if not dashboard.exists():
            pytest.skip("frontend not present in this checkout")
        text = dashboard.read_text(encoding="utf-8")
        assert "approvalCards.length > 0 &&" in text
        assert "canDecideModels &&" in text
        assert "canDecideReleases &&" in text


class TestRolesAreWhatTheProductClaims:
    def test_the_four_roles_exist_with_reviewer_and_creator_as_peers(self):
        from app.api.admin_routes import HELIX_ROLES, _GRANT_RANK

        assert HELIX_ROLES == (
            "super_admin", "workspace_admin", "reviewer", "creator", "consumer",
        )
        assert _GRANT_RANK["reviewer"] == _GRANT_RANK["creator"]
        assert _GRANT_RANK["super_admin"] < _GRANT_RANK["workspace_admin"]
        assert _GRANT_RANK["workspace_admin"] < _GRANT_RANK["creator"]

    def test_workspace_admin_is_the_department_admin(self):
        from app.api.admin_routes import AGENTCORE_EQUIVALENT

        assert AGENTCORE_EQUIVALENT["workspace_admin"] == "department_admin"


def test_a_bare_role_string_is_refused_by_the_area_resolver():
    """A string is iterable, so passing a role reads its characters as actions
    and denies every area. It raises instead."""
    from app.api.platform_routes import _areas_for

    with pytest.raises(TypeError):
        _areas_for("super_admin")  # type: ignore[arg-type]
