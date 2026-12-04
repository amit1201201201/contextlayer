"""Deleting a product, or some of its versions (docs/agent-product-deletion-plan.md, D2).

Who may: the owner, a workspace admin whose scope covers the product, a super admin -- with `product.delete`. The
owner's Prod part waits for approval. A retired version stays retired: nothing that serves or releases may bring it
back, and the stage falls back only to a version already released there.
"""
from __future__ import annotations

import sys
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest

CORE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(CORE))

from app.api import product_deletion_routes as pd  # noqa: E402

OWNER, ADMIN, OTHER = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()


def _v(id_, stage, *, live=False, released=True, at="2026-10-01"):
    return {"id": id_, "version": id_, "stage": stage, "live": live, "released": released, "released_at": at}


# ----------------------------------------------------------------------------- what takes over
def test_prod_falls_back_to_the_newest_other_released_version():
    rows = [_v("v3", "prod", live=True, at="2026-10-03"), _v("v2", "prod", at="2026-10-02"),
            _v("v1", "prod", at="2026-10-01")]
    assert pd.after(rows, {"v3"}) == {"prod": "v2"}
    assert pd.after(rows, {"v3", "v2"}) == {"prod": "v1"}
    assert pd.after(rows, {"v3", "v2", "v1"}) == {"prod": None}


def test_removing_a_version_that_is_not_live_changes_nothing():
    rows = [_v("v2", "prod", live=True), _v("v1", "prod")]
    assert pd.after(rows, {"v1"}) == {}


def test_a_candidate_never_takes_over():
    """An unapproved UAT candidate was never released; it must not start serving because the live one went."""
    rows = [_v("v2", "uat", released=False, at=None), _v("v1", "uat", live=True)]
    assert pd.after(rows, {"v1"}) == {"uat": None}


# ----------------------------------------------------------------------------- who may delete
@pytest.fixture
def rights(monkeypatch):
    from app.autopilot import governance

    def run(user, role, actions=("product.delete",), scopes=("org.acme.hr",)):
        monkeypatch.setattr(governance, "resolve",
                            lambda principal, capabilities_client: SimpleNamespace(role=role, capabilities=frozenset(actions)))
        monkeypatch.setattr(pd, "_version_scope", lambda scoped, pid: "org.acme.hr")
        principal = SimpleNamespace(user_id=user, scope_paths=scopes)
        product = SimpleNamespace(id=uuid.uuid4(), owner_user_id=OWNER)
        return pd._rights(None, principal, None, product)
    return run


def test_the_owner_deletes_but_asks_for_prod(rights):
    r = rights(OWNER, "creator")
    assert r["can_delete"] and not r["prod_direct"] and r["acting_as"] == "owner"


def test_a_workspace_admin_over_the_product_deletes_prod_directly(rights):
    assert rights(ADMIN, "workspace_admin")["prod_direct"]
    assert rights(ADMIN, "super_admin", actions=("*",), scopes=("org.acme",))["prod_direct"]


def test_an_admin_of_another_workspace_may_not(rights):
    assert not rights(ADMIN, "workspace_admin", scopes=("org.acme.finance",))["can_delete"]


def test_without_the_permission_nobody_may(rights):
    assert not rights(OWNER, "creator", actions=("lake.read",))["can_delete"]
    assert not rights(OTHER, "creator")["can_delete"]


# ----------------------------------------------------------------------------- a retired version stays retired
def _src(rel):
    return (CORE / "app" / rel).read_text(encoding="utf-8")


def test_nothing_brings_a_retired_version_back():
    src = _src("api/release_routes.py")
    assert "WHERE v.id = :v AND v.retired_at IS NULL AND p.deleted_at IS NULL" in src, "release gates"
    assert "WHERE id = :v AND retired_at IS NULL RETURNING id, version, lake_id" in src, "start"
    assert '"WHERE id = :v AND product_id = :p AND retired_at IS NULL",' in src, "rollback"


def test_a_deleted_product_is_gone_from_the_reads():
    assert "p.deleted_at IS NULL" in _src("api/product_routes.py")
    assert "p.deleted_at IS NULL" in _src("api/platform_routes.py")
    assert "p.deleted_at IS NULL" in _src("api/catalogue_routes.py")
    assert "cp.deleted_at IS NULL" in _src("pulse/refresh.py")


def test_every_step_is_ledgered_and_the_old_delete_goes_the_same_way():
    src = _src("api/product_deletion_routes.py")
    for event in ("product.version.retired", "product.deleted", "product.deletion.approved", "product.deletion.rejected"):
        assert f'"{event}"' in src
    old = _src("api/build_routes.py")
    old = old[old.index('@router.delete("/products/{product_id}"'):][:1500]
    assert 'requires("product.delete")' in old and "delete_versions(" in old and "_delete_object" not in old
