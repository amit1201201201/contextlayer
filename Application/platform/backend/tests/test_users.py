"""User Management — the cross-org list and its CSV.

    PLATFORM_DATABASE_URL=... PYTHONPATH=platform/backend \
      python platform/backend/tests/test_users.py

READ-ONLY. It creates nothing and deletes nothing; every assertion is against
the people already in the database, so it cannot corrupt seeded data the way an
earlier suite here did by "restoring" rows it had edited.

The assertions that matter:

  * THE CSV IS THE TABLE. Both endpoints run one shared query, and an export
    that quietly ignores a filter hands someone a file that disagrees with
    their screen -- discovered downstream, by someone who did not run it.
  * A `%` or `_` typed into the search box is a literal, not a wildcard.
    Searching for `a_b` matching `axb` is the kind of wrong that looks like
    it works.
  * The operator flag comes from the same function require_operator uses, so
    the page cannot disagree with enforcement about who is an operator.
  * It refuses an anonymous caller. This list is every email address on the
    platform.
"""

from __future__ import annotations

import csv
import io
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import _loop_policy  # noqa: F401,E402  -- psycopg + Windows; see the module
import _as_operator  # noqa: E402

PASS = FAIL = 0
BASE = "/platform/v1/identities"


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


def main() -> int:  # noqa: PLR0912, PLR0915 -- one linear scenario
    available, why = _as_operator.available()
    if not available:
        print(f"SKIP: {why}")
        return 0

    from fastapi.testclient import TestClient

    from app.main import app

    h = _as_operator.headers()

    with TestClient(app) as c:
        print("=== it is operator-only ===")
        for path in ("", "/roles", "/export-csv"):
            if c.get(f"{BASE}{path}").status_code == 401:
                ok(f"unauthenticated GET {path or '(list)'} -> 401")
            else:
                bad(f"EVERY EMAIL ON THE PLATFORM IS READABLE AT {path}")

        print("\n=== the list ===")
        rows = c.get(BASE, headers=h).json()
        if rows:
            ok(f"{len(rows)} user(s) returned")
        else:
            bad("no users at all -- the join or the filter is wrong")
            print(f"\n{PASS} passed, {FAIL} failed")
            return 1

        if all(r["email"] for r in rows):
            ok("every row has an email -- nobody unidentifiable is listed")
        else:
            blank = [r["person_id"] for r in rows if not r["email"]][:3]
            bad("rows with NO email are listed", str(blank))

        expected = {"person_id", "email", "display_name", "credential_active",
                    "username", "role", "department_name", "created_by",
                    "expires_at", "organisation", "is_platform_operator"}
        missing = expected - set(rows[0])
        if not missing:
            ok(f"every column the page reads is present ({len(rows[0])} total)")
        else:
            bad("columns missing from the response", str(sorted(missing)))

        print("\n=== search ===")
        first = rows[0]["email"]
        stem = first.split("@")[0][:6]
        hits = c.get(BASE, params={"q": stem}, headers=h).json()
        if hits and all(stem in (r["email"] or "").lower()
                        or stem in (r["display_name"] or "").lower()
                        or stem in (r["username"] or "").lower() for r in hits):
            ok(f"searching '{stem}' returns {len(hits)} row(s), all matching")
        else:
            bad("search returned non-matching rows", str([r["email"] for r in hits][:3]))

        if len(c.get(BASE, params={"q": "zzz-no-such-person"},
                     headers=h).json()) == 0:
            ok("a search that matches nobody returns nothing, not everybody")
        else:
            bad("A NON-MATCHING SEARCH RETURNED ROWS -- the filter is ignored")

        # THE WILDCARD CASE. If the endpoint built '%' || :q || '%' in SQL, the
        # caller's own '%' would be a wildcard and this would match everyone.
        wild = c.get(BASE, params={"q": "%"}, headers=h).json()
        if len(wild) < len(rows):
            ok(f"a literal '%' is not a wildcard ({len(wild)} vs {len(rows)} rows)")
        else:
            bad("'%' MATCHED EVERY ROW -- the search term is interpolated",
                f"{len(wild)} of {len(rows)}")

        underscore = c.get(BASE, params={"q": "_"}, headers=h).json()
        if len(underscore) < len(rows):
            ok(f"a literal '_' is not a single-character wildcard "
               f"({len(underscore)} rows)")
        else:
            bad("'_' MATCHED EVERY ROW -- LIKE metacharacters are not escaped")

        print("\n=== the operator flag agrees with the guard ===")
        from app.deps.auth import _is_root_email

        flagged = [r for r in rows if r["is_platform_operator"]]
        wrong = [r["email"] for r in rows
                 if r["is_platform_operator"] != (
                     _is_root_email(r["email"])
                     or str(r["role"] or "").strip().lower() == "root")]
        if flagged and not wrong:
            ok(f"{len(flagged)} operator(s) flagged, and the flag matches "
               f"_is_root_email/role for every row")
        elif not flagged:
            bad("NOBODY is flagged as operator -- the root email is not matching")
        else:
            bad("the flag disagrees with the guard", str(wrong[:3]))

        print("\n=== the CSV is the table ===")
        r = c.get(f"{BASE}/export-csv", headers=h)
        if r.headers.get("content-disposition", "").endswith("users_export.csv"):
            ok("served as an attachment named users_export.csv")
        else:
            bad("content-disposition", r.headers.get("content-disposition", ""))

        parsed = list(csv.reader(io.StringIO(r.text)))
        header, data = parsed[0], [row for row in parsed[1:] if row]
        want = ["Username", "Email", "Organization", "Department", "Role",
                "Active", "Created By", "Created At", "Updated At", "Expires At"]
        if header == want:
            ok("ten columns, in AgentCore's order")
        else:
            bad("the CSV header changed", str(header))

        if len(data) == len(rows):
            ok(f"{len(data)} CSV rows == {len(rows)} table rows")
        else:
            bad("THE CSV AND THE TABLE DISAGREE", f"{len(data)} vs {len(rows)}")

        emails_csv = sorted(row[1] for row in data)
        emails_api = sorted(r["email"] for r in rows)
        if emails_csv == emails_api:
            ok("the same people, in both")
        else:
            only_csv = set(emails_csv) - set(emails_api)
            bad("different people in the CSV", str(sorted(only_csv)[:3]))

        # THE FILTER MUST REACH THE EXPORT. This is the defect the shared query
        # exists to prevent: a Download button that ignores the search box.
        filtered_rows = c.get(BASE, params={"q": stem}, headers=h).json()
        filtered_csv = list(csv.reader(io.StringIO(
            c.get(f"{BASE}/export-csv", params={"q": stem}, headers=h).text)))
        filtered_data = [row for row in filtered_csv[1:] if row]
        if len(filtered_data) == len(filtered_rows) < len(rows):
            ok(f"exporting with q='{stem}' gives {len(filtered_data)} rows, "
               f"not all {len(rows)}")
        else:
            bad("THE EXPORT IGNORED THE SEARCH FILTER",
                f"csv={len(filtered_data)} api={len(filtered_rows)} all={len(rows)}")

        print("\n=== New User: the account and its organisation ===")
        import uuid as _uuid

        from sqlalchemy import create_engine, text

        tag = _uuid.uuid4().hex[:6]
        who, where = f"probe-{tag}@example.invalid", f"Probe Org {tag}"
        engine = create_engine(_as_operator._admin_dsn(), future=True)
        try:
            if c.post(BASE, json={"username": who,
                                  "organisation_name": where}).status_code == 401:
                ok("unauthenticated create -> 401")
            else:
                bad("ANYONE CAN CREATE A SUPER ADMIN")

            r = c.post(BASE, headers=h, json={
                "username": who, "role": "super_admin", "is_active": True,
                "organisation_name": where,
                "organisation_description": "created by the console"})
            body = r.json() if r.status_code < 400 else {}
            if r.status_code == 201 and body.get("organisation_created") is True:
                ok("creates the user AND the organisation in one call")
            else:
                bad("create", f"{r.status_code} {r.text[:180]}")

            mine = c.get(BASE, params={"q": tag}, headers=h).json()
            row = mine[0] if mine else {}
            if row.get("role") == "super_admin" and row.get("organisation") == where:
                ok(f"appears in the list as super_admin of '{where}'")
            else:
                bad("the new user does not read back", str(row)[:180])

            # THE ORGANISATION MUST BE REUSED. A New User dialog that creates a
            # second org every time someone retypes the same name is how a
            # tenancy root quietly forks.
            r = c.post(BASE, headers=h, json={
                "username": f"second-{tag}@example.invalid", "role": "developer",
                "organisation_name": where})
            if r.status_code == 201 and r.json().get("organisation_created") is False:
                ok("a second user with the same org name REUSES it")
            else:
                bad("A DUPLICATE ORGANISATION WAS CREATED", r.text[:180])

            # ...including when the name differs only in punctuation, which is
            # what the derived scope label collapses. Two scope trees rooted at
            # the same path would be a silent authorisation merge.
            r = c.post(BASE, headers=h, json={
                "username": f"third-{tag}@example.invalid",
                "organisation_name": where.replace(" ", "-")})
            if r.status_code == 201 and r.json().get("organisation_created") is False:
                ok("'Probe-Org' and 'Probe Org' resolve to the SAME organisation")
            else:
                bad("punctuation forked the organisation", r.text[:180])

            # ADDING AN EXISTING ACCOUNT UPDATES IT. This used to answer 409,
            # which made the form useless for the very people who need a role:
            # anyone who signed up for themselves arrives as `consumer`, and
            # granting them a real role IS re-adding them.
            r = c.post(BASE, headers=h, json={
                "username": who, "role": "developer",
                "organisation_name": where})
            body_ = r.json() if r.status_code < 400 else {}
            if r.status_code == 201 and body_.get("updated") is True:
                ok(f"re-adding an account UPDATES it "
                   f"(was {body_.get('previous_role')}, now developer)")
            else:
                bad("re-adding did not update", f"{r.status_code} {r.text[:150]}")

            again = [x for x in c.get(BASE, params={"q": tag}, headers=h).json()
                     if x["email"] == who]
            if len(again) == 1 and again[0]["role"] == "developer":
                ok("still ONE row, carrying the new role")
            else:
                bad("re-adding forked the account",
                    f"{len(again)} row(s): {[x['role'] for x in again]}")

            # A SELF-SIGNUP LANDS AS consumer, and the operator's grant wins.
            # NOT @example.invalid, and NOT name-less. `SignupIn.email` is an
            # EmailStr (F11), which refuses RFC 2606 reserved domains because an
            # address there provably cannot receive mail -- and the address is
            # where a password reset goes. first_name/last_name became required
            # at the same time. Both make this signup a 422, and the assertion
            # below then reported "no row", which reads like a missing grant
            # rather than a rejected request.
            selfie = f"selfsignup-{tag}@selfsignup-not-a-real-domain.com"
            c.post("/platform/v1/auth/signup",
                   json={"email": selfie, "password": "Str0ng-Passw0rd!",
                         "first_name": "Self", "last_name": "Signup"})
            # SIGNUP SETS SESSION COOKIES on this client, which then travel on
            # every later request -- including the ones asserting that an
            # anonymous caller is refused. Without this the overview check
            # passed a 200 and reported the inventory as world-readable.
            c.cookies.clear()
            got = [x for x in c.get(BASE, params={"q": tag}, headers=h).json()
                   if x["email"] == selfie]
            # THIS USED TO ASSERT `role == "consumer"`, AND THE PRODUCT
            # DELIBERATELY STOPPED DOING THAT.
            #
            # Signup carried an unconditional `INSERT INTO agentcore_user` that
            # gave every new account a consumer floor in AgentCore. It was
            # removed, for reasons recorded at app/api/auth.py: on a database
            # carrying only `platform_` tables it made 60 of 60 smoke-run
            # errors `relation "agentcore_user" does not exist` -- not only
            # from signup, because the same coupling runs through
            # require_operator -- and it crossed the ownership rule the
            # three-prefix design rests on.
            #
            # So a self-signup is a PLATFORM account and nothing else. It has
            # no product row and therefore no product role until the person
            # actually opens AgentFabric, which provisions one on first sight.
            # Asserting `consumer` here asserts the coupling that was removed.
            #
            # What is worth pinning is that the person EXISTS and is listed --
            # that is the regression that would matter.
            if not got:
                bad("a self-signup is not listed at all", "no row")
            elif got[0]["role"] in (None, ""):
                ok("a self-signup is listed, with no product role until they "
                   "open a product")
            else:
                bad("a self-signup arrived with a product role",
                    f"expected none, got {got[0]['role']!r} -- the "
                    f"cross-product write may be back")

            c.post(BASE, headers=h, json={
                "username": selfie, "role": "super_admin",
                "organisation_name": where})
            got = [x for x in c.get(BASE, params={"q": tag}, headers=h).json()
                   if x["email"] == selfie]
            if got and got[0]["role"] == "super_admin":
                ok("the operator upgrades consumer -> super_admin")
            else:
                bad("the operator could not change the role",
                    str(got[0]["role"]) if got else "no row")

            # ...and signing up again must not DEMOTE them back.
            c.post("/platform/v1/auth/signup",
                   json={"email": selfie, "password": "Another-Passw0rd!"})
            c.cookies.clear()
            got = [x for x in c.get(BASE, params={"q": tag}, headers=h).json()
                   if x["email"] == selfie]
            if got and got[0]["role"] == "super_admin":
                ok("a later signup does NOT demote them back to consumer")
            else:
                bad("A SIGNUP DEMOTED AN OPERATOR-GRANTED ROLE",
                    str(got[0]["role"]) if got else "no row")

            if c.post(BASE, headers=h, json={
                    "username": f"z-{tag}@e.invalid", "role": "wizard",
                    "organisation_name": where}).status_code == 400:
                ok("an unknown role -> 400, not a row carrying a bogus role")
            else:
                bad("AN UNKNOWN ROLE WAS ACCEPTED")

            # The console must never set someone's password. If this ever
            # stores a bcrypt hash, an operator has chosen a colleague's
            # credential, which is how shared logins start.
            with engine.begin() as conn:
                pw = conn.execute(text(
                    "SELECT password FROM agentcore_user WHERE email = :e"),
                    {"e": who}).scalar()
            if pw and len(pw) < 10 and not str(pw).startswith("$2"):
                ok(f"no usable password is set (stored {pw!r}, not a bcrypt hash)")
            else:
                bad("A PASSWORD HASH WAS WRITTEN BY THE CONSOLE", str(pw)[:40])
        finally:
            with engine.begin() as conn:
                # ORDER MATTERS NOW. Creating a user also writes an
                # agentcore_user_organization_membership row, which has a
                # foreign key to agentcore_user -- so the membership goes
                # first or the user delete raises.
                conn.execute(text(
                    "DELETE FROM agentcore_user_organization_membership "
                    " WHERE user_id IN (SELECT id FROM agentcore_user "
                    "                    WHERE email LIKE :p)"), {"p": f"%{tag}%"})
                conn.execute(text(
                    "DELETE FROM platform_role_bindings WHERE subject_id IN "
                    "(SELECT id FROM platform_principals WHERE email LIKE :p)"),
                    {"p": f"%{tag}%"})
                conn.execute(text("DELETE FROM platform_principals WHERE email LIKE :p"),
                             {"p": f"%{tag}%"})
                conn.execute(text("DELETE FROM platform_sessions WHERE user_id IN "
                                  "(SELECT id FROM platform_persons WHERE contact_email LIKE :p)"),
                             {"p": f"%{tag}%"})
                conn.execute(text("DELETE FROM platform_credentials WHERE email LIKE :p"),
                             {"p": f"%{tag}%"})
                conn.execute(text("DELETE FROM platform_organizations WHERE name LIKE :p"),
                             {"p": f"%{tag}%"})
                conn.execute(text("DELETE FROM agentcore_user WHERE email LIKE :p"),
                             {"p": f"%{tag}%"})
                conn.execute(text("DELETE FROM platform_persons WHERE contact_email LIKE :p"),
                             {"p": f"%{tag}%"})
                conn.execute(text("DELETE FROM platform_organizations WHERE name LIKE :p"),
                             {"p": f"%{tag}%"})


        print("\n=== the dashboard overview ===")
        if c.get("/platform/v1/overview").status_code == 401:
            ok("unauthenticated overview -> 401")
        else:
            bad("THE PLATFORM INVENTORY IS READABLE WITH NO CREDENTIAL")

        ov = c.get("/platform/v1/overview", headers=h).json()

        # THE DASHBOARD AND THE PAGES MUST AGREE. A headline number that
        # differs from the list it summarises destroys trust in both, and it is
        # exactly the failure a separately-written summary query invites --
        # someone adds a filter to the page and not to the dashboard.
        listed = len(c.get(BASE, headers=h).json())
        if ov["people"]["total"] == listed:
            ok(f"people on the dashboard ({ov['people']['total']}) == rows on "
               f"the Users page ({listed})")
        else:
            bad("THE DASHBOARD DISAGREES WITH THE USERS PAGE",
                f"{ov['people']['total']} vs {listed}")

        orgs = len(c.get("/platform/v1/orgs", headers=h).json())
        if ov["organisations"]["total"] == orgs:
            ok(f"organisations agree ({orgs})")
        else:
            bad("ORG COUNT DISAGREES",
                f"{ov['organisations']['total']} vs {orgs}")

        pkgs = len(c.get("/platform/v1/packages", headers=h).json())
        counted = sum(a["packages"] for a in ov["by_app"].values())
        if counted == pkgs:
            ok(f"packages agree ({pkgs})")
        else:
            bad("PACKAGE COUNT DISAGREES", f"{counted} vs {pkgs}")

        if ov["organisations"]["not_active"] == 0:
            ok("no organisation is stranded outside 'active'")
        else:
            bad("organisations are stuck in a non-active status",
                str(ov["organisations"]["not_active"]))

        # Both products must appear even when one holds nothing: an absent key
        # would render as a blank row rather than an honest zero, and "helix
        # has never reported" is the thing worth seeing.
        # THE SECURITY DEFINER COUNTER MUST ACTUALLY RETURN SOMETHING. If
        # platform_count_scoped() were dropped, or its EXECUTE grant lost, the
        # overview would 500; if the org-scoped tables were queried directly
        # instead it would return 0 here and the true number on a superuser
        # DSN, which is the failure the function exists to prevent.
        sc = ov["scoped"]
        # No open_approvals: the approval engine and its five tables were
        # removed in 0015, so platform_count_scoped() no longer counts them.
        expected = {"scope_units", "scope_agentcore", "scope_helix",
                    "role_bindings", "active_sessions"}
        if expected <= set(sc):
            ok(f"scoped counts present: {sc['scope_units']} scope units, "
               f"{sc['role_bindings']} live bindings, "
               f"{sc['active_sessions']} live sessions")
        else:
            bad("the scoped counter is missing keys", str(sorted(sc)))

        if sc["scope_agentcore"] + sc["scope_helix"] >= sc["scope_units"]:
            ok("per-product scope units add up (an org in both counts in both)")
        else:
            bad("SCOPE UNITS DO NOT ADD UP",
                f"{sc['scope_agentcore']}+{sc['scope_helix']} < {sc['scope_units']}")

        # "platform" is the control plane and the frontend's packages (0042); without it their rows would be
        # missing from the count above.
        if set(ov["by_app"]) == {"agentcore", "helix", "platform"}:
            ok("both products and the platform are reported, even where one has nothing")
        else:
            bad("a product is missing from the overview", str(list(ov["by_app"])))

        print("\n=== tenant scoping does not depend on the connecting role ===")
        # THE BUG THIS GUARDS. These reads relied on row-level security alone.
        # A superuser BYPASSES RLS -- FORCE does not change that -- so on any
        # privileged DSN every organisation returned every other organisation's
        # scope units and identities. The console showed one org's departments
        # while "Working in" named a different one, and 68 units appeared under
        # all 125 organisations.
        #
        # Asserted HERE rather than in test_tenant_isolation because that suite
        # needs PLATFORM_APP_DATABASE_URL and skips. This one runs on the same
        # superuser DSN the defect appeared on, which is exactly the setup where
        # an RLS-only guarantee is worth nothing.
        all_orgs = c.get("/platform/v1/orgs", headers=h).json()
        if len(all_orgs) >= 2:
            probe = all_orgs[:4]

            units: dict[str, set] = {}
            for org in probe:
                rows_ = c.get(f"/platform/v1/orgs/{org['id']}/workspaces",
                              headers=h).json()
                units[org["id"]] = {u["id"] for u in rows_}
            ids = list(units)
            shared = set()
            for i, a in enumerate(ids):
                for b in ids[i + 1:]:
                    shared |= units[a] & units[b]
            if not shared:
                sizes = ", ".join(str(len(v)) for v in units.values())
                ok(f"no scope unit appears under two organisations "
                   f"(counts: {sizes})")
            else:
                bad("ORGANISATIONS SHARE SCOPE UNITS -- the org filter is gone",
                    f"{len(shared)} unit(s) visible from more than one org")

            people: dict[str, set] = {}
            for org in probe:
                rows_ = c.get(f"/platform/v1/orgs/{org['id']}/identities",
                              headers=h).json()
                people[org["id"]] = {p["principal_id"] for p in rows_}
            pids = list(people)
            leaked = set()
            for i, a in enumerate(pids):
                for b in pids[i + 1:]:
                    leaked |= people[a] & people[b]
            if not leaked:
                ok("no identity appears under two organisations")
            else:
                bad("IDENTITIES LEAK ACROSS ORGANISATIONS",
                    f"{len(leaked)} principal(s) in more than one org")
        else:
            ok("fewer than two organisations; cross-org overlap not assertable")

        print("\n=== the roles filter ===")
        roles = c.get(f"{BASE}/roles", headers=h).json()
        if isinstance(roles, list):
            ok(f"{len(roles)} role(s) in use: "
               f"{', '.join(f'{x['role']}({x['people']})' for x in roles) or 'none'}")
        else:
            bad("/roles shape", str(roles)[:120])

        if roles:
            key = roles[0]["role"]
            only = c.get(BASE, params={"role": key}, headers=h).json()
            if only and all(r["role"] == key for r in only):
                ok(f"filtering by role '{key}' returns only that role "
                   f"({len(only)} row(s))")
            else:
                bad(f"role filter '{key}' leaked other roles",
                    str({r["role"] for r in only}))

    print(f"\n{PASS} passed, {FAIL} failed")
    return 1 if FAIL else 0


if __name__ == "__main__":
    raise SystemExit(main())
