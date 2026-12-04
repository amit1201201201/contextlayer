"""Each calling service has its own control-plane key, held to the routes it calls (G6).

    python run_cp_test.py tests/test_service_keys_are_scoped.py

Before this, one shared PLATFORM_SERVICE_KEY let any holder call every service route -- create role bindings and
principals for either product, acting for anyone. The shared key still works (kept as the fallback); the scoped keys
are what the services use.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import _loop_policy  # noqa: F401,E402  -- psycopg + Windows; see the module

from fastapi import HTTPException  # noqa: E402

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


def _req(method: str, path: str):
    return SimpleNamespace(method=method, scope={"route": SimpleNamespace(path=path)})


def _status(fn) -> int | str:
    try:
        return fn()
    except HTTPException as exc:
        return exc.status_code


def main() -> int:
    from app.api.tenancy import _own_app_only
    from app.deps.auth import CALLER_ROUTES, check_service_key

    os.environ.update(PLATFORM_SERVICE_KEY="k-shared", PLATFORM_SERVICE_KEY_AGENTCORE="k-agentcore",
                      PLATFORM_SERVICE_KEY_HELIX="k-helix", PLATFORM_SERVICE_KEY_REPORTER="k-reporter")
    bindings = _req("POST", "/platform/v1/orgs/{org_id}/bindings")
    actions = _req("GET", "/platform/v1/roles/{app}/{key}/actions")
    report = _req("POST", "/platform/v1/packages/report")

    print("=== 1 · each key names its caller, on a route that caller uses ===")
    for key, caller, request in (("k-agentcore", "agentcore", actions), ("k-helix", "helix", bindings),
                                 ("k-reporter", "reporter", report), ("k-shared", "shared", actions)):
        got = _status(lambda: check_service_key(key, request))
        ok(f"{caller} key -> {got}") if got == caller else bad(f"{caller} key", f"got {got}")

    print("=== 2 · a scoped key is refused outside its routes ===")
    for key, request, what in (("k-helix", actions, "helix key on role actions"),
                               ("k-reporter", bindings, "reporter key on bindings"),
                               ("k-agentcore", _req("GET", "/platform/v1/orgs/{org_id}/bindings/all"),
                                "agentcore key on the whole access matrix")):
        got = _status(lambda: check_service_key(key, request))
        ok(f"{what} -> 403") if got == 403 else bad(what, f"got {got}")

    print("=== 3 · the shared key is the fallback: everywhere, as before ===")
    got = _status(lambda: check_service_key("k-shared", _req("GET", "/platform/v1/orgs/{org_id}/bindings/all")))
    ok("shared key on the access matrix -> allowed") if got == "shared" else bad("shared key", f"got {got}")

    print("=== 4 · wrong or missing keys ===")
    for key in ("nope", None, ""):
        got = _status(lambda: check_service_key(key, bindings))
        ok(f"{key!r} -> 401") if got == 401 else bad(f"{key!r}", f"got {got}")
    saved = {k: os.environ.pop(k) for k in list(os.environ) if k.startswith("PLATFORM_SERVICE_KEY")}
    got = _status(lambda: check_service_key("k-shared", bindings))
    ok("no key configured at all -> 503") if got == 503 else bad("unconfigured", f"got {got}")
    os.environ.update(saved)

    print("=== 5 · a product's key writes only its own product's roles ===")
    for caller, apps, allowed in (({"kind": "service", "caller": "helix"}, ["helix"], True),
                                  ({"kind": "service", "caller": "helix"}, ["agentcore"], False),
                                  ({"kind": "service", "caller": "agentcore"}, ["agentcore", "helix"], False),
                                  ({"kind": "service", "caller": "shared"}, ["agentcore"], True),
                                  ({"kind": "operator", "person_id": "p"}, ["helix"], True)):
        got = _status(lambda: _own_app_only(caller, apps))
        if (got is None) == allowed:
            ok(f"{caller.get('caller', 'operator')} writing {apps} -> {'allowed' if allowed else '403'}")
        else:
            bad(f"{caller} writing {apps}", f"got {got}")

    print("=== 6 · the person a service acts for must administer the scope ===")
    import asyncio

    from app.api import tenancy

    class _Conn:   # answers: the actor's email, then one EXISTS per scope
        def __init__(self, email, admin_of):
            self.email, self.admin_of = email, admin_of

        async def execute(self, statement, params):
            value = self.email if "coalesce" in str(statement) else params["scope"] in self.admin_of
            return SimpleNamespace(scalar=lambda: value)

    check = lambda conn, scopes: asyncio.run(tenancy._acting_administers(conn, "org", "actor", "agentcore", scopes))  # noqa: E731
    for conn, scopes, expect, what in (
            (_Conn("dev@x.com", {"org.acme.hr"}), ["org.acme.hr"], True, "an admin of the scope"),
            (_Conn("dev@x.com", set()), ["org.acme.hr"], False, "someone who administers nothing there"),
            (_Conn("dev@x.com", {"org.acme.hr"}), ["org.acme.hr", "org.acme.finance"], False,
             "an admin of one of two scopes"),
            (_Conn(os.environ.get("PLATFORM_ROOT_EMAIL", "") or "nobody@x", set()), ["org.acme.hr"],
             bool(os.environ.get("PLATFORM_ROOT_EMAIL")), "root")):
        got = check(conn, scopes)
        ok(f"{what} -> {got}") if got is expect else bad(what, f"got {got}")

    print("=== 7 · every allowlisted route is a real route ===")
    from app.main import app

    def flat(routes):  # this FastAPI keeps an included router as one entry
        for r in routes:
            yield from flat(r.original_router.routes) if hasattr(r, "original_router") else (r,)

    real = {(m, r.path) for r in flat(app.routes) for m in (getattr(r, "methods", None) or ())}
    for caller, routes in CALLER_ROUTES.items():
        missing = sorted(routes - real)
        ok(f"{caller}: all {len(routes)} routes exist") if not missing else bad(f"{caller} lists unknown routes", str(missing))

    print(f"\n{PASS} passed, {FAIL} failed")
    return 1 if FAIL else 0


if __name__ == "__main__":
    raise SystemExit(main())
