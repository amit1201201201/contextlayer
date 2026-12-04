"""The health endpoints. Part 6's first bring-up row.

    PLATFORM_DATABASE_URL=... PYTHONPATH=platform/backend \
      python platform/backend/tests/test_health.py

NOTHING TESTED THESE. They are what a load balancer and a deploy gate read, so
a wrong answer here does not surface as a failed test -- it surfaces as a pod
that never enters service, or one that enters service too early and serves
against a half-migrated schema.

THE REASON CODE IS THE PRODUCT, not the status. Every failure returns 503;
what an operator acts on is WHY. /readyz reported `database_unreachable` for a
MISSING VERSION TABLE -- a ProgrammingError from a database that answered
perfectly well -- because one `except` covered both. That sends whoever is on
call to the network and the credentials, which are fine, instead of to the
lineage, which is not.

Reproduced by loading the schema from the SQL pack rather than through the
alembic lineage: the tables are all there, alembic_version_platform is not.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import _loop_policy  # noqa: F401,E402  -- psycopg + Windows; see the module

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


def main() -> int:
    if not os.environ.get("PLATFORM_DATABASE_URL"):
        print("SKIP: PLATFORM_DATABASE_URL is not set.")
        return 0

    import importlib

    from fastapi.testclient import TestClient

    import app.main as m

    print("\n=== 1 · liveness answers without touching the database ===")
    with TestClient(m.app) as c:
        r = c.get("/healthz")
        if r.status_code == 200 and r.json().get("status") == "ok":
            ok("/healthz -> 200 ok")
        else:
            bad("/healthz", f"{r.status_code} {r.text[:120]}")

        print("\n=== 2 · readiness reports WHY, not just that it failed ===")
        r = c.get("/readyz")
        body = r.json()
        if r.status_code == 200 and body.get("ready"):
            ok(f"/readyz -> ready at {body.get('revision')}")
        elif body.get("reason") == "version_table_unreadable":
            # This database was loaded from the SQL pack, so the lineage table
            # is absent. The POINT is that it does not claim the database is
            # unreachable -- it names the table.
            ok(f"/readyz -> 503 version_table_unreadable "
               f"(table={body.get('table')}) — connected, lineage missing")
        elif body.get("reason") == "migration_mismatch":
            ok(f"/readyz -> 503 migration_mismatch "
               f"(expected {body.get('expected')}, found {body.get('found')})")
        else:
            bad("/readyz reason", f"{r.status_code} {body}")

        if r.status_code in (200, 503):
            ok(f"/readyz status is {r.status_code} — a load balancer can act on it")
        else:
            bad("/readyz status", str(r.status_code))

        print("\n=== 3 · degraded mode enumerates what actually stops ===")
        r = c.get("/health/degraded")
        fails = r.json().get("fails_when_service_is_down", [])
        if r.status_code == 200 and fails:
            ok(f"/health/degraded -> 200, {len(fails)} capability/ies named")
        else:
            bad("/health/degraded", f"{r.status_code} {r.text[:160]}")
        # 07 §9.1: catalogue READS must NOT be in that list. Under one database
        # they come from the authoritative rows, so claiming they fail would
        # make an operator fail over something that is still working.
        if not any("catalogue_read" in f for f in fails):
            ok("catalogue READS are not listed as failing — 07 §9.1")
        else:
            bad("degraded list", f"catalogue reads claimed to fail: {fails}")

    print("\n=== 4 · an unreachable database is reported AS unreachable ===")
    # The distinction the single `except` used to erase.
    saved = os.environ["PLATFORM_DATABASE_URL"]
    os.environ["PLATFORM_DATABASE_URL"] = \
        "postgresql+psycopg://nobody:wrong@127.0.0.1:59999/nope"
    try:
        importlib.reload(m)
        with TestClient(m.app) as c:
            body = c.get("/readyz").json()
        if body.get("reason") == "database_unreachable":
            ok(f"/readyz -> database_unreachable ({body.get('detail')})")
        else:
            bad("unreachable case", str(body))
    finally:
        os.environ["PLATFORM_DATABASE_URL"] = saved
        importlib.reload(m)

    print(f"\n{PASS} passed, {FAIL} failed")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
