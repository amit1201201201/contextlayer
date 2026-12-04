"""The permission cache clears nothing. DECO-01.5.

    agentfabric/backend/.venv/Scripts/python -m pytest agentcore/tests -q

THE DEFECT, in two halves, both in `api/cache.py:clear_permission_cache`:

  1. THE KEY IS WRONG. `permissions.py:406` and `:517` read and write
     `f"role:{PERMISSION_VERSION}:{role}"` -- today `role:v22:department_admin`.
     The clearer at `cache.py:158` deletes `f"role:{role.lower()}"`, with no
     version segment. It deletes a key nothing ever wrote.

  2. THE ROLE LIST IS WRONG. `cache.py:162` iterates a hardcoded
     ["admin", "manager", "developer", "viewer"]. This product's roles are
     root, super_admin, department_admin, developer, business_user, consumer
     and leader_executive. THREE OF THE FOUR ARE NOT ROLES HERE, and three real
     roles are never cleared at all.

Together: clearing the permission cache is a no-op that returns
`success=True` and a list of the keys it claims to have cleared.

WHY THIS MATTERS FOR DECOUPLING. Standing rule 4 says every migration touching
role/permission/role_permission bumps PERMISSION_VERSION so stale permissions
cannot be served. That rule is load-bearing during the shadow phase — and the
only manual escape hatch, this endpoint, does not work. A stale permission set
that nobody can clear is exactly the kind of thing that reads as "the control
plane disagrees" during Gate G1 and wastes a week of investigation.

These tests are written to FAIL against the code as it stands. That is
deliberate: a regression test that was written after the fix and never seen red
proves only that it agrees with whatever the code now does.
"""

from __future__ import annotations

import pytest
from pathlib import Path

from conftest import code_of, literals_of, requires_agentcore, requires_agentcore_api


def _install_fake_cache(monkeypatch, redis) -> None:
    """Point the permission cache at a fake Redis.

    Patched at `permissions.permission_cache`, because the fixed endpoint calls
    `invalidate_role_permissions_cache` -- the implementation that was already
    correct -- rather than rebuilding the key itself. Patching a lower seam
    (`get_redis_client`) would leave the test passing against an endpoint that
    had gone back to building its own key, which is the whole defect.
    """
    import agentcore.services.auth.permissions as p

    class _Cache:
        def __init__(self, r):
            self.redis = r

    monkeypatch.setattr(p, "permission_cache", _Cache(redis), raising=False)


CACHE_PY = (Path(__file__).resolve().parents[1] / "backend" / "base" /
            "agentcore" / "api" / "cache.py")


def test_clearer_no_longer_builds_its_own_key() -> None:
    """Source-level, so it runs even where the router will not import.

    The venv's fastapi/fastapi-pagination pair is incompatible (see conftest),
    so the three behavioural tests below skip there. This one does not need an
    import and therefore always runs -- which matters, because a suite whose
    only real assertions skip is the failure mode this workstream exists to
    prevent.
    """
    # CODE ONLY. The docstring on the fixed function quotes the old pattern in
    # order to explain why it is gone, and a raw read matched its own
    # explanation -- the third time that has happened here. See conftest.code_of.
    src = code_of(CACHE_PY)
    # THE PROPERTY, not one spelling of it. A first draft asserted the exact
    # string `role:{role.lower()}` was absent -- and a mutation that rebuilt
    # the key as `role:{role_name.lower()}` sailed straight through. What
    # matters is that this module does not know the key format AT ALL; the
    # module that owns the cache owns the format.
    keyish = [s for s in literals_of(CACHE_PY) if "role:" in s]
    assert not keyish, (
        f"cache.py builds a permission cache key from {keyish}. It must not "
        f"know the key format -- permissions.py does, and a second copy is "
        f"precisely what let the two diverge until this endpoint cleared "
        f"nothing.")
    assert "'admin', 'manager', 'developer', 'viewer'" not in src, (
        "the hardcoded role list is back. Three of those four are not roles in "
        "this product, and three real roles are missing.")
    assert "invalidate_role_permissions_cache" in src, (
        "the endpoint must call the implementation that was already correct")
    assert "ROLE_PERMISSIONS" in src, (
        "the all-roles path must iterate the real role set")


@requires_agentcore
def test_the_real_cache_key_carries_the_version(permissions):
    """Whatever the clearer deletes, THIS is what the resolver writes."""
    import inspect
    src = inspect.getsource(permissions)
    assert 'f"role:{PERMISSION_VERSION}:{role}"' in src, (
        "the resolver's key shape changed; this whole test file is written "
        "against `role:{PERMISSION_VERSION}:{role}` and must be re-read")
    assert permissions.PERMISSION_VERSION.startswith("v"), \
        permissions.PERMISSION_VERSION


@requires_agentcore_api
def test_clearer_deletes_the_key_the_resolver_actually_writes(
        permissions, fake_redis, monkeypatch):
    """The single-role path must delete role:{VERSION}:{role}."""
    import agentcore.api.cache as cache

    _install_fake_cache(monkeypatch, fake_redis)

    import asyncio
    asyncio.run(cache.clear_permission_cache(role="department_admin"))

    version = permissions.PERMISSION_VERSION
    expected = f"role:{version}:department_admin"
    assert expected in fake_redis.deleted, (
        f"cleared {fake_redis.deleted} -- none of which is {expected!r}. "
        f"The endpoint reports success while deleting a key nothing writes.")


@requires_agentcore_api
def test_clearing_all_covers_every_real_role(permissions, fake_redis,
                                             monkeypatch):
    """The no-argument path must cover the seven roles that exist."""
    import agentcore.api.cache as cache

    _install_fake_cache(monkeypatch, fake_redis)

    import asyncio
    asyncio.run(cache.clear_permission_cache(role=None))

    version = permissions.PERMISSION_VERSION
    missing = [r for r in permissions.ROLE_PERMISSIONS
               if f"role:{version}:{r}" not in fake_redis.deleted]
    assert not missing, (
        f"these real roles were never cleared: {sorted(missing)}. "
        f"Actually cleared: {fake_redis.deleted}")

    invented = [k for k in fake_redis.deleted
                if k.split(":")[-1] not in permissions.ROLE_PERMISSIONS]
    assert not invented, (
        f"cleared keys for roles this product does not have: {invented}")


@requires_agentcore_api
def test_a_cached_entry_is_genuinely_removed(permissions, monkeypatch):
    """End to end on the fake: write the real key, clear, assert it is gone.

    The two tests above assert the key TEXT. This one asserts the EFFECT, so a
    future refactor that changes how the key is built still has to leave the
    cache actually empty.
    """
    import agentcore.api.cache as cache
    from conftest import FakeRedis

    version = permissions.PERMISSION_VERSION
    key = f"role:{version}:super_admin"
    redis = FakeRedis({key: '["agentcore.view_dashboard"]'})

    _install_fake_cache(monkeypatch, redis)

    import asyncio
    asyncio.run(cache.clear_permission_cache(role="super_admin"))

    assert key not in redis.store, (
        f"{key!r} survived a clear. The endpoint returns success=True either "
        f"way, so nothing else would ever notice.")
