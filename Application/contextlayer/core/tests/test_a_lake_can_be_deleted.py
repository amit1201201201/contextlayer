"""Deleting a lake with every product in it (docs/agent-product-deletion-plan.md, D4).

All or nothing. The owner, a workspace admin over the lake, or a super admin -- with `lake.delete`. A colleague's
product blocks an owner; any product in Prod needs the name and, for an owner, approval. A deleted lake is gone for
every route: the row-level policy hides it, and `get_scoped` refuses any route that names it.
"""
from __future__ import annotations

import sys
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest

CORE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(CORE))

from app.api import lake_deletion_routes as ld  # noqa: E402

OWNER, ADMIN, OTHER = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()


@pytest.fixture
def rights(monkeypatch):
    from app.autopilot import governance

    def run(user, role, actions=("lake.delete",), scopes=("org.acme.hr",)):
        monkeypatch.setattr(governance, "resolve", lambda principal, capabilities_client: SimpleNamespace(
            role=role, capabilities=frozenset(actions)))
        monkeypatch.setattr(ld, "_scope", lambda scoped, lake: "org.acme.hr")
        lake = SimpleNamespace(id=uuid.uuid4(), owner_user_id=OWNER, workspace_id=uuid.uuid4())
        return ld._rights(None, SimpleNamespace(user_id=user, scope_paths=scopes), None, lake)
    return run


def test_the_owner_deletes_but_asks_when_prod_is_involved(rights):
    r = rights(OWNER, "creator")
    assert r["can_delete"] and not r["prod_direct"] and r["acting_as"] == "owner"


def test_an_admin_over_the_lake_deletes_directly(rights):
    assert rights(ADMIN, "workspace_admin")["prod_direct"]
    assert rights(ADMIN, "super_admin", actions=("*",), scopes=("org.acme",))["prod_direct"]
    assert not rights(ADMIN, "workspace_admin", scopes=("org.acme.finance",))["can_delete"]


def test_without_the_permission_or_ownership_nobody_may(rights):
    assert not rights(OWNER, "creator", actions=("lake.read",))["can_delete"]
    assert not rights(OTHER, "creator")["can_delete"]


def _item(name, stages=(), *, may=True, direct=False):
    return {"name": name, "id": str(uuid.uuid4()), "may_delete": may, "prod_direct": direct,
            "reason": None if may else "Only the product's owner ...",
            "versions": [{"id": str(uuid.uuid4()), "version": f"v{n}", "stage": s} for n, s in enumerate(stages, 1)]}


def test_all_or_nothing_rules():
    mine, prod = _item("Leave"), _item("Payroll", ("uat", "prod"))
    assert ld._blocked([mine, _item("Ravi's", may=False)]) == ["Ravi's: Only the product's owner ..."]
    assert [p["name"] for p in ld._prod([mine, prod])] == ["Payroll"]
    assert [v["version"] for v in ld._prod([prod])[0]["versions"]] == ["v2"]          # only what is in Prod
    assert ld._needs_approval([mine, prod])                                              # an owner's Prod: ask
    assert not ld._needs_approval([mine, _item("Payroll", ("prod",), direct=True)])     # an admin's: no
    assert not ld._needs_approval([mine, _item("Draft", ("uat",))])                     # nothing in Prod: no


def _src(rel):
    return (CORE / rel).read_text(encoding="utf-8")


def test_a_deleted_lake_is_gone_for_every_route():
    migration = _src("alembic/versions/20261027_0085_a_lake_can_be_deleted.py")
    assert "USING      (org_id = helix_current_org() AND deleted_at IS NULL)" in migration, "the policy hides it"
    assert "WITH CHECK (org_id = helix_current_org())" in migration, "and still lets the delete itself through"
    deps = _src("app/api/deps.py")
    scoped = deps[deps.index("def get_scoped("):deps.index("def get_consumer_scoped(")]
    assert "_refuse_a_missing_lake(scoped, request)" in scoped, "every route naming a lake asks once, here"
    guard = deps[deps.index("def _refuse_a_missing_lake("):deps.index("def get_consumer_scoped(")]
    assert "deleted_at IS NULL" in guard, "explicit too: a role that bypasses the policy must not see it either"
    lakes = _src("app/api/platform_routes.py")
    assert "WHERE ({where}) AND l.deleted_at IS NULL" in lakes, "the Lakes page"
    assert lakes.count("FROM helix_lakes WHERE ({where}) AND deleted_at IS NULL") == 6, "the dashboard's lake sets"


def test_the_lake_goes_last_and_everything_is_ledgered():
    src = _src("app/api/lake_deletion_routes.py")
    body = src[src.index("def _delete_lake("):src.index("def _public(")]
    assert body.index("pd._tombstone(") < body.index("UPDATE helix_jobs") < body.index("UPDATE helix_lakes"), (
        "after the lake row is updated the policy hides it, so it has to be the last statement")
    for event in ('"lake.deleted"', '"lake.deletion.approved"', '"lake.deletion.rejected"'):
        assert event in src
    old = _src("app/api/build_routes.py")
    old = old[old.index('@router.delete("/lakes/{lake_id}"'):][:1400]
    assert 'requires("lake.delete")' in old and "delete_lake_completely(" in old and "_delete_object" not in old
