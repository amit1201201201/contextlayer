"""F14: no session credential is ever published in a response body.

    PLATFORM_DATABASE_URL=... PYTHONPATH=platform/backend \
      python platform/backend/tests/test_no_token_in_body.py

THE SHAPE OF THE DEFECT. `signup`, `login`, `refresh` and `sso/azure` all set
the session as HttpOnly cookies AND returned the same values in the JSON body.
A body reaches everything a cookie does not: proxy logs, response-buffering
middleware, browser devtools captures, error-tracking SDKs, and any script on
the page. The cookie is HttpOnly precisely so script cannot read it; publishing
the same string beside it hands back what the flag withholds.

`refresh_token` -- the week-long half -- was removed first. `access_token`
stayed behind a note saying AgentFabric read it and sent it as a bearer, so
removing it would break sign-in.

THAT NOTE WAS WRONG, and the evidence was in AgentFabric's own source:
`customGetAccessToken()` reads the token from the `access_token_ag` COOKIE,
which this module sets `httponly=True`. Script cannot read an HttpOnly cookie,
so the helper returned null on every call and the `Authorization: Bearer` line
it guards never executed once. Requests authenticated because the axios client
sets `withCredentials` and the browser attaches the cookie unasked.

Verified in a real browser before the removal: `document.cookie` listed only
`ag_session_exp`, never `access_token_ag`.

WHAT THIS TEST IS FOR. The body is filtered by `response_model=AuthOut`, so a
field re-added to that model reappears in FOUR endpoints at once, silently and
without touching any of them. That is a one-line regression with no obvious
blast radius, which is exactly the kind worth pinning.
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import _loop_policy  # noqa: F401,E402  -- psycopg + Windows

from fastapi.testclient import TestClient  # noqa: E402

from app.api.auth import AuthOut  # noqa: E402
from app.main import app  # noqa: E402

PASS = FAIL = 0

#: Any of these in a response body is the defect, whatever it is called.
CREDENTIAL_FIELDS = ("access_token", "refresh_token", "id_token", "session_token")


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
    print("=== the response MODEL carries no credential ===")
    fields = set(AuthOut.model_fields)
    for name in CREDENTIAL_FIELDS:
        chk(name not in fields, f"AuthOut has no {name}", f"fields: {sorted(fields)}")
    chk("expires_in" in fields,
        "the session's lifetime is still reported",
        "the SPA needs this to know when to refresh")

    # `response_model=AuthOut` is what filters these four. A field added back to
    # the model reappears in all of them at once.
    print("=== and all four endpoints are filtered by it ===")
    src = (Path(__file__).resolve().parents[1] / "app" / "api" / "auth.py").read_text(
        encoding="utf-8")
    for route in ("/signup", "/login", "/refresh", "/sso/azure"):
        chk(f'"{route}", response_model=AuthOut' in src
            or f'"{route}", response_model=AuthOut)' in src,
            f"{route} returns AuthOut",
            "an endpoint returning a raw dict bypasses the filter entirely")

    print("=== live: signup issues cookies and publishes nothing ===")
    with TestClient(app, raise_server_exceptions=False) as client:
        email = f"f14-probe-{int(time.time())}@pwc.com"
        r = client.post("/platform/v1/auth/signup", json={
            "email": email, "password": "Tq7mtWANTV223MuLH!7z",
            "first_name": "F", "last_name": "14"})

        chk(r.status_code == 201, "sign-up still succeeds", f"{r.status_code} {r.text[:160]}")
        if r.status_code == 201:
            body = r.json()
            for name in CREDENTIAL_FIELDS:
                chk(name not in body, f"the body carries no {name}", str(sorted(body)))

            raw = [h[1] for h in r.headers.raw if h[0].lower() == b"set-cookie"]
            names = [c.decode().split("=")[0] for c in raw]
            chk("access_token_ag" in names, "the access cookie is still issued", str(names))
            chk("refresh_token_ag" in names, "the refresh cookie is still issued", str(names))
            # THE WHOLE POINT. A credential moved out of the body and into a
            # cookie script can read is not a fix.
            chk(all(b"HttpOnly" in c for c in raw if b"token_ag" in c),
                "both token cookies are HttpOnly",
                "a readable cookie is the same exposure by another route")
            chk(any(b"ag_session_exp" in c and b"HttpOnly" not in c for c in raw),
                "the session marker stays readable",
                "the SPA reads this to know it is signed in; it is not a credential")

    print(f"\n{PASS} passed, {FAIL} failed")
    return 1 if FAIL else 0


if __name__ == "__main__":
    raise SystemExit(main())
