"""Where a department's admin comes from. ORG-UNITS PLAN, phase 6.

    agentfabric/backend/.venv/Scripts/python -m pytest agentfabric/tests -q

THIS FILE USED TO TEST A SHADOW MODE, AND WAS RIGHT TO. `resolve()` took the
column as a second argument, `DEPT_ADMIN_FROM_BINDINGS` defaulted to off, and
the properties worth pinning were about NOT changing behaviour: default off
returns `department.admin_user_id` and makes no network call; an outage falls
back to the column; a department with no binding is a backfill gap rather than a
conflict. The gate was to open when the disagreement counter read zero.

That gate is closed and the cutover is done. The control plane is the only
answer now -- `department_admin` is a role in `platform_roles`, a department is
a `platform_org_units` row, and who administers it is a binding at that scope.
There is no column left to fall back to, so the shadow-mode properties are not
merely untested, they are unrepresentable.

WHAT REPLACES THEM. The properties that matter after a cutover are the failure
modes, because they are the ones that quietly grant or withhold access:

  1. No binding returns None. It must NOT invent an admin.
  2. An outage returns None. It must NOT guess, and it must not raise --
     the caller turns None into a refusal it can explain.
  3. The exact scope answers, never an ancestor: an org-level Super Admin
     inherits authority over a department but is not its ADMIN, and routing a
     departmental approval to them would be wrong.
  4. A department with no scope path resolves to None rather than throwing.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

from conftest import code_of, requires_agentcore

APPROVALS_PY = (Path(__file__).resolve().parents[1] / "backend" /
                "base" / "agentcore" / "api" / "approvals.py")
DEPT_ADMIN_PY = (Path(__file__).resolve().parents[1] / "backend" / "base" /
                 "agentcore" / "services" / "auth" / "dept_admin.py")


def _dept(scope_path="org.acme.finance", org_id=None):
    return SimpleNamespace(scope_path=scope_path, org_id=org_id or uuid4())


@requires_agentcore
def test_no_binding_resolves_to_nobody(monkeypatch):
    """The department exists, nobody is bound. It must not invent an admin."""
    from agentcore.services.auth import dept_admin as d

    async def _none(org_id, scope_path):
        return None

    monkeypatch.setattr(d, "control_plane_department_admin", _none)
    assert asyncio.run(d.resolve(_dept())) is None


@requires_agentcore
def test_an_outage_resolves_to_nobody_and_does_not_raise(monkeypatch):
    """A control plane that cannot answer must not be turned into a guess.

    Returning None lets the caller refuse with a sentence a person can act on.
    Raising here would surface as a 500 on an approval screen instead.
    """
    from agentcore.services.auth import dept_admin as d

    async def _down(org_id, scope_path):
        raise ConnectionError("control plane is down")

    monkeypatch.setattr(d, "control_plane_department_admin", _down)
    assert asyncio.run(d.resolve(_dept())) is None


@requires_agentcore
def test_an_unprojected_department_is_not_an_error(monkeypatch):
    """No scope path means the department was never projected onto the tree."""
    from agentcore.services.auth import dept_admin as d

    async def _boom(org_id, scope_path):  # must never be reached
        raise AssertionError("the control plane must not be consulted "
                             "without a scope path")

    monkeypatch.setattr(d, "control_plane_department_admin", _boom)
    assert asyncio.run(d.resolve(_dept(scope_path=None))) is None


@requires_agentcore
def test_the_bound_admin_is_returned_as_an_agentcore_user(monkeypatch):
    """The binding names a PRINCIPAL; the caller needs an agentcore_user.id.

    This used to assert that `resolve()` returned the control plane's answer
    unchanged, and that was wrong in a way nothing caught: every caller hands
    the result to `session.get(User, ...)`, which returns None for a principal
    id. The approval would then show no approver and nothing would say why.
    So the translation is the property worth pinning, not the pass-through.
    """
    from agentcore.services.auth import dept_admin as d

    principal, user = uuid4(), uuid4()

    async def _bound(org_id, scope_path):
        return principal

    async def _translate(principal_id):
        assert principal_id == principal, (
            "resolve() translated something other than the bound principal")
        return user

    monkeypatch.setattr(d, "control_plane_department_admin", _bound)
    monkeypatch.setattr(d, "_agentcore_user_for_principal", _translate)
    assert asyncio.run(d.resolve(_dept())) == user


@requires_agentcore
def test_a_principal_with_no_agentcore_user_resolves_to_nobody(monkeypatch):
    """Granted in the console, never signed in to AgentFabric. A real state."""
    from agentcore.services.auth import dept_admin as d

    async def _bound(org_id, scope_path):
        return uuid4()

    async def _unmapped(principal_id):
        return None

    monkeypatch.setattr(d, "control_plane_department_admin", _bound)
    monkeypatch.setattr(d, "_agentcore_user_for_principal", _unmapped)
    assert asyncio.run(d.resolve(_dept())) is None


def test_the_scope_is_exact_not_a_prefix():
    """An org-level admin inherits authority but is not the department's admin.

    Source-level, because the distinction lives in the query rather than in a
    branch: a prefix match (`<@`, `ltree` ancestry) would silently return the
    organisation's Super Admin as every department's admin, and route every
    departmental approval to them.
    """
    src = code_of(DEPT_ADMIN_PY)
    assert "scope_path = b.scope_path" in src or "scope_path=b.scope_path" in src, (
        "the binding lookup no longer matches the scope EXACTLY")
    assert " <@ " not in src, (
        "an ancestry match crept into the department-admin lookup; an "
        "org-scoped binding would be treated as a department admin")


def test_no_column_is_consulted_any_more():
    """The cutover, asserted where it can regress.

    A reintroduced `department.admin_user_id` read would restore the exact
    split-truth this removed -- and it would look like it worked, because the
    column is the answer that is always present.
    """
    src = code_of(DEPT_ADMIN_PY)
    assert "legacy_admin_user_id" not in src, (
        "the legacy column argument is back in dept_admin")
    assert "DEPT_ADMIN_FROM_BINDINGS" not in src, (
        "the shadow-mode flag is back; the control plane is the only answer")


def test_the_resolver_actually_consults_this_module():
    """approvals.py must route through the resolver, not read a field itself."""
    src = code_of(APPROVALS_PY)
    assert "dept_admin" in src, (
        "approvals.py no longer consults the department-admin resolver")
    assert "dept.admin_user_id" not in src, (
        "approvals.py reads the removed column directly")
