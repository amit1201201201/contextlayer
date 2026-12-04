"""Changing a role without a password skips the gate. DECO-01.5.c.

    agentfabric/backend/.venv/Scripts/python -m pytest agentcore/tests -q

THE DEFECT. In `PATCH /api/v1/users/{user_id}` (api/users.py), the
role-assignability check and the `is_superuser` recompute both sat INSIDE
`if update_password:`:

    if update_password:                                    # :2214
        ...
        if user_update.role:                               # :2218
            assignable_roles = await _assignable_roles_for_creator(...)
            if user_update.role not in assignable_roles:   # :2221
                raise HTTPException(403, ...)
            user_update.is_superuser = ...                 # :2223

So `PATCH {"role": "root"}` WITHOUT a password takes neither branch. The role
is written unchecked, `_assignable_roles_for_creator` never runs, and
`is_superuser` is never recomputed.

Two consequences:

  * PRIVILEGE ESCALATION. Anyone who can reach this route -- it needs
    `view_admin_page` -- can grant any role including `root`, bypassing the
    rule that a department_admin may not create a super_admin.
  * It is the mechanical source of the `role` <-> `is_superuser` divergence
    seen in the data, because one path recomputes the flag and the other does
    not.

WHY IT MATTERS FOR DECOUPLING, beyond being a live security bug: Gate G2
backfills AgentCore's roles into control-plane bindings. Backfilling before
this is fixed would faithfully replicate every escalated role into the new
system and call it the baseline.

TESTED STRUCTURALLY, NOT BEHAVIOURALLY. `agentcore.api.users` does not import
in this venv (fastapi/fastapi-pagination -- see conftest), and the defect is
one of code STRUCTURE: is the gate nested under the password branch or not?
An AST check answers exactly that question and runs everywhere.
"""

from __future__ import annotations

import ast
from pathlib import Path

USERS_PY = (Path(__file__).resolve().parents[1] / "backend" / "base" /
            "agentcore" / "api" / "users.py")


def _patch_handler() -> ast.AST:
    tree = ast.parse(USERS_PY.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        src = ast.dump(node)
        if "update_password" in src and "_assignable_roles_for_creator" in src:
            return node
    raise AssertionError(
        "could not find the PATCH handler that gates role assignment; "
        "this test is written against api/users.py and must be re-read")


def _names_under(node: ast.AST) -> set[str]:
    out = set()
    for sub in ast.walk(node):
        if isinstance(sub, ast.Name):
            out.add(sub.id)
        elif isinstance(sub, ast.Attribute):
            out.add(sub.attr)
    return out


def test_role_gate_is_not_nested_under_the_password_branch() -> None:
    """The whole defect, asked as a structural question."""
    handler = _patch_handler()

    password_branches = [
        n for n in ast.walk(handler)
        if isinstance(n, ast.If) and "update_password" in _names_under(n.test)
    ]
    assert password_branches, (
        "no `if update_password:` found -- the handler changed shape and this "
        "test must be re-read rather than deleted")

    for branch in password_branches:
        inside = set()
        for stmt in branch.body:
            inside |= _names_under(stmt)
        assert "_assignable_roles_for_creator" not in inside, (
            "the role-assignability gate is nested inside `if update_password:`. "
            "A PATCH that changes `role` and omits `password` therefore skips "
            "it entirely, so any role -- including root -- can be assigned by "
            "anyone who can reach this route.")


def test_is_superuser_is_recomputed_outside_the_password_branch() -> None:
    """The other half: the flag must not depend on a password being sent."""
    handler = _patch_handler()

    password_branches = [
        n for n in ast.walk(handler)
        if isinstance(n, ast.If) and "update_password" in _names_under(n.test)
    ]
    nested_assignments = []
    for branch in password_branches:
        for stmt in branch.body:
            for sub in ast.walk(stmt):
                if isinstance(sub, ast.Assign):
                    for t in sub.targets:
                        if isinstance(t, ast.Attribute) and t.attr == "is_superuser":
                            nested_assignments.append(sub.lineno)
    assert not nested_assignments, (
        f"is_superuser is recomputed only inside `if update_password:` "
        f"(line(s) {nested_assignments}). A role change without a password "
        f"leaves the flag stale, which is the mechanical source of the "
        f"role/is_superuser divergence in the data.")


def test_the_gate_still_exists_somewhere() -> None:
    """Lifting it out must not mean deleting it."""
    handler = _patch_handler()
    names = _names_under(handler)
    assert "_assignable_roles_for_creator" in names, (
        "the assignability gate is gone entirely -- it was supposed to move "
        "out of the password branch, not disappear")
    assert "normalize_role" in names, \
        "the role is no longer normalised before being checked"
