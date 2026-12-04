"""The dependency inventory, reported rather than written directly.

    PLATFORM_DATABASE_URL=... PLATFORM_ADMIN_DSN=... PYTHONPATH=platform/backend \
      python platform/backend/tests/test_packages.py

Before this endpoint existed, every service INSERTED STRAIGHT INTO a shared
table -- `sync_packages_to_db()` in AgentCore's boot, writing rows with
`service_name='backend'`, with no contract and no way for a second product to
participate. The assertions that matter here are therefore about the contract:

  * a reporter cannot write without the key, and an UNSET key does not mean
    everyone may write;
  * reporting twice does not double the counts, because a boot loop would
    otherwise turn "222 managed" into 444 with no error anywhere;
  * one service's report cannot disturb another's rows.

It reports as a made-up service so the 393 real AgentCore rows are never
touched, and checks at the end that they are still there.
"""

from __future__ import annotations

import os
import sys
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import _loop_policy  # noqa: F401,E402  -- psycopg + Windows; see the module
import _as_operator  # noqa: E402

PASS = FAIL = 0
KEY = "test-service-key"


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


def _payload(service: str, n: int, snapshot: str) -> dict:
    return {
        "app": "helix", "service_name": service, "snapshot_id": snapshot,
        "build_id": "b1", "commit_sha": "deadbeef",
        "packages": [
            {"name": f"probe-pkg-{i}", "version": f"1.{i}.0",
             "version_spec": ">=1.0,<2.0",
             "package_type": "managed" if i % 2 == 0 else "transitive",
             "source": {"registry": "pypi"},
             "required_by": ["probe-root"] if i % 2 else None}
            for i in range(n)
        ],
    }


def main() -> int:
    available, why = _as_operator.available()
    if not available:
        print(f"SKIP: {why}")
        return 0

    from fastapi.testclient import TestClient
    from sqlalchemy import create_engine, text

    from app.main import app

    engine = create_engine(_as_operator._admin_dsn(), future=True)
    service = f"probe-svc-{uuid.uuid4().hex[:6]}"
    snapshot = f"snap-{uuid.uuid4().hex[:8]}"
    saved_key = os.environ.get("PLATFORM_SERVICE_KEY")

    with engine.begin() as conn:
        before_agentcore = conn.execute(text(
            "SELECT COUNT(*) FROM platform_packages WHERE app = 'agentcore'"
        )).scalar()

    try:
        # --- the key is required, and unset must not mean "anyone" ----------
        for k in [k for k in os.environ if k.startswith("PLATFORM_SERVICE_KEY")]:  # the per-caller keys too (G6)
            os.environ.pop(k)
        with TestClient(app) as c:
            r = c.post("/platform/v1/packages/report",
                       json=_payload(service, 2, snapshot),
                       headers={"X-Service-Key": "anything"})
            if r.status_code == 503:
                ok("no key configured -> 503, NOT an open endpoint")
            else:
                bad("UNCONFIGURED KEY LET A REPORT THROUGH", str(r.status_code))

        os.environ["PLATFORM_SERVICE_KEY"] = KEY
        with TestClient(app) as c:
            r = c.post("/platform/v1/packages/report",
                       json=_payload(service, 2, snapshot))
            if r.status_code == 401:
                ok("no X-Service-Key header -> 401")
            else:
                bad("report accepted without a key", str(r.status_code))

            r = c.post("/platform/v1/packages/report",
                       json=_payload(service, 2, snapshot),
                       headers={"X-Service-Key": "wrong"})
            if r.status_code == 401:
                ok("the wrong key -> 401")
            else:
                bad("wrong key accepted", str(r.status_code))

            # --- reporting ---------------------------------------------------
            print("\n=== reporting ===")
            hdr = {"X-Service-Key": KEY}
            r = c.post("/platform/v1/packages/report",
                       json=_payload(service, 6, snapshot), headers=hdr)
            if r.status_code == 202 and r.json()["accepted"] == 6:
                ok("a service reports 6 packages -> 202")
            else:
                bad("report", f"{r.status_code} {r.text[:160]}")

            rows = c.get("/platform/v1/packages",
                         params={"app": "helix", "service": service},
                         headers=_as_operator.headers()).json()
            if len(rows) == 6:
                ok("all 6 are readable through GET /packages")
            else:
                bad("read back", f"{len(rows)} rows")

            # THE BOOT-LOOP CASE. Same snapshot twice must not double anything.
            c.post("/platform/v1/packages/report",
                   json=_payload(service, 6, snapshot), headers=hdr)
            rows = c.get("/platform/v1/packages",
                         params={"app": "helix", "service": service},
                         headers=_as_operator.headers()).json()
            if len(rows) == 6:
                ok("reporting the SAME snapshot twice still yields 6, not 12")
            else:
                bad("DOUBLE-COUNTED ON RE-REPORT", f"{len(rows)} rows")

            # A shorter report replaces, so a removed dependency disappears.
            c.post("/platform/v1/packages/report",
                   json=_payload(service, 3, snapshot), headers=hdr)
            rows = c.get("/platform/v1/packages",
                         params={"app": "helix", "service": service},
                         headers=_as_operator.headers()).json()
            if len(rows) == 3:
                ok("a shorter report REPLACES (a removed package disappears)")
            else:
                bad("stale rows survived a shorter report", f"{len(rows)} rows")

            # --- the summary the page's tabs read ---------------------------
            s = c.get("/platform/v1/packages/summary",
                      headers=_as_operator.headers()).json()
            mine = [x for x in s["services"] if x["service_name"] == service]
            if mine and mine[0]["managed"] + mine[0]["transitive"] == 3:
                ok(f"summary counts this service correctly "
                   f"(managed={mine[0]['managed']}, transitive={mine[0]['transitive']})")
            else:
                bad("summary", str(s["services"])[:160])

            agentcore_row = [x for x in s["services"] if x["app"] == "agentcore"]
            if agentcore_row and sum(
                    x["managed"] + x["transitive"] for x in agentcore_row) == before_agentcore:
                ok(f"AgentCore's {before_agentcore} carried-over rows are intact "
                   f"and counted separately")
            else:
                bad("agentcore rows changed", str(agentcore_row)[:160])

            print("\n=== every service reports, not only the AgentCore backend ===")
            # The lifespan above ran store_own_packages(), which reads this service's pyproject.toml and uv.lock.
            own = [x for x in s["services"]
                   if x["app"] == "platform" and x["service_name"] == "control-plane"]
            if own and own[0]["managed"] > 0:
                ok(f"the control plane recorded its own packages at boot "
                   f"(managed={own[0]['managed']}, transitive={own[0]['transitive']})")
            else:
                bad("THE CONTROL PLANE DID NOT RECORD ITS OWN PACKAGES", str(own))

            # The frontend reports as "platform" from the pipeline. 0004's CHECK had been stored under a doubled name,
            # so the first 0042 added a second CHECK beside it and this report still answered 500.
            r = c.post("/platform/v1/packages/report",
                       json=_payload(service, 2, snapshot) | {"app": "platform"}, headers=hdr)
            if r.status_code == 202:
                ok("a 'platform' service can report (the control plane, the frontend)")
            else:
                bad("A 'platform' REPORT WAS REFUSED", f"{r.status_code} {r.text[:160]}")

            print("\n=== the read side is operator-only ===")
            # The SAME client with no Authorization header, not a second
            # TestClient. Each `with TestClient(app)` runs the app's lifespan,
            # and a NESTED one disposes the engine on its way out while the
            # outer block is still using it -- the outer teardown then dies
            # with `'NoneType' object has no attribute 'dispose'`, after every
            # assertion has already passed. Sequential clients are fine;
            # nested ones are not.
            if c.get("/platform/v1/packages").status_code == 401:
                ok("unauthenticated GET /packages -> 401")
            else:
                bad("INVENTORY READABLE WITHOUT A CREDENTIAL")
    finally:
        with engine.begin() as conn:
            conn.execute(text("DELETE FROM platform_packages WHERE service_name = :s"),
                         {"s": service})
            after = conn.execute(text(
                "SELECT COUNT(*) FROM platform_packages WHERE app = 'agentcore'"
            )).scalar()
        if saved_key is None:
            os.environ.pop("PLATFORM_SERVICE_KEY", None)
        else:
            os.environ["PLATFORM_SERVICE_KEY"] = saved_key
        if after == before_agentcore:
            ok(f"AgentCore's inventory untouched ({after} rows)")
        else:
            bad("AGENTCORE ROWS CHANGED", f"{before_agentcore} -> {after}")

    print(f"\n{PASS} passed, {FAIL} failed")
    return 1 if FAIL else 0


if __name__ == "__main__":
    raise SystemExit(main())
