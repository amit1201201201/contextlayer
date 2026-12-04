"""Platform Configurations. The page is worthless unless the issuer reads it.

    PLATFORM_DATABASE_URL=... PLATFORM_ADMIN_DSN=... PYTHONPATH=platform/backend \
      python platform/backend/tests/test_settings.py

THE ONLY ASSERTION THAT MATTERS is the last one: change the session timeout,
sign in, and check that the token's `exp` actually moved. Everything else --
the GET, the PUT, the validation -- can pass perfectly on a settings page that
edits a table nothing consults, which saves, reloads, shows the new number, and
changes no behaviour whatsoever. That failure is invisible until somebody times
a session in production.
"""

from __future__ import annotations

import sys
import time
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import _loop_policy  # noqa: F401,E402  -- psycopg + Windows; see the module
import _as_operator  # noqa: E402

PASS = FAIL = 0
SEEDED = {"session_timeout": ("600", "sec"), "refresh_timeout": ("604800", "sec"),
          "persistent_cookie": ("true", "bool"), "redis_ttl": ("3600", "sec")}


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

    import jwt
    from fastapi.testclient import TestClient
    from sqlalchemy import create_engine, text

    from app.api.auth import hash_password
    from app.main import app

    engine = create_engine(_as_operator._admin_dsn(), future=True)
    email = f"settings-probe-{uuid.uuid4().hex[:8]}@example.invalid"

    try:
        with TestClient(app, headers=_as_operator.headers()) as c:
            print("\n=== reading ===")
            r = c.get("/platform/v1/settings")
            rows = {x["key"]: x for x in r.json()} if r.status_code == 200 else {}
            if set(rows) >= set(SEEDED):
                ok(f"GET returns all {len(rows)} settings")
            else:
                bad("GET /settings", f"{r.status_code} {r.text[:160]}")
                return 1

            print("\n=== validation happens before anything is written ===")
            r = c.put("/platform/v1/settings",
                      json={"settings": [{"key": "session_timeout", "value": "1",
                                          "unit": "sec"}]})
            if r.status_code == 422:
                ok("a 1-second session -> 422 (below the floor)")
            else:
                bad("no lower bound", str(r.status_code))

            r = c.put("/platform/v1/settings",
                      json={"settings": [{"key": "session_timeout", "value": "400",
                                          "unit": "days"}]})
            if r.status_code == 422:
                ok("a 400-day session -> 422 (above the ceiling)")
            else:
                bad("no upper bound", str(r.status_code))

            r = c.put("/platform/v1/settings",
                      json={"settings": [{"key": "sesion_timeout", "value": "600"}]})
            # THE REASON, not just the status. With the allowlist removed a
            # misspelled key still 422s -- it falls through to the boolean
            # branch and fails as "not_a_boolean" -- so a status-only
            # assertion passes while the allowlist is gone. Found by mutation.
            reason = ""
            try:
                reason = r.json().get("detail", {}).get("error", {}).get("reason_code", "")
            except Exception:  # noqa: BLE001
                pass
            if r.status_code == 422 and reason == "unknown_setting":
                ok("a misspelled key -> 422 unknown_setting")
            else:
                bad("unknown key not refused by the allowlist",
                    f"{r.status_code} reason={reason!r}")

            # One bad value in a batch must not half-apply the batch.
            r = c.put("/platform/v1/settings", json={"settings": [
                {"key": "redis_ttl", "value": "7200", "unit": "sec"},
                {"key": "session_timeout", "value": "0", "unit": "sec"},
            ]})
            after = {x["key"]: x["value"] for x in c.get("/platform/v1/settings").json()}
            if r.status_code == 422 and after["redis_ttl"] == "3600":
                ok("a batch with one bad value writes NONE of it")
            else:
                bad("batch half-applied",
                    f"{r.status_code}, redis_ttl={after.get('redis_ttl')}")

            print("\n=== and now the one that matters ===")
            with engine.begin() as conn:
                person = conn.execute(text("""
                    INSERT INTO platform_persons
                      (primary_idp_subject, display_name, contact_email)
                    VALUES (:s, 'Settings probe', :e) RETURNING id
                """), {"s": email, "e": email}).scalar()
                conn.execute(text("""
                    INSERT INTO platform_credentials (person_id, email, password_hash)
                    VALUES (:p, :e, :h)
                """), {"p": person, "e": email, "h": hash_password("Passw0rd#2026")})

            def token_lifetime() -> int:
                r = c.post("/platform/v1/auth/login",
                           json={"email": email, "password": "Passw0rd#2026"})
                # F14: the token is only in the cookie now. `r` is still
                # needed -- a failed login would leave a stale cookie and the
                # lifetime read would silently measure the previous session.
                assert r.status_code == 200, r.text[:160]
                claims = jwt.decode(c.cookies.get("access_token_ag", ""), options={
                    "verify_signature": False, "verify_aud": False})
                return int(claims["exp"] - claims["iat"])

            before = token_lifetime()
            r = c.put("/platform/v1/settings",
                      json={"settings": [{"key": "session_timeout", "value": "45",
                                          "unit": "min"}]})
            after_ttl = token_lifetime()

            if before == 600 and after_ttl == 45 * 60:
                ok(f"changing the setting MOVED the token's exp "
                   f"({before}s -> {after_ttl}s)")
            else:
                bad("THE SETTING DOES NOT REACH THE ISSUER",
                    f"token lifetime was {before}s, is {after_ttl}s after "
                    f"setting 45 min. The page edits a value nothing reads.")

            # And the cookie must move with it, or the session outlives the token.
            r = c.post("/platform/v1/auth/login",
                       json={"email": email, "password": "Passw0rd#2026"})
            cookie = r.headers.get("set-cookie", "")
            if "Max-Age=2700" in cookie or "max-age=2700" in cookie:
                ok("the access cookie's Max-Age moved with it")
            else:
                bad("cookie lifetime did not follow the setting",
                    cookie[:120] or "(no set-cookie)")
    finally:
        # Put the seeded values back and remove the probe account, whatever
        # happened -- a suite that leaves a 45-minute session timeout behind has
        # changed the deployment.
        with engine.begin() as conn:
            for key, (value, unit) in SEEDED.items():
                conn.execute(text(
                    "UPDATE platform_timeout_settings SET value = :v, unit = :u,"
                    " updated_by = NULL WHERE key = :k"),
                    {"v": value, "u": unit, "k": key})
            conn.execute(text("DELETE FROM platform_credentials WHERE email = :e"),
                         {"e": email})
            conn.execute(text("DELETE FROM platform_persons WHERE contact_email = :e"),
                         {"e": email})
            restored = dict(conn.execute(text(
                "SELECT key, value FROM platform_timeout_settings")).all())
        if all(restored.get(k) == v for k, (v, _u) in SEEDED.items()):
            ok("settings restored to their seeded values")
        else:
            bad("SETTINGS LEFT CHANGED", str(restored))

    print(f"\n{PASS} passed, {FAIL} failed")
    return 1 if FAIL else 0


if __name__ == "__main__":
    raise SystemExit(main())
