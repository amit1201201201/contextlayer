"""No route answers an anonymous caller unless it is meant to.

    PYTHONPATH=platform/backend python platform/backend/tests/test_no_open_routes.py

WHY THIS IS A WALK AND NOT A LIST. On 2026-08-12 eleven routes answered with no
token and no cookie -- the org list, the identity list, the workspace tree, the
whole binding matrix, /me, introspect, access:check and sessions:revoke, which
returned {"revoked": true} and logged out a real user. The pattern was exact:
every WRITE carried require_operator and every READ carried nothing.

Listing those eleven would prove they are fixed and nothing else. The next
route added without a guard would be just as open and just as unnoticed, which
is how the first eleven got there. So this walks every route FastAPI has
registered and asserts each one either reaches a known guard through its
dependency tree, or is named in PUBLIC below with a reason.

Adding a route therefore forces a decision: give it a guard, or write down why
it is public. Neither can be skipped by accident.

The walk is STATIC -- it reads the dependency tree rather than sending
requests -- because a request proves less than it appears to. FastAPI validates
query and body parameters before it runs dependencies, so a route missing a
required parameter answers 422 whether it is guarded or not, and a suite that
accepted 422 as "protected" would pass against a completely open API. The
live-request section at the end is a spot check on top, not the mechanism.
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import _loop_policy  # noqa: F401,E402  -- psycopg + Windows; see the module

PASS = FAIL = 0

# Reaching any of these means the route asks the caller to prove something.
GUARDS = {
    "require_operator",            # a human platform operator
    "require_service_or_operator",  # a calling service, or that operator
    "require_service",             # a calling service
    "require_reporter",            # the package reporter, same key
    "current_principal",           # any signed-in user
}

# Public on purpose. The reason is the point -- an entry with a bad reason is
# an argument someone can have, an undocumented open route is not.
PUBLIC = {
    ("GET", "/healthz"): "liveness must answer without touching the database",
    ("GET", "/readyz"): "a load balancer probe has no credential",
    ("GET", "/health/degraded"): "states what is impaired; names no tenant data",
    ("GET", "/platform/v1/.well-known/jwks.json"):
        "public keys, by definition -- this is how anything verifies our tokens",
    ("POST", "/platform/v1/auth/signup"): "creating the first account",
    ("POST", "/platform/v1/auth/login"): "obtaining a credential",
    ("POST", "/platform/v1/auth/refresh"): "the refresh token IS the credential",
    ("POST", "/platform/v1/auth/logout"): "clearing a cookie must never 401",
    ("POST", "/platform/v1/auth/sso/azure"):
        "exchanges an Azure assertion for a session -- the assertion is the credential",
    ("POST", "/platform/v1/auth/password/reset-request"):
        "requesting a reset cannot require being signed in",
    ("POST", "/platform/v1/auth/password/reset"):
        "the emailed token IS the credential",
    ("POST", "/platform/v1/auth/password/validate-token"):
        "checks that emailed token before showing a form; same credential",
    ("GET", "/platform/v1/oidc/authorize"):
        "starts the OIDC redirect, before any session exists",
    ("GET", "/platform/v1/oidc/callback"):
        "the identity provider calls this, not a signed-in user",
    ("GET", "/openapi.json"): "schema",
    ("GET", "/docs"): "schema",
    ("GET", "/docs/oauth2-redirect"): "schema",
    ("GET", "/redoc"): "schema",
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


def guard_names(dependant, seen: set[int] | None = None) -> set[str]:
    """Every callable this route reaches, however deeply nested.

    Recursive because guards compose: a route depends on require_operator,
    which itself depends on current_principal. Checking only the top level
    would miss a guard applied one layer down, and checking only the leaf would
    miss one applied at the top.
    """
    seen = seen if seen is not None else set()
    if id(dependant) in seen:
        return set()
    seen.add(id(dependant))
    names = set()
    for sub in dependant.dependencies:
        if sub.call is not None:
            names.add(getattr(sub.call, "__name__", ""))
        names |= guard_names(sub, seen)
    return names


def flatten(routes) -> list:
    """Every leaf route, through however many router layers.

    `app.include_router` does not flatten in this FastAPI version -- it leaves
    a `_IncludedRouter` in app.routes, and the real routes hang off its
    `original_router`, NOT off a `.routes` attribute (it has none). Iterating
    app.routes directly saw 17 entries, ten of them routers with no path at
    all: the walk would have reported the whole API as unguarded while
    inspecting not one real route.

    Falls back to `.routes` for a plain APIRouter so this keeps working if a
    future FastAPI goes back to flattening.
    """
    out = []
    for route in routes:
        children = (getattr(getattr(route, "original_router", None), "routes", None)
                    or getattr(route, "routes", None))
        if children:
            out.extend(flatten(children))
        else:
            out.append(route)
    return out


def main() -> int:
    from fastapi.routing import APIRoute

    from app.main import app

    print("=== every registered route reaches a guard, or is declared public ===")
    open_routes: list[tuple[str, str]] = []
    checked = 0
    all_routes = flatten(app.routes)

    for route in all_routes:
        methods = getattr(route, "methods", None) or {"GET"}
        path = getattr(route, "path", "")
        for method in sorted(methods):
            if method in {"HEAD", "OPTIONS"}:
                continue
            checked += 1
            if (method, path) in PUBLIC:
                continue
            if not isinstance(route, APIRoute):
                # Mounts and static files carry no dependency tree. None are
                # registered today; if one appears, it is reported rather than
                # quietly assumed safe.
                open_routes.append((method, path))
                continue
            if not (guard_names(route.dependant) & GUARDS):
                open_routes.append((method, path))

    if open_routes:
        bad(f"{len(open_routes)} of {checked} route(s) have NO guard and are "
            f"not declared public")
        for method, path in open_routes:
            print(f"          {method:<6} {path}")
        print("        Give it a guard, or add it to PUBLIC with a reason.")
    else:
        ok(f"all {checked} routes are guarded or declared public "
           f"({len(PUBLIC)} public)")

    # A stale PUBLIC entry is its own hazard: it reads as a considered decision
    # about a route that no longer exists, and hides the day a real route takes
    # that path back.
    live = {(m, getattr(r, "path", ""))
            for r in all_routes
            for m in (getattr(r, "methods", None) or {"GET"})}
    stale = [entry for entry in PUBLIC if entry not in live]
    if stale:
        bad(f"{len(stale)} PUBLIC entry/entries name no live route", str(stale))
    else:
        ok("every PUBLIC entry still names a live route")

    print("\n=== the eleven that were open, driven for real ===")
    from fastapi.testclient import TestClient

    # Placeholders, not real ids. A 404 would also be a pass here, but a 401
    # proves the guard ran BEFORE the lookup -- which is what stops an
    # unauthenticated caller from probing which ids exist.
    zero = "00000000-0000-0000-0000-000000000000"
    probes = [
        ("GET", f"/platform/v1/orgs", None),
        ("GET", f"/platform/v1/orgs/{zero}/identities", None),
        ("GET", f"/platform/v1/orgs/{zero}/workspaces", None),
        ("GET", f"/platform/v1/orgs/{zero}/bindings/all", None),
        ("GET", f"/platform/v1/me?org_id={zero}&subject_id={zero}", None),
        ("POST", "/platform/v1/introspect", {"token": "x", "audience": "agentcore"}),
        ("POST", "/platform/v1/sessions:revoke",
         {"org_id": zero, "subject_id": zero}),
    ]
    with TestClient(app) as c:
        for method, path, body in probes:
            r = (c.get(path) if method == "GET"
                 else c.post(path, json=body))
            if r.status_code in (401, 403):
                ok(f"{method} {path.split('?')[0]} -> {r.status_code}")
            else:
                bad(f"{method} {path.split('?')[0]} ANSWERED ANONYMOUSLY",
                    f"{r.status_code} {r.text[:140]}")

        # The one that must NOT be locked. Everything verifying a token this
        # control plane signed reads it, including a service client before it holds
        # any credential at all.
        r = c.get("/platform/v1/.well-known/jwks.json")
        if r.status_code == 200 and r.json().get("keys"):
            ok("JWKS is still public and still serves keys")
        else:
            bad("JWKS BROKE -- token verification stops everywhere",
                f"{r.status_code} {r.text[:120]}")

        print("\n=== a WRONG service key is refused, not fallen back from ===")
        # The failure mode this guards against: require_service_or_operator
        # trying the key, catching its rejection, and dropping through to the
        # operator path. That turns a wrong key into "please sign in" and,
        # worse, lets a caller probe keys without ever learning the key was
        # what was wrong. The key must be tried first and its failure final.
        wrong = {"X-Service-Key": "definitely-not-the-key"}
        for method, path, body in (
                ("POST", "/platform/v1/introspect",
                 {"token": "x", "audience": "agentcore"}),
                ("POST", "/platform/v1/sessions:revoke",
                 {"org_id": zero, "subject_id": zero}),
                ("GET", f"/platform/v1/me?org_id={zero}&subject_id={zero}", None)):
            r = (c.get(path, headers=wrong) if method == "GET"
                 else c.post(path, json=body, headers=wrong))
            detail = str(r.json().get("detail", r.text))
            if r.status_code == 401 and "service_key" in detail:
                ok(f"{method} {path.split('?')[0]} with a wrong key -> 401 "
                   f"bad_service_key")
            else:
                bad(f"{method} {path.split('?')[0]} did not reject a wrong key "
                    f"as a KEY failure", f"{r.status_code} {detail[:120]}")

        print("\n=== an UNSET key does not mean 'anyone' ===")
        # A service credential that is not configured must fail closed. The
        # opposite -- treating "no key set" as "no key needed" -- is how a
        # deployment that simply forgot the variable ends up with the same
        # eleven open routes back, and nothing anywhere would say so.
        import os as _os
        # Every service key, the per-caller ones (G6) included: unset means none of them.
        saved = {k: _os.environ.pop(k) for k in list(_os.environ) if k.startswith("PLATFORM_SERVICE_KEY")}
        try:
            r = c.post("/platform/v1/introspect",
                       json={"token": "x", "audience": "agentcore"},
                       headers={"X-Service-Key": "anything"})
            if r.status_code == 503:
                ok("no key configured -> 503, NOT an open endpoint")
            else:
                bad("AN UNCONFIGURED KEY LET A CALLER THROUGH",
                    f"{r.status_code} {r.text[:120]}")
        finally:
            _os.environ.update(saved)

    print(f"\n{PASS} passed, {FAIL} failed")
    return 1 if FAIL else 0


if __name__ == "__main__":
    raise SystemExit(main())
