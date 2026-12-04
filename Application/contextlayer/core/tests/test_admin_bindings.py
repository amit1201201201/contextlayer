"""The Helix admin page: list, grant, revoke. And the boundary it must not cross.

    contextlayer/core/.venv/Scripts/python -m pytest \
        contextlayer/core/tests/test_admin_bindings.py -q

AgentCore has an Admin Page -- people, their organisation and department, their
role, and a New User form. Helix had none: bindings could be made from the
control-plane console and from nowhere inside the product, so whoever ran a
workspace had to leave it to change who worked in it.

THE PROPERTY THAT MATTERS MOST IS WHAT THIS DOES *NOT* DO. `helix_app_rw` holds
no privilege on `platform_role_bindings`, `platform_principals` or
`platform_org_units` -- none at all, deliberately, and `agentcore_app` is the
same. So these routes PROXY to the control plane over HTTP with a service key.
A product that keeps its own copy of who-may-do-what is the split truth this
whole workstream removed, and a SQL query against a platform table here would
be that copy starting.
"""

from __future__ import annotations

import ast
import pathlib

import pytest

CORE = pathlib.Path(__file__).resolve().parents[1]
ADMIN = CORE / "app" / "api" / "admin_routes.py"
TENANCY = CORE.parents[1] / "platform" / "backend" / "app" / "api" / "tenancy.py"


def _src(p: pathlib.Path) -> str:
    return p.read_text(encoding="utf-8-sig")


def test_the_admin_routes_exist_and_are_mounted() -> None:
    src = _src(ADMIN)
    assert "/admin/bindings" in src
    main = _src(CORE / "app" / "main.py")
    assert "admin_router" in main, (
        "the admin router is not registered; the endpoints exist and are "
        "unreachable")


def test_every_admin_route_requires_role_grant() -> None:
    """Granting a role is not the same act as approving somebody's work.

    `role.grant` is held by `super_admin` and `workspace_admin` and NOT by
    `reviewer` -- a reviewer judges content; an admin decides who may act. That
    is the same split AgentCore draws around `department_admin`.
    """
    tree = ast.parse(_src(ADMIN))
    routes = [n for n in ast.walk(tree)
              if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
              and any(isinstance(d, ast.Call)
                      and getattr(d.func, "attr", "") in {"get", "post", "delete"}
                      for d in n.decorator_list)]
    assert routes, "no routes found in admin_routes.py"
    for fn in routes:
        deco = "".join(ast.unparse(d) for d in fn.decorator_list)
        assert "role.grant" in deco, (
            f"{fn.name} does not require role.grant; a reviewer or creator "
            f"could change who holds which role")


def test_the_admin_routes_hold_no_sql_against_platform_tables() -> None:
    """THE BOUNDARY. Helix must never read the binding tables directly.

    It has no privilege to, so a query here would fail in production and
    succeed in development connecting as postgres -- the exact shape of the
    four defects this workstream already found. Worse, a query that DID work
    would be the second copy of the truth starting.
    """
    src = _src(ADMIN)
    for table in ("platform_role_bindings", "platform_principals",
                  "platform_org_units", "platform_roles"):
        # Naming it in prose is how the reason survives; selecting from it is
        # the defect.
        for line in src.splitlines():
            if table in line and not line.lstrip().startswith(("#", "*", '"', "'")):
                assert "SELECT" not in line.upper() and "FROM" not in line.upper(), (
                    f"admin_routes queries {table} directly: {line.strip()!r}")


def test_only_helix_bindings_are_listed() -> None:
    """The same organisation's AgentCore grants are not this screen's business.

    Listing another product's bindings invites somebody to revoke one from the
    wrong place -- and the revoke button here calls Helix, which would proxy it
    happily.
    """
    src = _src(ADMIN)
    assert 'b.get("app") == "helix"' in src, (
        "the admin list is no longer filtered to Helix bindings")


def test_an_unknown_role_is_refused_here_not_forwarded() -> None:
    """A typo should be named by the product the operator is looking at."""
    src = _src(ADMIN)
    assert "HELIX_ROLES" in src and "admin.unknown_role" in src
    from app.api.admin_routes import HELIX_ROLES

    assert set(HELIX_ROLES) == {
        "super_admin", "workspace_admin", "reviewer", "creator", "consumer"}, (
        "the admin page offers a role Helix does not have, or is missing one")


def test_the_grant_names_who_made_it() -> None:
    """`granted_by` is NOT NULL, and a service has no session to read it from.

    The control plane cannot know who is behind a machine-to-machine call, so
    Helix states the acting principal. Without it the grant is unattributed --
    the one thing an access review cannot resolve.
    """
    # PARSED, NOT GREPPED. `acting_person_id` is named in this module's own
    # docstring, so a substring check passes while the POST body has lost it --
    # which is exactly the mutation that escaped the first version of this
    # test, and the same shape as the break-glass guard in Phase D.
    tree = ast.parse(_src(ADMIN))
    payload_keys: set[str] = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        if getattr(node.func, "attr", "") != "post":
            continue
        for kw in node.keywords:
            if kw.arg == "json" and isinstance(kw.value, ast.Dict):
                payload_keys |= {
                    k.value for k in kw.value.keys
                    if isinstance(k, ast.Constant) and isinstance(k.value, str)}
    assert payload_keys, "the grant no longer POSTs a JSON body"
    assert "acting_person_id" in payload_keys, (
        f"the grant body is {sorted(payload_keys)}; it no longer names the "
        f"acting principal, so the control plane must write granted_by NULL "
        f"or refuse the call")


def test_the_control_plane_accepts_a_service_caller_on_these_routes() -> None:
    """Both halves have to change together, or the page 401s forever.

    `bindings/all` and `POST /bindings` were `require_operator` -- a HUMAN
    guard. That is the same defect that made every department resolve to "no
    admin" for three days: a service calling a human-guarded route gets 401,
    and a caller that turns 401 into an empty list looks like an empty estate.
    """
    if not TENANCY.exists():                                # pragma: no cover
        pytest.skip("the platform backend is not in this checkout")
    src = _src(TENANCY)

    for fn in ("list_bindings", "create_binding"):
        block = src.split(f"async def {fn}(", 1)
        assert len(block) == 2, f"{fn} is gone from tenancy.py"
        signature = block[1].split(") -> Any:", 1)[0]
        assert "require_service_or_operator" in signature, (
            f"{fn} is human-guarded again; the Helix admin page cannot call it")


def test_an_unattributed_grant_is_refused_by_the_control_plane() -> None:
    """Named error beats a constraint violation.

    `rb_binding_has_role_and_grantor` would reject it anyway; refusing at the
    route says WHICH field is missing rather than which constraint fired.
    """
    if not TENANCY.exists():                                # pragma: no cover
        pytest.skip("the platform backend is not in this checkout")
    assert "no_grantor" in _src(TENANCY), (
        "create_binding no longer refuses a grant that names nobody")


def test_revocation_is_soft() -> None:
    """The evidence that access was once held is the point of the record."""
    if not TENANCY.exists():                                # pragma: no cover
        pytest.skip("the platform backend is not in this checkout")
    src = _src(TENANCY)
    block = src.split("async def revoke_binding(", 1)[1].split("\nasync def ", 1)[0]
    assert "revoked_at = now()" in block, "revocation no longer sets revoked_at"
    assert "DELETE FROM platform_role_bindings" not in block, (
        "revocation now deletes the row, removing the evidence it existed")
