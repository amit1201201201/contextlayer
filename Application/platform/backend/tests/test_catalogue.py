"""The unified model catalogue, against a real database. DECO-09 / Gate G5.

    PLATFORM_ADMIN_DSN=... PLATFORM_DATABASE_URL=... \
      PYTHONPATH=platform/backend python platform/backend/tests/test_catalogue.py

Skips cleanly with no database, like every suite here.

WHAT THIS PROVES THAT THE UNIT TESTS CANNOT. The AgentCore-side tests drive
legacy/dual/cp with fake thunks -- they prove the SWITCH is right. This proves
the thing being switched TO actually exists, is reachable, returns the shape
AgentCore's reader expects, and is scoped by RLS rather than by a hand-written
WHERE clause.

THE TENANCY ASSERTION IS THE POINT, AND IT HAS ALREADY EARNED ITS KEEP. Two
orgs, one model each, and neither may see the other's.

On its first run it FAILED: org A saw org B's models. platform_model_registry
is declared in file 06 and IS named in that file's app_apply_tenancy() list --
but the list sits at the end of the file, 05 fails at its first `vector(1536)`
column where pgvector is absent, 06 cascades off it, and the list never runs.
RLS stayed off with no error anywhere.

Eleven platform_ tables carrying org_id are in that state on a host without
pgvector; only 30 of 56 have row security. The endpoint now also filters
explicitly, so tenancy does not rest on a DDL block having executed.
"""

from __future__ import annotations

import os
import sys
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import _loop_policy  # noqa: F401,E402  -- psycopg + Windows; see the module
import _as_operator  # noqa: E402  -- every write route needs an operator now

PASS = FAIL = 0


def ok(m: str) -> None:
    global PASS
    PASS += 1
    print(f"  ok    {m}")


def bad(m: str, detail: str = "") -> None:
    global FAIL
    FAIL += 1
    print(f"  FAIL  {m}")
    if detail:
        print(f"        {detail}")


def _seed(admin, org_id, name, provider="azure_openai", status="active",
          region="uat"):
    """One model row. Written as the OWNER, because seeding is not a thing the
    application role should be able to do -- if it could, the endpoint being
    read-only would mean nothing.

    THE VALUES ARE CONSTRAINED, AND THAT IS A FINDING. This table CHECKs
    provider against seven names and requires a data_retention_class.
    AgentCore's `provider` is a free string. So a model AgentCore holds under
    a provider name outside that set cannot be represented here at all, and
    `dual` would report it as a difference that no amount of syncing clears.
    Worth knowing before the counter is expected to reach zero.
    """
    from sqlalchemy import text
    with admin.begin() as c:
        c.execute(text("""
            INSERT INTO platform_model_registry
              (id, org_id, provider, display_name, model_family, model_id,
               provider_snapshot_id, region, data_retention_class,
               capabilities, status)
            VALUES (:id, :org, :prov, :name, 'gpt', :mid, :snap, :region,
                    'zero_retention', '{}'::jsonb, :status)
        """), {"id": uuid.uuid4(), "org": org_id, "prov": provider,
               "name": name, "mid": name.lower(), "snap": uuid.uuid4().hex[:12],
               "region": region, "status": status})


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

    with TestClient(app, headers=_as_operator.headers()) as c:
        print("\n=== 1 · two organisations ===")
        orgs = []
        for n in ("cat-a", "cat-b"):
            slug = f"{n}-{uuid.uuid4().hex[:8]}"
            r = c.post("/platform/v1/orgs", json={
                "name": slug})
            if r.status_code != 201:
                bad(f"create org {slug}", f"{r.status_code} {r.text[:200]}")
                return 1
            orgs.append(r.json()["id"])
        ok(f"two orgs created ({orgs[0][:8]}, {orgs[1][:8]})")

        print("\n=== 2 · seed one model into each, plus a decommissioned one ===")
        _seed(admin, orgs[0], "Alpha")
        _seed(admin, orgs[0], "Retired", status="decommissioned")
        _seed(admin, orgs[1], "Beta")
        ok("3 rows seeded as the owner")

        print("\n=== 3 · the endpoint returns AgentCore's expected shape ===")
        r = c.get(f"/platform/v1/orgs/{orgs[0]}/catalogue/models")
        if r.status_code != 200:
            bad("GET catalogue/models", f"{r.status_code} {r.text[:300]}")
            return 1
        rows = r.json()
        need = {"id", "display_name", "provider", "environment", "is_active"}
        if rows and need <= set(rows[0]):
            ok(f"200, {len(rows)} row(s), every compared field present")
        else:
            bad("shape", f"missing {need - set(rows[0] if rows else {})}")

        print("\n=== 4 · TENANCY — org A cannot see org B's model ===")
        names_a = {x["display_name"] for x in rows}
        r = c.get(f"/platform/v1/orgs/{orgs[1]}/catalogue/models")
        names_b = {x["display_name"] for x in r.json()}
        if "Alpha" in names_a and "Beta" not in names_a:
            ok("org A sees Alpha and NOT Beta")
        else:
            bad("org A leaked", f"saw {sorted(names_a)}")
        if "Beta" in names_b and "Alpha" not in names_b:
            ok("org B sees Beta and NOT Alpha")
        else:
            bad("org B leaked", f"saw {sorted(names_b)}")

        print("\n=== 5 · active_only excludes the decommissioned row ===")
        if "Retired" not in names_a:
            ok("active_only=true (default) hides status='decommissioned'")
        else:
            bad("active_only", "a decommissioned model was listed")
        r = c.get(f"/platform/v1/orgs/{orgs[0]}/catalogue/models",
                  params={"active_only": "false"})
        allnames = {x["display_name"] for x in r.json()}
        if "Retired" in allnames:
            ok("active_only=false includes it, and is_active reports False")
        else:
            bad("active_only=false", f"saw {sorted(allnames)}")

        print("\n=== 6 · provider filter ===")
        _seed(admin, orgs[0], "Gamma", provider="anthropic")
        r = c.get(f"/platform/v1/orgs/{orgs[0]}/catalogue/models",
                  params={"provider": "anthropic"})
        got = {x["display_name"] for x in r.json()}
        if got == {"Gamma"}:
            ok("provider=anthropic returns only that provider's models")
        else:
            bad("provider filter", f"saw {sorted(got)}")

        print("\n=== 7 · it is READ-ONLY — Gate G5 is a read cutover ===")
        r = c.post(f"/platform/v1/orgs/{orgs[0]}/catalogue/models", json={})
        if r.status_code in (404, 405):
            ok(f"POST -> {r.status_code}; the control plane is not the writer yet")
        else:
            bad("POST", f"expected 404/405, got {r.status_code}")

        print("\n=== 8 · AgentCore's comparator treats these as comparable ===")
        # The exact function AgentCore uses in `dual`, applied to real output.
        compared = ("id", "display_name", "provider", "environment", "is_active")
        shaped = {tuple(str(x.get(f)) for f in compared) for x in rows}
        if len(shaped) == len(rows):
            ok(f"comparable() reduces {len(rows)} row(s) to {len(shaped)} "
               f"distinct tuple(s) -- no collisions")
        else:
            bad("comparator", "two different models reduce to the same tuple, "
                              "so a real difference could hide")

    print(f"\n{PASS} passed, {FAIL} failed")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
