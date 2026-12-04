"""Identity lives here now. The rules that decide who gets in.

    PLATFORM_DATABASE_URL=... PLATFORM_ADMIN_DSN=... PYTHONPATH=platform/backend \
      python platform/backend/tests/test_auth.py

Login, signup and SSO moved out of AgentCore so that one identity serves both
products. What is worth pinning is not that the happy path works -- the
end-to-end run shows that -- but the handful of behaviours that fail silently
and look fine:

  * a wrong email and a wrong password answer identically, or this endpoint
    becomes a "does this person have an account here" oracle;
  * a reset token is single use, or a leaked link stays live for ever;
  * an unset PLATFORM_ROOT_EMAIL makes NOBODY root, never everybody;
  * a refresh token cannot be used as an access token;
  * signing up with a password and later signing in with SSO is one
    person, not two -- platform_upsert_person must link them by email
    when the subject is new, not fork a second, org-less identity.
"""

from __future__ import annotations

import os
import sys
import uuid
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


def _reason(r) -> str:
    try:
        return r.json().get("detail", {}).get("error", {}).get("reason_code", "")
    except Exception:  # noqa: BLE001
        return ""


def main() -> int:
    if not os.environ.get("PLATFORM_DATABASE_URL"):
        print("SKIP: PLATFORM_DATABASE_URL is not set.")
        return 0

    os.environ["PLATFORM_RESET_TOKEN_IN_RESPONSE"] = "true"

    from fastapi.testclient import TestClient

    from app.api.auth import configured_root_email, is_root_email, verify_password
    from app.main import app

    # NOT `@example.invalid`, WHICH SIGNUP NOW REFUSES. `SignupIn.email` is an
    # EmailStr (F11), and email_validator rejects RFC 2606's reserved names --
    # .invalid, .example, .test -- because an address there provably cannot
    # receive mail, and the address is where a password reset goes.
    #
    # Correct for the product and inconvenient here, since those are exactly the
    # domains reserved FOR tests. The random local part is what keeps this
    # throwaway; the domain only has to be one nobody would route to. Sibling
    # suites that create people through the OPERATOR endpoint still use
    # `@example.invalid` -- that path takes a username, not an EmailStr.
    email = f"authtest-{uuid.uuid4().hex[:10]}@authtest-not-a-real-domain.com"
    password = "Passw0rd#2026"

    print("\n=== the root-email rule ===")
    saved = os.environ.pop("PLATFORM_ROOT_EMAIL", None)
    saved2 = os.environ.pop("AGENTCORE_PLATFORM_ROOT_EMAIL", None)
    # The retired variable must not confer anything. It used to be a fallback,
    # which is how the same fact came to be declared in two places.
    os.environ["AGENTCORE_PLATFORM_ROOT_EMAIL"] = "impostor@example.com"
    try:
        if configured_root_email() == "" and not is_root_email("") \
                and not is_root_email("anyone@example.com"):
            ok("unset means NOBODY is root, including the empty string")
        else:
            bad("unset root email", "somebody is root with no setting")
        if not is_root_email("impostor@example.com"):
            ok("AGENTCORE_PLATFORM_ROOT_EMAIL is ignored, not a fallback")
        else:
            bad("retired variable still grants root",
                "AGENTCORE_PLATFORM_ROOT_EMAIL was honoured")
        os.environ["PLATFORM_ROOT_EMAIL"] = "  Owner@Example.COM  "
        if is_root_email("owner@example.com") and not is_root_email("other@x.com"):
            ok("matched case- and whitespace-insensitively")
        else:
            bad("root email normalisation")
        # Not a prefix, not a domain, not a superstring.
        near = ["owner@example.com.attacker.net", "notowner@example.com",
                "owner@example.co", "@example.com", "owner"]
        if not any(is_root_email(n) for n in near):
            ok("only the exact address matches, never a prefix")
        else:
            bad("root email matched something near it",
                str([n for n in near if is_root_email(n)]))
    finally:
        os.environ.pop("PLATFORM_ROOT_EMAIL", None)
        os.environ.pop("AGENTCORE_PLATFORM_ROOT_EMAIL", None)
        if saved is not None:
            os.environ["PLATFORM_ROOT_EMAIL"] = saved
        if saved2 is not None:
            os.environ["AGENTCORE_PLATFORM_ROOT_EMAIL"] = saved2

    print("\n=== an unparseable hash is a failed login, never a successful one ===")
    for junk in ("", "not-a-hash", "$2b$12$tooshort", "plaintext-password"):
        if verify_password("anything", junk):
            bad("verify_password accepted a non-hash", repr(junk))
            break
    else:
        ok("verify_password refuses every malformed stored value")

    with TestClient(app) as c:
        print("\n=== signup ===")
        # `display_name` IS NO LONGER SETTABLE. Sign-up takes the two name
        # parts and derives it, so that the three cannot disagree; sending
        # display_name here silently set nothing while first_name/last_name --
        # which are required -- were missing, and the 422 read as an email
        # problem.
        r = c.post("/platform/v1/auth/signup",
                   json={"email": email, "password": password,
                         "first_name": "Auth", "last_name": "Test"})
        # THE SESSION IS THE COOKIE, NOT A FIELD -- F14. This used to assert
        # `r.json()["access_token"]`, which stopped existing when the last
        # credential was removed from the body. The cookie is what actually
        # carries the session; asserting on it is asserting the real thing.
        if r.status_code == 201 and c.cookies.get("access_token_ag"):
            ok("signup -> 201 with a session")
        else:
            bad("signup", f"{r.status_code} {r.text[:160]}")
            return 1

        r = c.post("/platform/v1/auth/signup",
                   json={"email": email.upper(), "password": password,
                         "first_name": "Auth", "last_name": "Test"})
        if r.status_code == 409:
            ok("the SAME address in different case -> 409, not a second account")
        else:
            bad("case-different signup", f"{r.status_code} {r.text[:120]}")

        # 422, NOT 400, AND THE CHANGE IS THE POINT. `SignupIn.email` is an
        # EmailStr now (F11), so an unparseable address is refused by the model
        # before the handler runs. The handler's own `"@" not in email` check --
        # which returned 400, and which called "nope@x" valid -- was removed
        # rather than kept beside it: two rules for one input answer differently
        # depending on which is stricter today, and the weaker one decides what
        # actually reaches the database.
        r = c.post("/platform/v1/auth/signup",
                   json={"email": "nope", "password": password,
                         "first_name": "A", "last_name": "B"})
        if r.status_code == 422:
            ok("an unparseable address -> 422 from the model")
        else:
            bad("invalid email accepted", str(r.status_code))

        r = c.post("/platform/v1/auth/signup",
                   json={"email": f"x-{uuid.uuid4().hex[:6]}@y.com", "password": "short",
                         "first_name": "A", "last_name": "B"})
        if r.status_code == 422:
            ok("a password under 8 characters -> 422")
        else:
            bad("short password accepted", str(r.status_code))

        print("\n=== SSO must link to the account that just signed up, not fork one ===")
        # `email` already exists as a platform_persons row, keyed on
        # `primary_idp_subject = email` -- that is what password signup
        # writes. Calling the same function SSO calls, with a subject it has
        # never seen but this same email, is exactly what "Continue with
        # Microsoft" does the first time somebody who already has a password
        # account uses it. It must find the existing person, not create a
        # second one with no organisation and no role bindings.
        import psycopg
        # PLATFORM_DATABASE_URL is a SQLAlchemy URL (`postgresql+psycopg://`);
        # psycopg.connect wants the plain libpq form.
        dsn = os.environ["PLATFORM_DATABASE_URL"].replace("postgresql+psycopg://", "postgresql://")
        with psycopg.connect(dsn, autocommit=True) as pg:
            cur = pg.execute(
                "SELECT id FROM platform_persons WHERE primary_idp_subject = %s", (email,))
            before_id = cur.fetchone()
            if before_id is None:
                bad("SSO-link setup", "no person row for the address signup just created")
            else:
                fake_oid = f"oidctest-{uuid.uuid4().hex}"
                cur = pg.execute(
                    "SELECT platform_upsert_person(%s, %s, %s)",
                    (fake_oid, "Auth Test", email))
                after_id = cur.fetchone()[0]
                if str(after_id) == str(before_id[0]):
                    ok("a new subject with a known email adopts the existing person")
                else:
                    bad("SSO forked a second person for the same email",
                        f"before={before_id[0]} after={after_id}")

                cur = pg.execute(
                    "SELECT primary_idp_subject FROM platform_persons WHERE id = %s",
                    (before_id[0],))
                moved = cur.fetchone()[0]
                if moved == fake_oid:
                    ok("the subject moved onto the existing person, so their next "
                       "SSO sign-in finds them directly")
                else:
                    bad("primary_idp_subject did not move", repr(moved))

        print("\n=== login says one thing whichever half is wrong ===")
        wrong_pw = c.post("/platform/v1/auth/login",
                          json={"email": email, "password": "not-the-password"})
        no_such = c.post("/platform/v1/auth/login",
                         json={"email": f"ghost-{uuid.uuid4().hex[:8]}@example.invalid",
                               "password": password})
        if (wrong_pw.status_code == no_such.status_code == 401
                and _reason(wrong_pw) == _reason(no_such)):
            ok(f"wrong password and unknown account are indistinguishable "
               f"({_reason(wrong_pw)})")
        else:
            bad("login leaks whether the account exists",
                f"{wrong_pw.status_code}/{_reason(wrong_pw)} vs "
                f"{no_such.status_code}/{_reason(no_such)}")

        r = c.post("/platform/v1/auth/login", json={"email": email, "password": password})
        if r.status_code == 200:
            ok("correct credentials -> 200")
            # From the COOKIE -- the body no longer carries it (F14). A test
            # client can read an HttpOnly cookie; only a browser is bound by
            # that flag, which is why this still works and page script does not.
            token = c.cookies.get("access_token_ag", "")

            # F14 · THE REFRESH TOKEN IS NOT IN THE BODY ANY MORE, and this is
            # the guard that keeps it out. It is the long-lived half -- a week,
            # against minutes for the access token -- and it was returned in
            # every auth response while the same value was already set as an
            # HttpOnly cookie. Nothing ever sent it back: /refresh reads the
            # cookie by design, so the body copy was stored by two front ends
            # and presented to nobody.
            if "refresh_token" in r.json():
                bad("the refresh token is back in the login body",
                    "it reaches response logs, proxies and any script on the "
                    "page, and no client can use it")
            else:
                ok("no refresh token in the response body")

            # Read it from where it actually lives now. That this is non-empty
            # is also the assertion that a refresh token is still ISSUED --
            # removing it from the body must not stop it being minted.
            refresh = c.cookies.get("refresh_token_ag", "")
            if not refresh:
                bad("no refresh cookie was set", "the session cannot be renewed")
        else:
            bad("login", f"{r.status_code} {r.text[:160]}")
            return 1

        if {"access_token_ag", "refresh_token_ag"} <= set(c.cookies.keys()):
            ok("both cookies set")
        else:
            bad("cookies", str(list(c.cookies.keys())))

        print("\n=== a refresh token is not an access token ===")
        r = c.get("/platform/v1/auth/me", headers={"Authorization": f"Bearer {refresh}"})
        if r.status_code == 401 and _reason(r) == "wrong_token_type":
            ok("refresh token rejected as a credential -> 401 wrong_token_type")
        else:
            bad("refresh token accepted as an access token",
                f"{r.status_code} {r.text[:120]}")

        r = c.get("/platform/v1/auth/me", headers={"Authorization": f"Bearer {token}"})
        if r.status_code == 200 and r.json().get("email") == email:
            ok("/auth/me returns the caller")
        else:
            bad("/auth/me", f"{r.status_code} {r.text[:120]}")

        print("\n=== password reset ===")
        known = c.post("/platform/v1/auth/password/reset-request", json={"email": email})
        unknown = c.post("/platform/v1/auth/password/reset-request",
                         json={"email": f"ghost-{uuid.uuid4().hex[:8]}@example.invalid"})
        if (known.status_code == unknown.status_code == 200
                and known.json().get("message") == unknown.json().get("message")):
            ok("a known and an unknown address answer identically")
        else:
            bad("reset-request leaks whether the account exists",
                f"{known.status_code} vs {unknown.status_code}")

        reset_token = known.json().get("reset_token")
        if not reset_token:
            bad("no reset token issued", "PLATFORM_RESET_TOKEN_IN_RESPONSE was set")
            return 1

        r = c.post("/platform/v1/auth/password/validate-token", json={"token": reset_token})
        if r.status_code == 200 and r.json().get("valid") is True:
            ok("validate-token says the link is good")
        else:
            bad("validate-token", f"{r.status_code} {r.text[:120]}")

        # ... and did NOT consume it. Checking twice is what a user does when
        # they open the reset page, go away, and come back.
        r = c.post("/platform/v1/auth/password/validate-token", json={"token": reset_token})
        if r.status_code == 200 and r.json().get("valid") is True:
            ok("validating twice does not spend the token")
        else:
            bad("validate-token consumed the token", f"{r.status_code}")

        new_password = "N3wPassw0rd#2026"
        r = c.post("/platform/v1/auth/password/reset",
                   json={"token": reset_token, "new_password": new_password})
        if r.status_code == 200:
            ok("reset -> 200")
        else:
            bad("reset", f"{r.status_code} {r.text[:160]}")

        r = c.post("/platform/v1/auth/password/reset",
                   json={"token": reset_token, "new_password": "Another#2026x"})
        if r.status_code == 400:
            ok("the same token a second time -> 400 (single use)")
        else:
            bad("reset token reusable", f"{r.status_code} -- a leaked link is permanent")

        old = c.post("/platform/v1/auth/login", json={"email": email, "password": password})
        new = c.post("/platform/v1/auth/login", json={"email": email, "password": new_password})
        if old.status_code == 401 and new.status_code == 200:
            ok("the old password stops working and the new one starts")
        else:
            bad("reset did not take effect",
                f"old={old.status_code} new={new.status_code}")

        print("\n=== logout ===")
        r = c.post("/platform/v1/auth/logout")
        if r.status_code == 200:
            ok("logout -> 200")
        else:
            bad("logout", str(r.status_code))

    print(f"\n{PASS} passed, {FAIL} failed")
    return 1 if FAIL else 0


if __name__ == "__main__":
    raise SystemExit(main())
