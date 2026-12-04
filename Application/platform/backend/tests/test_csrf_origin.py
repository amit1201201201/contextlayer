"""The CSRF guard must refuse other origins WITHOUT refusing the real front end.

    PLATFORM_DATABASE_URL=... PYTHONPATH=platform/backend \
      python platform/backend/tests/test_csrf_origin.py

WHY THIS EXISTS. The guard shipped comparing `Origin` against `Host` alone,
and that is wrong the moment anything sits in front of the service. Vite's dev
proxy sets `changeOrigin: true`, so the control plane saw Host `127.0.0.1:8007`
while the browser had asked for `localhost:3000`. They never matched, every
signed-in POST was refused, and SIGN-IN WAS IMPOSSIBLE -- the guard's first
contact with a real browser broke the product. A reverse proxy in front of a
deployment rewrites Host the same way, so this was never dev-only.

The four cases below are the ones that make a CSRF guard either useless or
unusable, and each has been one or the other here:

  * a proxied browser request must PASS   (this is the bug above)
  * a cross-site request must FAIL        (or the guard does nothing)
  * a request with no Origin must PASS    (browsers set it on exactly the
    requests this defends against; refusing would break curl, health checks
    and every service-to-service caller to stop a shape browsers do not make)
  * a bearer-authenticated request must PASS (an attacker's page cannot read a
    token, so it cannot attach one; cookies are forgeable precisely because
    the browser attaches them unasked)
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import _loop_policy  # noqa: F401,E402  -- psycopg + Windows; see the module

PASS = FAIL = 0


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


CSRF = "csrf.origin_rejected"


def _is_csrf(r) -> bool:
    if r.status_code != 403:
        return False
    try:
        return r.json().get("error", {}).get("code") == CSRF
    except Exception:  # noqa: BLE001
        return False


def main() -> int:
    from fastapi.testclient import TestClient

    from app.main import app

    # A body that cannot succeed, so every case below is decided by the GUARD
    # rather than by credentials. What matters is 403-csrf or not-403-csrf.
    body = {"email": "csrf-probe@example.com", "password": "not-the-password"}
    url = "/platform/v1/auth/login"
    jar = {"ag_session_exp": "1"}

    with TestClient(app) as c:
        print("\n=== the real front end, behind a proxy that rewrites Host ===")
        r = c.post(url, json=body, cookies=jar, headers={
            "origin": "http://localhost:3000",
            "host": "127.0.0.1:8007",            # what changeOrigin leaves
            "x-forwarded-host": "localhost:3000",  # what the proxy states
        })
        chk(not _is_csrf(r), "a proxied browser request is not refused",
            f"{r.status_code} {r.text[:140]}")

        print("=== direct, unproxied, same origin ===")
        r = c.post(url, json=body, cookies=jar, headers={
            "origin": "http://testserver", "host": "testserver"})
        chk(not _is_csrf(r), "an unproxied same-origin request is not refused",
            f"{r.status_code} {r.text[:140]}")

        print("=== the attack ===")
        r = c.post(url, json=body, cookies=jar, headers={
            "origin": "https://evil.example", "host": "127.0.0.1:8007"})
        chk(_is_csrf(r), "a cross-site request is refused",
            f"{r.status_code} {r.text[:140]}")

        # The forged header an attacker would reach for. A browser will not set
        # it cross-site, but the guard must not accept a MISMATCHED one either.
        r = c.post(url, json=body, cookies=jar, headers={
            "origin": "https://evil.example", "host": "127.0.0.1:8007",
            "x-forwarded-host": "127.0.0.1:8007"})
        chk(_is_csrf(r), "a cross-site request is refused even with "
                         "x-forwarded-host set to something else",
            f"{r.status_code} {r.text[:140]}")

        print("=== the callers that are not browsers ===")
        r = c.post(url, json=body)                       # no Origin, no cookies
        chk(not _is_csrf(r), "a request with no Origin is not refused",
            f"{r.status_code} {r.text[:140]}")

        r = c.post(url, json=body, cookies=jar, headers={
            "origin": "https://evil.example", "authorization": "Bearer x"})
        chk(not _is_csrf(r), "a bearer-authenticated request is not refused",
            f"{r.status_code} {r.text[:140]}")

        print("=== reads are not state changes ===")
        r = c.get("/readyz", cookies=jar, headers={"origin": "https://evil.example"})
        chk(not _is_csrf(r), "a GET is not refused", f"{r.status_code}")

    print(f"\n{PASS} passed, {FAIL} failed")
    return 1 if FAIL else 0


if __name__ == "__main__":
    raise SystemExit(main())
