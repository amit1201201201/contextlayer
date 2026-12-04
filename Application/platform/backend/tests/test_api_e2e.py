#!/usr/bin/env python3
"""End to end over /platform/v1, as the application role.

    PLATFORM_DATABASE_URL=postgresql://platform_app_rw:...@host/db \
      python platform/backend/tests/test_api_e2e.py

Walks the sequence a real first-time setup performs, and asserts the two things
that are new rather than merely working:

  1. `POST /orgs/{id}/workspaces` — a capability AgentCore has never had.
     Verified: api/organizations.py and api/departments.py each expose exactly
     one route, a DELETE, and an organisation appears today only as a side
     effect of POST /users/ (users.py:1299).

  2. `GET /me/capabilities?product=...` — the same person, the same login, the
     same scope, resolving to DIFFERENT action sets per product, out of one
     table, with no translation anywhere. That is decision 010's whole claim
     and it is either true in this test or it is not true.
"""

from __future__ import annotations

import os
import sys
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import _loop_policy  # noqa: F401,E402  -- psycopg + Windows; see the module
import _as_operator  # noqa: E402  -- every write route needs an operator now

PASSED, FAILED = [], []


def ok(w: str) -> None:
    PASSED.append(w)
    print(f"  ok    {w}")


def bad(w: str, d: str = "") -> None:
    FAILED.append(w)
    print(f"  FAIL  {w}")
    if d:
        print(f"        {d}")


def main() -> int:
    if not os.environ.get("PLATFORM_DATABASE_URL"):
        print("SKIP: PLATFORM_DATABASE_URL is not set.")
        return 0

    from fastapi.testclient import TestClient
    from sqlalchemy import create_engine, text

    from app.main import app

    admin_dsn = os.environ["PLATFORM_ADMIN_DSN"]
    if admin_dsn.startswith("postgresql://"):
        admin_dsn = admin_dsn.replace("postgresql://", "postgresql+psycopg://", 1)
    admin = create_engine(admin_dsn)
    slug = f"acme-{uuid.uuid4().hex[:8]}"

    with TestClient(app, headers=_as_operator.headers()) as c:
        print("\n=== 1 · create an organisation ===")
        r = c.post("/platform/v1/orgs", json={
            "name": slug, "tier": "standard"})
        if r.status_code == 201:
            org = r.json()["id"]
            ok(f"POST /orgs -> 201 {org[:8]}  (one act; BOTH products see it)")
        else:
            bad("POST /orgs", f"{r.status_code} {r.text[:200]}")
            return 1

        print("\n=== 2 · the same slug twice -> typed 409, not a 500 ===")
        r = c.post("/platform/v1/orgs", json={
            "name": slug, "tier": "standard"})
        env = r.json().get("detail", {}).get("error", {})
        if r.status_code == 409 and env.get("reason_code") == "name_taken":
            ok("a duplicate name -> 409 conflict / name_taken, in the error envelope")
        else:
            bad("duplicate slug", f"{r.status_code} {r.text[:160]}")

        print("\n=== 3 · create a department — the NET-NEW capability ===")
        r = c.post(f"/platform/v1/orgs/{org}/workspaces",
                   json={"kind": "domain", "key": "finance", "name": "Finance"})
        if r.status_code == 201:
            dom = r.json()
            ok(f"POST .../workspaces (domain) -> 201  scope_path={dom['scope_path']}")
        else:
            bad("create domain", f"{r.status_code} {r.text[:200]}")
            return 1

        r = c.post(f"/platform/v1/orgs/{org}/workspaces",
                   json={"kind": "workspace", "key": "fin-ops",
                         "name": "Finance Ops", "parent_id": dom["id"]})
        if r.status_code == 201:
            ws = r.json()
            ok(f"POST .../workspaces (workspace under it) -> 201  {ws['scope_path']}")
        else:
            bad("create workspace", f"{r.status_code} {r.text[:200]}")
            return 1

        print("\n=== 4 · a workspace under a workspace is refused by the DATABASE ===")
        r = c.post(f"/platform/v1/orgs/{org}/workspaces",
                   json={"kind": "domain", "key": "nested", "name": "Nested",
                         "parent_id": ws["id"]})
        if r.status_code == 422:
            ok("a domain naming a workspace as parent -> 422 parent_scope_not_found")
        else:
            bad("nested domain", f"{r.status_code} {r.text[:160]}")

        print("\n=== 5 · ltree prefix filtering ===")
        r = c.get(f"/platform/v1/orgs/{org}/workspaces",
                  params={"scope_path_prefix": dom["scope_path"]})
        paths = [u["scope_path"] for u in r.json()]
        if r.status_code == 200 and ws["scope_path"] in paths and len(paths) == 2:
            ok(f"scope_path <@ '{dom['scope_path']}' returns the domain and its child")
        else:
            bad("prefix filter", f"{r.status_code} {paths}")

        # --- bind one person in BOTH products, at the same scope --------------
        print("\n=== 6 · ONE person, ONE scope, TWO products ===")
        subject = uuid.uuid4()
        with admin.begin() as conn:
            conn.execute(text("SELECT set_config('app.org_id', :o, true)"), {"o": org})
            conn.execute(text("""
                INSERT INTO platform_principals (id, org_id, type, email, display_name)
                VALUES (:s, :o, 'human', :e, 'Priya')
            """), {"s": subject, "o": org, "e": f"priya-{subject.hex[:6]}@pwc.com"})
            for app_name, role_key in (("agentcore", "department_admin"),
                                       ("helix", "workspace_admin")):
                # scope_id is required for any scope_type other than 'org'
                # -- rb_scoped_kinds_name_a_scope. Omitting it is refused, which
                # this test discovered by being wrong first.
                conn.execute(text("""
                    INSERT INTO platform_role_bindings
                      (org_id, kind, subject_id, role_id, scope_type, scope_id,
                       scope_path, granted_by)
                    SELECT :o, 'binding', :s, r.id, 'workspace', :sid,
                           CAST(:p AS ltree), :s
                      FROM platform_roles r WHERE r.app = :a AND r.key = :k
                """), {"o": org, "s": subject, "sid": ws["id"],
                       "p": ws["scope_path"], "a": app_name, "k": role_key})

        seen = {}
        for product in ("agentcore", "helix"):
            r = c.get("/platform/v1/me/capabilities", params={
                "org_id": org, "subject_id": str(subject),
                "product": product, "scope_path": ws["scope_path"]})
            if r.status_code != 200:
                bad(f"/me/capabilities?product={product}", f"{r.status_code} {r.text[:160]}")
                continue
            seen[product] = set(r.json()["actions"])
            ok(f"{product:10} -> {len(seen[product])} actions")

        if len(seen) == 2:
            ac, hx = seen["agentcore"], seen["helix"]
            if ac and hx and not (ac & hx):
                ok("the two action sets are DISJOINT — no leakage across products")
            else:
                bad("action sets overlap or are empty", f"shared={sorted(ac & hx)[:5]}")
            if all(a.startswith("agentcore.") for a in ac):
                ok("AgentCore sees only agentcore.* — never the string 'workspace_admin'")
            else:
                bad("AgentCore saw a foreign action", str(sorted(ac)[:4]))
            if all(a.startswith("helix.") for a in hx):
                ok("Helix sees only helix.* — never the string 'department_admin'")
            else:
                bad("Helix saw a foreign action", str(sorted(hx)[:4]))

        print("\n=== 7 · access:check, batched, and it says no when it should ===")
        r = c.post("/platform/v1/access:check", json={
            "org_id": org, "subject_id": str(subject), "product": "helix",
            "checks": [
                {"action_key": "helix.product.promote.test", "scope_path": ws["scope_path"]},
                {"action_key": "helix.secret.reveal", "scope_path": ws["scope_path"]},
                {"action_key": "helix.product.promote.test", "scope_path": "org.elsewhere"},
            ]})
        res = r.json().get("results", {})
        grants = res.get(f"helix.product.promote.test@{ws['scope_path']}")
        denies = res.get(f"helix.secret.reveal@{ws['scope_path']}")
        offscope = res.get("helix.product.promote.test@org.elsewhere")
        if grants is True:
            ok("workspace_admin CAN promote to Test at its own scope")
        else:
            bad("expected an allow", str(res))
        if denies is False:
            ok("workspace_admin CANNOT reveal secrets — the role simply lacks it")
        else:
            bad("expected a deny for secret.reveal", str(res))
        if offscope is False:
            ok("the same action at an UNRELATED scope is denied — prefix, not global")
        else:
            bad("scope was not enforced", str(res))

    admin.dispose()
    print(f"\n{len(PASSED)} passed, {len(FAILED)} failed")
    return 1 if FAILED else 0


if __name__ == "__main__":
    raise SystemExit(main())
