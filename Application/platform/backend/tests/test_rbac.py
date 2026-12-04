"""Roles and their actions, for both products. The RBAC surface.

    PLATFORM_DATABASE_URL=... PLATFORM_ADMIN_DSN=... PYTHONPATH=platform/backend \
      python platform/backend/tests/test_rbac.py

The point of this API is that ONE catalogue answers for two products, so the
assertions that matter are about the boundary between them. An agentcore action
granted to a helix role inserts perfectly happily if nobody checks, resolves
nowhere, and looks correct on the screen that created it.

IT EDITS A ROLE IT CREATES, NEVER A SEEDED ONE.

The first version of this suite edited helix/reviewer and restored it from
whatever it read at the start. Under a mutation that broke the restore, the
DAMAGED set became the next run's "original" and the product's seeded data was
permanently changed -- helix/reviewer went 5 actions to 1 and stayed there
until it was recovered from SEED_SQL by hand. A suite that can corrupt the data
it asserts on is worse than no suite, so the writes happen on a throwaway role
and the seeded counts are checked at the end.
"""

from __future__ import annotations

import sys
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import _loop_policy  # noqa: F401,E402  -- psycopg + Windows; see the module
import _as_operator  # noqa: E402

PASS = FAIL = 0

# From SEED_SQL in 0001_platform_baseline, PLUS the product-qualified management
# actions added by 0023_helix_actions. Hardcoded on purpose: the point is to
# notice when the database stops matching the seed, which a value read from the
# database at runtime can never do -- so these are derived from the migrations
# and not from a query, or the assertion asserts nothing.
#
# Each number is `0001 baseline + len(ROLE_ACTIONS[role])` from 0023, and the
# two agree exactly:
#
#     consumer         1 +  1 =  2      super_admin      11 + 15 = 26
#     creator          2 + 12 = 14      workspace_admin   6 + 14 = 20
#     reviewer         5 +  6 = 11
#
# WHY THEY MOVED. Helix route guards check the local key (`source.manage`) while
# the shared catalogue stores the product-qualified one (`helix.source.manage`),
# and the qualified halves were missing -- so every real control-plane user was
# denied while the permissive dev map kept working. 0023 supplies them. If these
# five numbers ever drop back toward the first column, that seed was lost and
# Helix management is broken again for everyone who is not on the dev map.
SEEDED = {
    "helix/consumer": 2,
    "helix/creator": 14,
    "helix/reviewer": 11,
    "helix/super_admin": 26,
    "helix/workspace_admin": 20,
}


def ok(m: str) -> None:
    global PASS
    PASS += 1
    print(f"  ok    {m}")


def bad(m: str, d: str = "") -> None:
    global FAIL
    FAIL += 1
    print(f"  FAIL  {m}")
    if d:
        print(f"        {d}")


def main() -> int:
    available, why = _as_operator.available()
    if not available:
        print(f"SKIP: {why}")
        return 0

    from fastapi.testclient import TestClient
    from sqlalchemy import create_engine, text

    from app.main import app

    probes: list[str] = []

    try:
        with TestClient(app, headers=_as_operator.headers()) as c:
            print("\n=== one catalogue, two products ===")
            r = c.get("/platform/v1/rbac/apps")
            apps = r.json() if r.status_code == 200 else []
            if {a["app"] for a in apps} >= {"agentcore", "helix"}:
                for a in apps:
                    # `enforcement_live` USED TO BE PRINTED HERE, alongside the
                    # assertion removed further down. It reported whether a
                    # product really enforced from these tables; both do now,
                    # the field is gone from the API, and reading it raised
                    # KeyError before any of the assertions below could run.
                    print(f"        {a['app']:10} roles={a['roles']:<3} "
                          f"actions={a['actions']:<3}")
                ok("GET /rbac/apps lists both products")
            else:
                bad("GET /rbac/apps", f"{r.status_code} {r.text[:160]}")
                return 1

            for name in ("agentcore", "helix"):
                roles = c.get("/platform/v1/rbac/roles", params={"app": name})
                actions = c.get("/platform/v1/rbac/actions", params={"app": name})
                if (roles.status_code == 200 and actions.status_code == 200
                        and roles.json() and actions.json()
                        and all(a["plane"] == name for a in actions.json())):
                    ok(f"{name}: {len(roles.json())} roles, "
                       f"{len(actions.json())} actions, all in plane")
                else:
                    bad(f"{name} roles/actions",
                        f"{roles.status_code}/{actions.status_code}")

            # `enforcement_live` USED TO BE CHECKED HERE. It reported whether
            # a product actually enforced from these tables, so the console
            # could warn that an edit would save a row and change nothing. Both
            # products enforce from here now, the field was removed, and this
            # assertion would KeyError rather than fail usefully.

            print("\n=== editing, on a role this suite owns ===")
            r = c.post("/platform/v1/rbac/roles",
                       json={"app": "helix", "key": f"probe_{uuid.uuid4().hex[:6]}",
                             "display_name": "Edit probe"})
            if r.status_code != 201 or r.json()["action_count"] != 0:
                bad("could not create the probe role", r.text[:160])
                return 1
            probe = r.json()["id"]
            probes.append(probe)
            ok("a new role is born with ZERO actions")

            keys = [a["key"] for a in
                    c.get("/platform/v1/rbac/actions", params={"app": "helix"}).json()]
            wanted = sorted(keys[:3])
            c.put(f"/platform/v1/rbac/roles/{probe}/actions",
                  json={"action_keys": wanted})
            got = c.get(f"/platform/v1/rbac/roles/{probe}/actions").json()
            if set(got["action_keys"]) == set(wanted):
                ok(f"PUT sets the action set (0 -> {len(wanted)})")
            else:
                bad("PUT actions", str(got)[:150])

            # REPLACE, not merge. If unticking a box did nothing, the screen
            # would look like the save had failed.
            c.put(f"/platform/v1/rbac/roles/{probe}/actions",
                  json={"action_keys": wanted[:1]})
            got = c.get(f"/platform/v1/rbac/roles/{probe}/actions").json()
            if set(got["action_keys"]) == set(wanted[:1]):
                ok("PUT with fewer keys REMOVES the rest (replace, not merge)")
            else:
                bad("PUT merged instead of replacing", str(got["action_keys"])[:120])

            print("\n=== the product boundary ===")
            agentcore_key = c.get("/platform/v1/rbac/actions",
                                  params={"app": "agentcore"}).json()[0]["key"]
            r = c.put(f"/platform/v1/rbac/roles/{probe}/actions",
                      json={"action_keys": [agentcore_key]})
            if r.status_code == 422:
                ok(f"an agentcore action on a helix role -> 422 ({agentcore_key})")
            else:
                bad("CROSS-PRODUCT GRANT ACCEPTED",
                    f"{r.status_code} -- resolves nowhere and looks correct")

            r = c.put(f"/platform/v1/rbac/roles/{probe}/actions",
                      json={"action_keys": ["helix.not_a_real_action"]})
            if r.status_code == 422:
                ok("an action that is not in the catalogue -> 422")
            else:
                bad("invented action accepted", str(r.status_code))

            r = c.put(f"/platform/v1/rbac/roles/{uuid.uuid4()}/actions",
                      json={"action_keys": []})
            if r.status_code == 404:
                ok("a role that does not exist -> 404")
            else:
                bad("unknown role", str(r.status_code))

            print("\n=== creating a role ===")
            key = f"probe_{uuid.uuid4().hex[:6]}"
            r = c.post("/platform/v1/rbac/roles", json={"app": "helix", "key": key})
            if r.status_code == 201:
                probes.append(r.json()["id"])
            if c.post("/platform/v1/rbac/roles",
                      json={"app": "helix", "key": key}).status_code == 409:
                ok("the same key twice -> 409")
            else:
                bad("duplicate key accepted")
            if c.post("/platform/v1/rbac/roles",
                      json={"app": "helix", "key": "Not Valid!"}).status_code == 422:
                ok("a malformed key -> 422")
            else:
                bad("malformed key accepted")

        print("\n=== the operator guard covers rbac too ===")
        with TestClient(app) as anon:
            if anon.get("/platform/v1/rbac/roles").status_code == 401:
                ok("unauthenticated read -> 401")
            else:
                bad("RBAC IS READABLE WITHOUT A CREDENTIAL")
            if anon.put(f"/platform/v1/rbac/roles/{uuid.uuid4()}/actions",
                        json={"action_keys": []}).status_code == 401:
                ok("unauthenticated write -> 401")
            else:
                bad("RBAC IS WRITABLE WITHOUT A CREDENTIAL")

    finally:
        # Whatever happened above -- including an assertion that returned early
        # -- the probes go and the seeded roles are checked.
        engine = create_engine(_as_operator._admin_dsn(), future=True)
        for probe_id in probes:
            with engine.begin() as conn:
                conn.execute(
                    text("DELETE FROM platform_role_actions WHERE role_id = :i"),
                    {"i": probe_id})
                conn.execute(text("DELETE FROM platform_roles WHERE id = :i"),
                             {"i": probe_id})

        with engine.begin() as conn:
            counts = dict(conn.execute(text(
                "SELECT r.app || '/' || r.key, COUNT(ra.action_key) "
                "FROM platform_roles r "
                "LEFT JOIN platform_role_actions ra ON ra.role_id = r.id "
                "GROUP BY 1")).all())
        moved = {k: (v, counts.get(k)) for k, v in SEEDED.items()
                 if counts.get(k) != v}
        if moved:
            bad("SEEDED ROLES CHANGED", f"expected vs found: {moved}")
        else:
            ok("every seeded role is untouched")

    print(f"\n{PASS} passed, {FAIL} failed")
    return 1 if FAIL else 0


if __name__ == "__main__":
    raise SystemExit(main())
