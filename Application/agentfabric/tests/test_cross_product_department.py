"""Create-in-both-products: the AgentCore half, pinned.

A department and a Helix workspace are one `platform_org_units` row — the
cross-product tick mints a SECOND role binding (`helix.workspace_admin`) for
the same person at the same scope, never a second department. Three things
can silently regress, so each is asserted where it would break:

* the `products` field must stay DECLARED on `UserCreate` — Pydantic drops an
  undeclared field without an error, which is exactly how the model
  registry's own `products` was lost at three layers (ee6ad4b7);
* the Helix twin must target `helix.workspace_admin`, not a re-spelling;
* the tick must be honoured only for a root / super-admin creator — the
  branch it lives in is super-admin-only today, and the explicit check is
  what keeps that true if the branch ever moves.
"""
from __future__ import annotations

from pathlib import Path

from conftest import code_of, literals_of

_BASE = Path(__file__).resolve().parents[1] / "backend" / "base" / "agentcore"
USERS_PY = _BASE / "api" / "users.py"
DEPT_ADMIN_PY = _BASE / "services" / "auth" / "dept_admin.py"
USER_MODEL_PY = _BASE / "services" / "database" / "models" / "user" / "model.py"


def test_the_products_field_is_declared_on_usercreate():
    """Undeclared, Pydantic drops it and the checkbox does nothing."""
    import sys

    sys.path.insert(0, str(_BASE.parent))
    from agentcore.services.database.models.user.model import UserCreate

    assert "products" in UserCreate.model_fields, (
        "UserCreate no longer declares `products`; the cross-product tick is "
        "being silently dropped at the API boundary")


def test_the_helix_twin_targets_the_helix_role():
    """The grant must resolve `helix.workspace_admin` from the catalogue."""
    lits = literals_of(DEPT_ADMIN_PY)
    sql = " ".join(lits)
    assert "'helix'" in sql and "'workspace_admin'" in sql, (
        "grant_helix_workspace_admin no longer resolves helix.workspace_admin")


def test_add_user_honours_the_tick_only_for_super_admins():
    """The flag is read in code, gated on the creator's role.

    The COMBINED condition is asserted, not its two halves separately:
    `{"root", "super_admin"}` appears in several other role checks in
    users.py, so a half-assertion passes on the wrong occurrence — which is
    exactly how the first version of this test missed a mutation that
    removed the gate. `code_of` unparses via ast, normalising quotes to
    single and the condition onto one line."""
    src = code_of(USERS_PY)
    assert "grant_helix_workspace_admin" in src, (
        "add_user no longer writes the Helix twin binding")
    assert (
        "'helix' in (user.products or []) and "
        "creator_role in {'root', 'super_admin'}" in src
    ), (
        "the cross-product tick is no longer the guarded condition "
        "`'helix' in products AND creator is root/super_admin`")
