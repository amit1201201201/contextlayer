"""A person can be taken out of some products, and out of the organisation once nothing is left (deletion plan U1).

    PYTHONPATH=platform/backend python platform/backend/tests/test_a_person_can_be_removed.py

Each product hands over or deletes its own work and then calls `:remove` for itself. Whichever call removes the last
live role switches the person off, so ticking "Agent Fabric" alone leaves them working in Helix, and ticking both
signs them out everywhere. Adding them back switches them on again.
"""
from __future__ import annotations

import ast
import sys
from pathlib import Path

SRC = (Path(__file__).resolve().parents[1] / "app" / "api" / "tenancy.py").read_text(encoding="utf-8")
FAIL = 0


def chk(cond: bool, m: str) -> None:
    global FAIL
    print(("  ok    " if cond else "  FAIL  ") + m)
    FAIL += not cond


def body(name: str) -> str:
    fn = next(n for n in ast.walk(ast.parse(SRC)) if isinstance(n, ast.AsyncFunctionDef) and n.name == name)
    return ast.get_source_segment(SRC, fn)


rm = body("remove_principal")
chk("Depends(require_service_or_operator)" in rm, "a product may call it with its service key")
chk("no_revoker" in rm, "an unattributed removal is refused")
chk("UPDATE platform_role_bindings b SET revoked_at = now()" in rm and "DELETE FROM platform_role_bindings" not in rm,
    "roles are soft-revoked, so the access review still shows them")
chk("r.app = ANY(:apps)" in rm, "only the named products' roles go")
chk(rm.index("if not left:") < rm.index("status = 'deprovisioned'"), "switched off only when no role is left")
chk("is_active = false" in rm and "revoke_person" in rm and "deprovisioned_at IS NULL" in rm,
    "password and tokens stop only when the person is in no other organisation")
add = body("create_principal")
chk("status = 'active', deprovisioned_at = NULL" in add and "is_active = true" in add,
    "adding a removed person back switches them on again")
arc = body("archive_workspace")
chk("Depends(require_service_or_operator)" in arc, "U2: a product may archive a department with its service key")
chk("default_workspace" in arc and "_KEY_OF_DEFAULT" in arc, "U2: the Default workspace is refused")
chk("status = 'archived'" in arc and "DELETE FROM platform_org_units" not in arc, "U2: archived, never deleted")
chk("NOT x.scope_path <@" in arc and "_PLAIN_ROLE" in arc,
    "U2: only people whose only workspace it was move, and admins move as the plain role")
chk(arc.index("elsewhere = set(") < arc.index("for b in [b for b in live"),
    "U2: who works elsewhere is decided once, before any role moves (else their second product's role was left behind)")
dele, rest = body("delete_org"), body("restore_org")
chk("Depends(require_operator)" in dele and "Depends(require_operator)" in rest, "U3: only root deletes or restores an org")
chk("confirm_name" in dele and "status = 'soft_deleted'" in dele and "DELETE FROM platform_organizations" not in dele,
    "U3: the name is typed, and deleting is a status, never an erase")
chk("platform_sessions SET revoked_at" in dele and "revoke_person" in dele, "U3: everyone in it is signed out")
chk(dele.count("WHERE org_id = :o") >= 3,
    "U3: ONLY that org's people: every sign-out statement names the org (a role that bypasses RLS signed out all orgs)")
chk("COALESCE(o.status, 'active') IN ('active', 'provisioning')" in body("orgs_for_person"),
    "U3: a deleted org is nobody's when the products ask")
chk("revoked_reason = 'removed'" in rm, "a removal records which roles it took, so Activate gives back exactly those")
sus, act = body("suspend_principal"), body("activate_principal")
chk("status = 'suspended', deprovisioned_at = COALESCE" in sus and "UPDATE platform_role_bindings" not in sus,
    "Deactivate: switched off for every gate, and the roles are kept")
chk("WHERE id = :p AND status = 'active'" in sus, "Deactivate: a removed person stays removed")
chk("revoked_reason = 'removed'" in act and "INSERT INTO platform_role_bindings" in act
    and "'removed; given back'" in act, "Activate: the removal's roles come back once, as new bindings")
chk("archived_at IS NOT NULL" in act and "l.revoked_at IS NULL" in act,
    "Activate: never a role already live, nor one in an archived department")
chk("is_active = true" in act and "status IN ('suspended', 'deprovisioned')" in act, "Activate: they can sign in again")
chk(all("_may_switch(" in b and "no_actor" in b for b in (sus, act)), "both: attributed, and only by someone who "
    "administers the person's roles")
AUTH = (Path(__file__).resolve().parents[1] / "app" / "api" / "auth.py").read_text(encoding="utf-8")
chk("This account has been deactivated" in AUTH, "sign-in says why, once the password was right")
chk(AUTH.count("_every_org_deleted(conn, row[\"person_id\"])") == 2, "U3: sign-in and refresh are refused")
print("FAILED" if FAIL else "all passed")
sys.exit(1 if FAIL else 0)
