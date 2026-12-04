"""A 422 must not hand the caller's own password back to them.

    PLATFORM_DATABASE_URL=... PYTHONPATH=platform/backend \
      python platform/backend/tests/test_validation_redacts_secrets.py

THE DEFECT. FastAPI's default validation body carries an `input` key holding the
SUBMITTED VALUE for every failing field — and for a missing-field error, `input`
is the WHOLE request body. So this:

    POST /platform/v1/auth/signup {"email": "...", "password": "..."}

with `first_name` absent replied:

    {"detail":[{"type":"missing","loc":["body","first_name"],
                "input":{"email":"x@pwc.com","password":"SuperSecret123!"}}]}

in plaintext, in a response that a proxy log, a browser devtools capture or an
error-tracking SDK records verbatim. Reproduced against a running control plane
on 2026-08-22, found while driving the sign-up form in a browser.

WHY THE WHOLE `input` IS NOT SIMPLY DROPPED. "Which field, and why" is what
makes a 422 actionable, and for a malformed — rather than missing — field the
offending value is often the fastest way to see what went wrong. Only values
under a secret-looking NAME are replaced, at any depth, so the rest of the
diagnostic survives.

THE MATCH IS ON THE NAME, AS A SUBSTRING. `password`, `new_password` and
`password_confirm` are all covered without enumerating them, which is the
property that matters: the next field somebody adds is covered before anybody
remembers to add it to a list.
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import _loop_policy  # noqa: F401,E402  -- psycopg + Windows

from fastapi.testclient import TestClient  # noqa: E402

from app.main import app  # noqa: E402

PASS = FAIL = 0

SECRET = "SuperSecret123!ThisMustNotAppear"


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
    client = TestClient(app, raise_server_exceptions=False)

    print("=== a missing field must not echo the password ===")
    r = client.post("/platform/v1/auth/signup",
                    json={"email": "redaction-probe@pwc.com", "password": SECRET})
    body = r.text
    chk(r.status_code == 422, "the request is still a validation error",
        f"got {r.status_code}")
    chk(SECRET not in body, "the submitted password is absent from the body",
        body[:200])
    chk("[redacted]" in body, "the field is marked redacted rather than removed",
        body[:200])
    chk("first_name" in body, "the useful half of the 422 survives",
        "the caller can no longer tell which field was missing")

    print("=== other secret-looking names are covered too ===")
    for field in ("client_secret", "api_key", "private_key", "passphrase",
                  "new_password", "refresh_token"):
        r = client.post("/platform/v1/auth/signup",
                        json={"email": "redaction-probe@pwc.com", field: SECRET})
        chk(SECRET not in r.text, f"{field} is not echoed", r.text[:160])

    print("=== a NON-secret field is still shown, or a 422 stops being useful ===")
    r = client.post("/platform/v1/auth/signup",
                    json={"email": "not-an-email", "password": SECRET})
    chk("not-an-email" in r.text or r.status_code in (200, 201, 409),
        "an ordinary field's value is still returned",
        f"{r.status_code} {r.text[:160]}")

    print(f"\n{PASS} passed, {FAIL} failed")
    return 1 if FAIL else 0


if __name__ == "__main__":
    raise SystemExit(main())
