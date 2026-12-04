"""An operator-created account gets the name it was given, or no name at all.

    PLATFORM_DATABASE_URL=... PLATFORM_ADMIN_DSN=... PYTHONPATH=platform/backend \
      python platform/backend/tests/test_user_names.py

WHAT THIS GUARDS. `create_user` used to write the EMAIL ADDRESS into
`display_name`, on every account, because the form had no name field and the
column is not nullable in spirit. Two screens then looked broken rather than
empty: the users list printed the same address twice -- once as who somebody is
and once as how to reach them -- and the console's identities table, which
deliberately refuses to print an address as a name, rendered a blank cell.

So both halves are asserted, and the second matters more than it looks: it is
easy to "fix" this by storing the local part of the address, or the username, or
any other plausible-looking guess, and every one of those puts a value nobody
chose into a field people read as a name. Absent is absent.

IT CLEANS UP AFTER ITSELF. The rows are created through the real API, so they
are real rows; the addresses are `@example.invalid` (RFC 2606, cannot resolve)
and everything created is removed in a `finally`, including on failure.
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


def chk(cond: bool, m: str, d: str = "") -> None:
    ok(m) if cond else bad(m, d)


def main() -> int:
    available, why = _as_operator.available()
    if not available:
        print(f"SKIP: {why}")
        return 0

    from fastapi.testclient import TestClient
    from sqlalchemy import create_engine, text

    from app.main import app

    eng = create_engine(_as_operator._admin_dsn(), future=True)
    tag = uuid.uuid4().hex[:6]
    named = f"nm-{tag}@example.invalid"
    unnamed = f"un-{tag}@example.invalid"
    org = f"Name Probe {tag}"

    try:
        with TestClient(app, headers=_as_operator.headers()) as c:
            print("\n=== a name is supplied ===")
            r = c.post("/platform/v1/identities", json={
                "username": named, "first_name": " Ada ", "last_name": " Lovelace ",
                "role": "super_admin", "organisation_name": org})
            chk(r.status_code == 201, "created", f"{r.status_code} {r.text[:200]}")

            print("=== no name is supplied ===")
            r = c.post("/platform/v1/identities", json={
                "username": unnamed, "role": "super_admin",
                "organisation_name": org})
            chk(r.status_code == 201, "created", f"{r.status_code} {r.text[:200]}")

        print("=== what landed in the row ===")
        with eng.begin() as conn:
            for email, want_dn, want_fn in ((named, "Ada Lovelace", "Ada"),
                                            (unnamed, None, None)):
                row = conn.execute(text(
                    "SELECT display_name, first_name, last_name "
                    "  FROM platform_persons WHERE contact_email = :e"),
                    {"e": email}).mappings().first()
                if row is None:
                    bad(f"no person row for {email}")
                    continue
                chk(row["display_name"] == want_dn,
                    f"display_name is {want_dn!r}", f"got {row['display_name']!r}")
                chk(row["first_name"] == want_fn,
                    f"first_name is {want_fn!r}", f"got {row['first_name']!r}")
                # The one that regresses if somebody "helpfully" fills the gap.
                chk(row["display_name"] != email,
                    "display_name is not the email address")
                pr = conn.execute(text(
                    "SELECT display_name FROM platform_principals WHERE email = :e"),
                    {"e": email}).mappings().first()
                if pr is not None:
                    chk(pr["display_name"] != email,
                        "principal display_name is not the email address",
                        f"got {pr['display_name']!r}")
    finally:
        with eng.begin() as conn:
            for email in (named, unnamed):
                conn.execute(text(
                    "DELETE FROM platform_role_bindings WHERE subject_id IN "
                    "(SELECT id FROM platform_principals WHERE email = :e)"),
                    {"e": email})
                conn.execute(text(
                    "DELETE FROM platform_principals WHERE email = :e"), {"e": email})
                conn.execute(text(
                    "DELETE FROM agentcore_user_organization_membership WHERE user_id IN "
                    "(SELECT id FROM agentcore_user WHERE lower(email) = :e)"),
                    {"e": email})
                conn.execute(text(
                    "DELETE FROM agentcore_user WHERE lower(email) = :e"), {"e": email})
                conn.execute(text(
                    "DELETE FROM platform_persons WHERE contact_email = :e"),
                    {"e": email})
            conn.execute(text(
                "DELETE FROM platform_organizations WHERE name = :n"), {"n": org})

    print(f"\n{PASS} passed, {FAIL} failed")
    return 1 if FAIL else 0


if __name__ == "__main__":
    raise SystemExit(main())
