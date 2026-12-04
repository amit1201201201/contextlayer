"""Authorisation comes from the control plane. What still has to be true.

    agentfabric/backend/.venv/Scripts/python -m pytest agentcore/tests -q

The three-way source switch is gone -- the two sources were proved
identical for all seven roles, and a flag whose branches produce the same answer
is not a safety net. The tests that exercised those modes went with it. What is
left is everything that is still load-bearing:

  1. A control-plane outage serves AgentCore's standby answer and increments a
     counter. Never a 5xx, never a denial.
  2. The control plane's answer is ALIAS-EXPANDED at the seam, or every legacy
     guard checking an old spelling fails.
  3. Both real switch points -- the module-level resolver and PermissionChecker
     -- go through `resolve()`. A guard that resolves permissions some other way
     is a guard the control plane does not govern.
  4. `root` never reaches the resolver at all, so the highest-privilege path is
     the one this decoupling still does not move. Recorded, not endorsed.
"""

from __future__ import annotations

import asyncio

import pytest

from conftest import requires_agentcore


@pytest.fixture(autouse=True)
def _clean_counters():
    from agentcore.services.auth import authz_source as a
    a.reset_authz_counters()
    yield
    a.reset_authz_counters()


def _run(coro):
    return asyncio.run(coro)


@requires_agentcore
def test_an_outage_denies_and_is_counted(monkeypatch):
    """Property 3, INVERTED BY THE CUTOVER -- and the inversion is the point.

    This used to read "an outage must not change the answer": `resolve()` took
    a `legacy` thunk that read agentcore_role_permission, so an unreachable
    control plane was served AgentCore's own copy of the matrix.

    Both tables are gone. `platform_role_actions` already held every grant they
    did, per role, as a superset, so the copy was a weaker answer to the same
    question -- and, worse, one that could not reflect a REVOCATION. There is
    nothing left to fall back to and nothing that should be.

    So an outage now returns [] and the guards deny, which is what Helix has
    always done. The counter still has to move, or an outage is invisible.
    """
    from agentcore.services.auth import authz_source as a

    async def cp():
        raise ConnectionError("control plane is down")

    assert _run(a.resolve("consumer", control_plane=cp)) == [], (
        "an outage must deny, not serve a stale local answer")
    assert a.authz_counters().get(a.UNAVAILABLE) == 1


@requires_agentcore
def test_no_legacy_thunk_can_be_reintroduced():
    """The cutover, asserted where it can regress.

    A restored `legacy=` parameter would look like it worked -- the local answer
    is the one that is always available -- while silently serving grants the
    control plane may have taken away.
    """
    import inspect
    from agentcore.services.auth import authz_source as a

    assert "legacy" not in inspect.signature(a.resolve).parameters, (
        "resolve() takes a legacy thunk again; AgentCore must fail closed")


@requires_agentcore
def test_a_resolver_with_no_control_plane_denies_rather_than_raising():
    """A caller offering no thunk gets [], not a TypeError on a missing arg."""
    from agentcore.services.auth import authz_source as a

    assert _run(a.resolve("consumer")) == []


@requires_agentcore
def test_both_real_switch_points_go_through_the_shadow():
    """THE STRUCTURAL ONE.

    PermissionChecker (the guard on most routes) and /whoami both called
    `permission_cache.get_permissions_for_role` DIRECTLY, bypassing the
    module-level resolver. Wiring shadow into the resolver alone -- which is
    what the spec's "the switch point is get_permissions_for_role" produces --
    would have left the primary guard path unshadowed, and Gate G1's counter
    would have read zero because nothing was comparing.
    """
    import inspect
    from agentcore.services.auth import decorators, permissions

    resolver = inspect.getsource(permissions.get_permissions_for_role)
    assert "resolve" in resolver or "authz_source" in resolver, \
        "the module-level resolver does not go through resolve()"

    guard = inspect.getsource(decorators)
    assert "permission_cache.get_permissions_for_role" not in guard, (
        "PermissionChecker calls the cache method directly again, which "
        "bypasses the control-plane resolver entirely")
    assert "get_permissions_for_role" in guard, \
        "PermissionChecker no longer resolves permissions at all"


@requires_agentcore
@pytest.mark.parametrize("cache_present", [False, True])
def test_the_guard_actually_runs(monkeypatch, cache_present):
    """THE ONE THE SOURCE CHECK ABOVE CANNOT MAKE.

    test_both_real_switch_points_go_through_the_shadow asserts that certain
    strings do and do not appear in decorators.py. Every one of those
    assertions held while PermissionChecker raised UnboundLocalError on EVERY
    guarded route -- which is most of the admin and screen surface.

    DECO-03 wrapped the resolver call in `if permission_cache: <local import
    of get_permissions_for_role> else: <the same call>`. Two faults that
    combined into one 500:

      * `permission_cache` was imported BY VALUE at module scope, so it was
        bound to None once at import and never saw permissions.py assign the
        real service later -- the else branch always ran;
      * the local import inside the if branch made the name function-local for
        the whole function, so that else branch could not resolve it.

    Found by booting the app and calling /api/users/assignable-roles. So this
    asks the only question that would have caught it: does the guard admit a
    user who has the permission, and refuse one who does not -- with
    permission_cache in either state, since that was the branch selector.
    """
    from types import SimpleNamespace

    from fastapi import HTTPException

    from agentcore.services.auth import decorators, permissions

    monkeypatch.setattr(permissions, "permission_cache",
                        object() if cache_present else None)

    async def fake(role):
        return ["view_admin_page"] if role == "super_admin" else ["view_dashboard"]

    monkeypatch.setattr(permissions, "get_permissions_for_role", fake)

    guard = decorators.PermissionChecker(["view_admin_page"])

    allowed = SimpleNamespace(username="a", role="super_admin")
    assert asyncio.run(guard(current_user=allowed)) is allowed

    refused = SimpleNamespace(username="b", role="consumer")
    with pytest.raises(HTTPException) as exc:
        asyncio.run(guard(current_user=refused))
    assert exc.value.status_code == 403


@requires_agentcore
def test_the_control_plane_answer_is_alias_expanded(monkeypatch):
    """The seam translates BOTH ways, or the cutover breaks legacy guards.

    PERMISSION_ALIASES exists to "keep old permission checks working while
    roles move to assets-based keys": granting `view_assets_files_tab` must
    also grant `view_files_tab`, because a guard somewhere still checks the
    old spelling. AgentCore expands before answering.

    control_plane_actions_for_role did not, and that is not a cosmetic
    mismatch. After the cutover the alias keys would not have been served at
    all, so every legacy guard that checks one would have failed -- and while
    the two sources were still being compared the diff could never reach
    zero however correct the control plane's seed was.

    Found by running shadow mode against a real control plane for the first
    time: it explained 15 of root's 38-key gap and ALL of consumer's.
    """
    from agentcore.services.auth import authz_source as a
    from agentcore.services.auth.permissions import PERMISSION_ALIASES

    # A real alias pair, read from the table rather than hard-coded, so this
    # keeps testing something after the table is edited.
    src = next(k for k, v in PERMISSION_ALIASES.items() if v)
    alias = PERMISSION_ALIASES[src][0]

    class _Resp:
        status_code = 200

        @staticmethod
        def raise_for_status():
            return None

        @staticmethod
        def json():
            return {"actions": [f"agentcore.{src}"]}

    seen_headers: dict = {}

    class _Client:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            return False

        # `headers` is not optional padding. The real call carries the service
        # key -- this route is guarded, and without it every request 401'd,
        # `resolve()` swallowed it and served the legacy answer, so shadow mode
        # compared nothing while reporting a perfect score. A stub that cannot
        # accept the header would go red the moment the credential was added,
        # which is exactly what it did.
        # `timeout` is now a CALL argument, not a constructor one. The client is
        # shared and long-lived (services/http_client.py), so a per-call policy
        # can no longer be baked into its construction -- and a stub that does
        # not accept it fails with a TypeError that looks nothing like the
        # change that caused it.
        #
        # `headers` is not optional padding either. The real call carries the
        # service key -- this route is guarded, and without it every request
        # 401'd, `resolve()` swallowed it and served the legacy answer, so the
        # comparison ran on nothing while reporting a perfect score.
        async def get(self, _url, headers=None, timeout=None):
            seen_headers.update(headers or {})
            return _Resp()

    # PATCHED AT THE SHARED CLIENT, not at httpx. The call goes through
    # `http_client.client()` now, so replacing `httpx.AsyncClient` would stub
    # something this code path never constructs.
    from agentcore.services import http_client as _http
    monkeypatch.setattr(_http, "client", lambda: _Client())
    monkeypatch.setenv("PLATFORM_SERVICE_KEY", "test-service-key")

    got = _run(a.control_plane_actions_for_role("developer"))
    assert seen_headers.get("X-Service-Key") == "test-service-key", (
        "the control-plane call went out with no service key, so the guarded "
        f"route would 401 and the flag would be inert again: {seen_headers}")
    assert src in got, got
    assert alias in got, (
        f"the control plane granted {src!r} but the alias {alias!r} it implies "
        f"was not served, so every guard still checking {alias!r} would fail "
        f"after the cutover: {got}")


@requires_agentcore
def test_root_does_not_go_through_the_resolver_at_all(monkeypatch):
    """RECORDED, not endorsed. Measured 2026-08-07.

    `get_permissions_for_role` returns for role == "root" BEFORE it reaches
    resolve(), so root never consults the control plane, never increments a
    counter, and still receives AgentCore's own answer. Running six roles
    through the comparison produced five results, not six.

    Two consequences worth someone deciding on rather than discovering:

      * Gate G1's proof is `mismatch == 0`. For root that reads zero because
        nothing ever compared -- which the module's own docstring calls out
        as "a zero counter on a route nobody opened is not evidence".
      * After the cutover root still reads AgentCore's tables, so the highest-
        privilege path in the system is the one the decoupling does not move.

    This test does not argue root should change. It fails if the exemption
    stops being true, so that either way it is a decision someone made.
    """
    from agentcore.services.auth import authz_source as a
    from agentcore.services.auth import permissions as p
    a.reset_authz_counters()

    async def _boom(_role):
        raise AssertionError("root reached the control plane")

    monkeypatch.setattr(a, "control_plane_actions_for_role", _boom)
    monkeypatch.setattr(p, "control_plane_actions_for_role", _boom, raising=False)

    # root's branch reads agentcore_permission. Stub it, because the question
    # here is which CODE PATH root takes, not what is in a database -- and the
    # rest of this suite runs without one.
    class _Rows:
        @staticmethod
        def all():
            return ["view_dashboard"]

    class _Session:
        @staticmethod
        async def exec(_stmt):
            return _Rows()

    class _Scope:
        async def __aenter__(self):
            return _Session()

        async def __aexit__(self, *_):
            return False

    monkeypatch.setattr(p, "session_scope", lambda: _Scope())

    perms = _run(p.get_permissions_for_role("root"))

    assert perms, "root resolved to nothing"
    assert a.authz_counters() == {}, (
        "root now goes through the resolver -- that is a real change to the "
        "cutover's scope; update this test deliberately, and re-read Gate G1")
