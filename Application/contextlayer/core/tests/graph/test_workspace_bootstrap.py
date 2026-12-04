"""The first object in an empty estate.

A workspace is a control-plane entity and Helix never owns the record, so the
resolver used to derive it from an object already in scope and refuse when there
was none. That is correct when a control plane exists to be asked. Here there is
none — and **nothing anywhere in this product creates a workspace**, so the
refusal's own remediation ("an administrator creates the first workspace") named
an action that does not exist.

The result: an estate with no lakes and no connections could never acquire
either. A brand-new install and a wiped estate look identical to this function,
and both were bricked. These tests are what stop the refusal coming back.
"""

from __future__ import annotations

import uuid

import pytest

from app.api.build_routes import bootstrap_workspace

pytestmark = pytest.mark.graph


def test_the_same_org_always_gets_the_same_workspace():
    """Derived, not random. Two environments bootstrapped from one org agree,
    and a control plane can later reconcile against a value it can recompute
    rather than one it has to be told."""
    org = uuid.UUID("aaaaaaaa-0000-4000-8000-000000000001")
    assert bootstrap_workspace(org) == bootstrap_workspace(org)


def test_it_is_stable_across_processes():
    """Hardcoded rather than computed in the assertion, so a change to the
    namespace or the derivation string fails here instead of silently moving
    every existing estate to a new workspace."""
    org = uuid.UUID("aaaaaaaa-0000-4000-8000-000000000001")
    assert str(bootstrap_workspace(org)) == "39734d70-bea9-5cf9-9e8f-a964beb3e210"


def test_two_orgs_never_share_a_workspace():
    """The whole tenancy model rests on this. A shared bootstrap id would put
    two organisations' first lakes in one workspace."""
    a, b = uuid.uuid4(), uuid.uuid4()
    assert bootstrap_workspace(a) != bootstrap_workspace(b)


def test_it_is_a_version_5_uuid():
    """Derived, and says so. A v4 here would claim to be random when it is not."""
    assert bootstrap_workspace(uuid.uuid4()).version == 5


def test_an_explicit_workspace_still_wins(monkeypatch):
    """The caller holding bindings in more than one workspace has chosen, and
    that choice outranks anything derived."""
    from app.api import build_routes

    chosen = uuid.uuid4()
    assert build_routes._resolve_workspace(None, chosen) == chosen  # type: ignore[arg-type]


def test_an_existing_object_outranks_the_bootstrap():
    """Step 2 before step 3, always. Otherwise an estate whose real workspace
    came from a control plane would start minting a second one beside it."""
    from app.api import build_routes

    existing = uuid.uuid4()
    org = uuid.uuid4()

    class _Row:
        workspace_id = existing

    class _Scoped:
        org_id = org

        def visible_scopes(self):
            return ()       # an org-wide caller: no workspace of their own

    build_routes._one = lambda *a, **k: _Row()  # type: ignore[assignment]
    try:
        got = build_routes._resolve_workspace(_Scoped(), None)  # type: ignore[arg-type]
    finally:
        # Restored explicitly: leaving a stub on the module would silently
        # change every other test in the session that touches this file.
        import importlib

        importlib.reload(build_routes)

    assert got == existing
    assert got != bootstrap_workspace(org)


def _stubbed(build_routes, answer):
    """Point `_one` at `answer(sql)` until the module is reloaded."""
    build_routes._one = lambda _s, sql, **k: answer(sql)  # type: ignore[assignment]


def test_the_callers_own_workspace_outranks_another_workspaces_lake():
    """An HR workspace admin's lake landed in Default workspace -- the workspace of whichever lake came back first --
    where HR cannot see it, and the retry said "already in use". A binding at or under a workspace names it."""
    import importlib
    from types import SimpleNamespace as NS

    from app.api import build_routes

    hr, default = uuid.uuid4(), uuid.uuid4()

    class _Scoped:
        def visible_scopes(self):
            return ("org.pwc.hr",)

    _stubbed(build_routes, lambda sql: NS(id=hr) if "@> ANY" in sql else NS(workspace_id=default, id=default))
    try:
        assert build_routes._resolve_workspace(_Scoped(), None) == hr
    finally:
        importlib.reload(build_routes)


def test_a_taken_key_names_who_made_it_their_role_and_where():
    import importlib
    from datetime import datetime, timezone
    from types import SimpleNamespace as NS

    from app.api import build_routes
    from app.errors import HelixError

    class _Scoped:
        def visible_scopes(self):
            return ("org.pwc.hr",)

    row = NS(owner="aditya singh", role="workspace_admin", workspace="Default workspace",
             workspace_path="org.pwc.default_workspace", created_at=datetime(2026, 10, 27, tzinfo=timezone.utc))
    _stubbed(build_routes, lambda sql: row)
    try:
        with pytest.raises(HelixError) as e:
            build_routes._refuse_a_taken_key(_Scoped(), "helix_lakes", "testing", "testing")
        _stubbed(build_routes, lambda sql: None)
        build_routes._refuse_a_taken_key(_Scoped(), "helix_lakes", "free", "free")     # a free key passes
    finally:
        importlib.reload(build_routes)
    err = e.value
    assert err.status == 409 and err.code == "resource.key_taken"
    assert 'A lake named "testing" already exists' in err.message
    assert "aditya singh (Workspace Admin) in Default workspace on 27 Oct 2026" in err.message
    assert err.remediation.startswith("It is in a workspace you cannot see.")
