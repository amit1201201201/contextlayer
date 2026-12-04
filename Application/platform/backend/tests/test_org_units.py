"""One scope tree, and both products in it.

    PLATFORM_DATABASE_URL=... PYTHONPATH=platform/backend \
      python platform/backend/tests/test_org_units.py

WHAT THIS GUARDS. `platform_role_bindings.scope_path` is the enforcement key,
so the control plane can only grant below org level if the nodes those paths
name actually exist. They did not: `platform_org_units` held zero rows while
AgentCore held real departments and Helix invented workspace ids nothing had
ever recorded. The console's Departments tab was empty, the Dashboard counted
zero, and exactly one role binding existed in the whole system because there
was nowhere else to point one.

THE ASSERTIONS THAT MATTER ARE THE STRUCTURAL ONES. That a row exists is easy
to satisfy and easy to satisfy wrongly. What is pinned here is that the org
unit and the product's own record share an ID -- ten AgentCore tables carry a
`dept_id` foreign key, and the whole migration path depends on never moving it
-- and that the projection is not best-effort, because a projection with two
writers and no transaction is how the split-truth comes back.
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import _loop_policy  # noqa: F401,E402  -- psycopg + Windows; see the module
import _as_operator  # noqa: E402

PASS = FAIL = 0

#: agentcore/api/users.py, the one place a department is created.
AC_USERS = (Path(__file__).resolve().parents[3]
            / "agentfabric" / "backend" / "base" / "agentcore"
            / "api" / "users.py")


def chk(cond: bool, m: str, d: str = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  ok    {m}")
    else:
        FAIL += 1
        print(f"  FAIL  {m}")
        if d:
            print(f"        {d}")


def main() -> int:
    available, why = _as_operator.available()
    if not available:
        print(f"SKIP: {why}")
        return 0

    from sqlalchemy import create_engine, text

    eng = create_engine(_as_operator._admin_dsn(), future=True)

    with eng.begin() as c:
        has_dept = c.execute(text(
            "SELECT to_regclass('public.agentcore_department')")).scalar()

        print("\n=== every department is a node in the tree ===")
        if has_dept is None:
            print("  SKIP  agentcore_department is not on this database")
        else:
            missing = c.execute(text("""
                SELECT d.id, d.name FROM agentcore_department d
                 WHERE d.platform_scope_id IS NULL
            """)).mappings().all()
            chk(not missing, "no department is left unprojected",
                f"{[dict(m) for m in missing]}")

            # THE ID IS SHARED, and this is the assertion the migration path
            # rests on. Ten tables reference agentcore_department.id; if the
            # org unit were given a fresh id, every one of them would have to
            # move before the department table could ever be dropped.
            mismatched = c.execute(text("""
                SELECT d.id, d.platform_scope_id
                  FROM agentcore_department d
                 WHERE d.platform_scope_id IS DISTINCT FROM d.id
            """)).mappings().all()
            chk(not mismatched,
                "the org unit reuses the department's own id",
                f"{[dict(m) for m in mismatched]}")

            orphaned = c.execute(text("""
                SELECT d.id FROM agentcore_department d
                 WHERE NOT EXISTS (SELECT 1 FROM platform_org_units u
                                    WHERE u.id = d.platform_scope_id)
            """)).mappings().all()
            chk(not orphaned, "every projection points at a row that exists",
                f"{[dict(m) for m in orphaned]}")

        print("=== every Helix workspace reference resolves ===")
        tables = [r[0] for r in c.execute(text("""
            SELECT table_name FROM information_schema.columns
             WHERE table_name LIKE 'helix\\_%' AND column_name = 'workspace_id'
        """))]
        unresolved: list[str] = []
        for t in tables:
            rows = c.execute(text(
                f"SELECT DISTINCT workspace_id FROM {t} "  # noqa: S608
                f" WHERE workspace_id IS NOT NULL")).all()
            for (w,) in rows:
                hit = c.execute(text(
                    "SELECT 1 FROM platform_org_units WHERE id = :w"),
                    {"w": w}).first()
                if hit is None:
                    unresolved.append(f"{t}:{w}")
        chk(not unresolved,
            f"all workspace_id values across {len(tables)} helix tables resolve",
            "; ".join(unresolved))

        print("=== the tree is well formed ===")
        bad_kind = c.execute(text(
            "SELECT count(*) FROM platform_org_units "
            " WHERE kind NOT IN ('domain','workspace')")).scalar()
        chk(bad_kind == 0, "every unit is a domain or a workspace")

        # A workspace sharing the ORGANISATION's own path would make an
        # org-scoped grant and a workspace-scoped grant the same ltree node.
        collided = c.execute(text("""
            SELECT u.scope_path::text
              FROM platform_org_units u
              JOIN platform_role_bindings b
                ON b.scope_type = 'org' AND b.scope_path = u.scope_path
        """)).all()
        chk(not collided, "no unit sits on an org's own scope path",
            str(collided))

    print("=== the department row IS the scope row ===")
    if not AC_USERS.exists():
        print("  SKIP  agentcore/api/users.py is not on this checkout")
    else:
        src = AC_USERS.read_text(encoding="utf-8")

        # THERE IS NO PROJECTION STEP ANY MORE, and this assertion used to
        # demand one. `agentcore_department` was dropped and the `Department`
        # model repointed at `platform_org_units` -- the same move
        # `agentcore_organization` got -- so creating a department creates the
        # scope in one write. A separate `_ensure_platform_org_unit` call would
        # now mean a SECOND row for one department.
        assert "_ensure_platform_org_unit" not in src, (
            "the projection helper is back. The department row is the org unit "
            "row now; projecting it would create a duplicate scope.")

        # What replaces it: the constructor must supply what the control plane's
        # table requires. `kind` and `key` are NOT NULL there, and a department
        # that is not a workspace would be a domain -- a root, which a
        # department is not.
        assert 'kind="workspace"' in src, (
            "the department create path does not set kind. platform_org_units "
            "requires it, and a department is always a workspace.")
        assert "key=_ltree_label(" in src, (
            "the department create path does not derive a key. It is NOT NULL "
            "and citext-unique per (org, kind).")
        assert "scope_path=" in src, (
            "the department create path does not set a scope path, so nothing "
            "could bind to the department it creates.")


    print("=== PHASE 2: a binding can name a node below the organisation ===")
    from fastapi.testclient import TestClient

    from app.main import app

    made = []
    try:
        with TestClient(app, headers=_as_operator.headers()) as c:
            with eng.begin() as conn:
                unit = conn.execute(text(
                    "SELECT id, org_id, scope_path::text AS scope_path "
                    "  FROM platform_org_units WHERE kind = 'workspace' "
                    " ORDER BY created_at LIMIT 1")).mappings().first()
                # THE PRINCIPAL MUST BE IN THE UNIT'S OWN ORGANISATION.
                #
                # This was an unfiltered `LIMIT 1`, and it passed only while
                # the estate happened to hold one organisation's principals
                # first. As soon as another organisation had one created
                # earlier, the probe bound a principal from org A into org B's
                # workspace and the API correctly refused with 422
                # `unknown_subject` -- a real answer, read as a failure.
                #
                # A test that depends on insertion order across organisations
                # is a test that fails for the wrong reason later.
                subject = conn.execute(text(
                    "SELECT id FROM platform_principals"
                    " WHERE org_id = :o ORDER BY created_at LIMIT 1"),
                    {"o": unit["org_id"]}).scalar()

            if unit is None or subject is None:
                print("  SKIP  no workspace or no principal to bind")
            else:
                org = str(unit["org_id"])
                r = c.post("/platform/v1/orgs/" + org + "/bindings", json={
                    "subject_id": str(subject), "app": "helix",
                    "role": "creator", "scope_path": unit["scope_path"],
                    "grant_reason": "test_org_units phase 2 probe"})
                chk(r.status_code == 201,
                    "a binding is granted AT " + unit["scope_path"],
                    str(r.status_code) + " " + r.text[:200])

                if r.status_code == 201:
                    made.append((org, r.json()["id"]))
                    with eng.begin() as conn:
                        conn.execute(text(
                            "SELECT set_config('app.org_id', :o, true)"),
                            {"o": org})
                        row = conn.execute(text(
                            "SELECT scope_type, scope_path::text AS p "
                            "  FROM platform_role_bindings WHERE id = :i"),
                            {"i": made[-1][1]}).mappings().first()

                    # THE ASSERTION THAT MATTERS. Before the tree existed every
                    # binding sat at org level because there was no other node
                    # to point at. This is the first grant that could not have
                    # been made at all.
                    chk(row is not None and row["scope_type"] == "workspace",
                        "it is stored as a workspace-scoped binding",
                        str(dict(row) if row else None))

                    with eng.begin() as conn:
                        conn.execute(text(
                            "SELECT set_config('app.org_id', :o, true)"),
                            {"o": org})
                        covered = conn.execute(text(
                            "SELECT count(*) FROM platform_org_units "
                            " WHERE scope_path <@ CAST(:p AS ltree)"),
                            {"p": row["p"]}).scalar()
                    chk(covered >= 1,
                        "the path names a real node (" + str(covered) +
                        " unit(s) at or below it)")
    finally:
        # A probe binding left behind is a live grant.
        with eng.begin() as conn:
            for org, bid in made:
                conn.execute(text("SELECT set_config('app.org_id', :o, true)"),
                             {"o": org})
                conn.execute(text(
                    "DELETE FROM platform_role_bindings WHERE id = :i"),
                    {"i": bid})
        if made:
            print("  (probe binding removed)")

    print(f"\n{PASS} passed, {FAIL} failed")
    return 1 if FAIL else 0


if __name__ == "__main__":
    raise SystemExit(main())
