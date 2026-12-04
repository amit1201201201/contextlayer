"""Every role lookup must say which product it means.

    agentfabric/backend/.venv/Scripts/python -m pytest agentfabric/tests -q

`Role` is now mapped to `platform_roles`, which holds BOTH products' roles, and
two keys exist under both:

    agentcore: business_user consumer department_admin developer
               leader_executive root super_admin
    helix:     consumer creator reviewer super_admin workspace_admin

So `Role.name == "super_admin"` is ambiguous on its own. It matches two rows,
and nothing about the result looks wrong -- you get a role, with the right
name, and a valid id.

WHY THIS IS A TEST AND NOT A COMMENT. The seven `_resolve_super_admin_*`
helpers are seven COPIES of the same query in seven files; the next one written
by hand will be copied from whichever the author found first. And the two
`platform_identity` sites do not merely read the ambiguous id, they WRITE it
into `agentcore_user_organization_membership.role_id` -- so a missing filter
there does not produce a wrong screen, it produces a wrong row that outlives
the request.

The check is source-level because the defect is a MISSING clause. A behavioural
test needs a database holding both products' roles to distinguish "filtered"
from "there happened to be only one match", and an estate with no Helix roles
seeded would pass while being exactly as wrong.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

AGENTCORE = (Path(__file__).resolve().parents[1] / "backend" / "base" /
             "agentcore")

# Every module that names Role in a query. Kept explicit rather than globbed:
# a new file that queries Role should fail the coverage test below and be added
# here deliberately, not be silently absent from the sweep.
# WAS NINE. The seven `_resolve_super_admin_*` copies each ran their own
# Role.name join and each needed its own app filter; they now delegate to
# `services/auth/super_admin.py`, which asks the control plane for a binding
# and never touches `Role` at all. Two query sites remain, and the sweep below
# fails if a third appears without being listed.
QUERY_SITES = [
    "api/users.py",
    "services/auth/platform_identity.py",
]


def _source(rel: str) -> str:
    # utf-8-sig, not utf-8: api/approvals.py carries a BOM, and
    # ast.parse rejects U+FEFF as a non-printable character.
    return (AGENTCORE / rel).read_text(encoding="utf-8-sig")


def _role_name_predicates(tree: ast.AST) -> int:
    """Count comparisons against `Role.name`, however they are spelled.

    Catches `Role.name == x`, `func.lower(Role.name) == x` and
    `Role.name.in_([...])` alike, because all three are the ambiguous form.
    """
    found = 0
    for node in ast.walk(tree):
        # Role.name.in_([...])
        if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                and node.func.attr == "in_"):
            inner = node.func.value
            if (isinstance(inner, ast.Attribute) and inner.attr == "name"
                    and isinstance(inner.value, ast.Name)
                    and inner.value.id == "Role"):
                found += 1
        # Role.name == x   /   func.lower(Role.name) == x
        if isinstance(node, ast.Compare):
            for side in [node.left, *node.comparators]:
                for sub in ast.walk(side):
                    if (isinstance(sub, ast.Attribute) and sub.attr == "name"
                            and isinstance(sub.value, ast.Name)
                            and sub.value.id == "Role"):
                        found += 1
                        break
    return found


def _app_filters(tree: ast.AST) -> int:
    """Count `Role.app == "agentcore"` comparisons."""
    found = 0
    for node in ast.walk(tree):
        if not isinstance(node, ast.Compare):
            continue
        if not (isinstance(node.left, ast.Attribute)
                and node.left.attr == "app"
                and isinstance(node.left.value, ast.Name)
                and node.left.value.id == "Role"):
            continue
        if any(isinstance(c, ast.Constant) and c.value == "agentcore"
               for c in node.comparators):
            found += 1
    return found


@pytest.mark.parametrize("rel", QUERY_SITES)
def test_every_role_name_lookup_is_scoped_to_agentcore(rel: str) -> None:
    tree = ast.parse(_source(rel))
    predicates, filters = _role_name_predicates(tree), _app_filters(tree)

    assert predicates > 0, (
        f"{rel} is listed as a Role query site but no longer queries "
        f"Role.name -- remove it from QUERY_SITES")
    assert filters >= predicates, (
        f"{rel} has {predicates} Role.name predicate(s) but only {filters} "
        f'Role.app == "agentcore" filter(s). An unscoped lookup matches '
        f"Helix's role of the same key -- super_admin and consumer exist "
        f"under both products.")


def test_no_query_site_is_missing_from_the_sweep() -> None:
    """A new file that queries Role must be added to QUERY_SITES, not skipped.

    Without this the parametrised test above passes trivially for any module
    nobody remembered to list -- which is precisely the module most likely to
    have been written by copying one of the seven existing helpers.
    """
    listed = {AGENTCORE / rel for rel in QUERY_SITES}
    unlisted = []
    for path in [*(AGENTCORE / "api").rglob("*.py"),
                 *(AGENTCORE / "services").rglob("*.py")]:
        if path in listed or "models" in path.parts:
            continue
        try:
            tree = ast.parse(path.read_text(encoding="utf-8-sig"))
        except (SyntaxError, UnicodeDecodeError):
            continue
        if _role_name_predicates(tree):
            unlisted.append(str(path.relative_to(AGENTCORE)).replace("\\", "/"))
    assert not unlisted, (
        f"these modules query Role.name but are not in QUERY_SITES, so their "
        f"app filter is never checked: {unlisted}")


def test_the_model_points_at_the_control_plane() -> None:
    """`Role` must not acquire a local table again."""
    src = _source("services/database/models/role/model.py")
    assert '__tablename__ = "platform_roles"' in src, (
        "Role no longer maps platform_roles")
    assert "agentcore_role" not in src.split('"""', 2)[-1], (
        "Role's code references agentcore_role, which was dropped")


def test_the_dropped_models_are_gone() -> None:
    assert not (AGENTCORE / "services/database/models/role_permission").exists(), (
        "the RolePermission model is back; agentcore_role_permission was dropped")
    assert not (AGENTCORE / "api/roles.py").exists(), (
        "api/roles.py is back -- the control plane serves this CRUD at "
        "platform/v1/roles and the console already calls it")


def test_the_dropped_admin_column_is_never_read() -> None:
    """`department.admin_user_id` does not exist, and reading it raises.

    The column went with `agentcore_department`, and the `Department` model no
    longer declares it -- so `department.admin_user_id` is an AttributeError,
    not a None. Eleven reads survived the cutover across five modules, every
    one of them on an approval-routing path, and every one of them turning a
    400 the caller could act on into a 500 nobody could.

    They were missed because the cutover swept for the TABLE name and these
    read the ATTRIBUTE. This test sweeps for the attribute.
    """
    offenders = []
    for path in [*(AGENTCORE / "api").rglob("*.py"),
                 *(AGENTCORE / "services").rglob("*.py")]:
        try:
            tree = ast.parse(path.read_text(encoding="utf-8-sig"))
        except (SyntaxError, UnicodeDecodeError):
            continue
        for node in ast.walk(tree):
            # `<anything>.admin_user_id` as a READ. Assignment targets and
            # keyword arguments named admin_user_id are a different thing --
            # `ApprovalRequest(admin_user_id=...)` names a column on another
            # table entirely.
            if (isinstance(node, ast.Attribute) and node.attr == "admin_user_id"
                    and isinstance(node.ctx, ast.Load)):
                offenders.append(
                    f"{str(path.relative_to(AGENTCORE)).replace(chr(92), '/')}"
                    f":{node.lineno}")
    assert not offenders, (
        f"these read department.admin_user_id, which no longer exists and "
        f"raises AttributeError: {offenders}")
