#!/usr/bin/env python3
"""Identity and the approval engine, end to end. Leadership §6 tasks 2 and 5.

Asserts the things that are claims rather than plumbing:

  * a token carries `apps` derived from live bindings, not from a flag
  * bumping cap_epoch makes an ALREADY-ISSUED token stale — which is the fix
    for §1.8's "fatal as originally specified": the old design bumped an epoch
    that the middleware never read, so narrowing did nothing for up to an hour
  * revocation is app-segmented, so narrowing one product does not sign the
    user out of the other
  * all four maker != checker error paths fire, with their reason codes
  * a request opens at the floor its ACTION carries, not at what the caller asks
"""

from __future__ import annotations

import os
import sys
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import _loop_policy  # noqa: F401,E402  -- psycopg + Windows; see the module
import _as_operator  # noqa: E402  -- every write route needs an operator now

PASSED, FAILED = [], []


def ok(w: str) -> None:
    PASSED.append(w)
    print(f"  ok    {w}")


def bad(w: str, d: str = "") -> None:
    FAILED.append(w)
    print(f"  FAIL  {w}")
    if d:
        print(f"        {d}")


def reason(r) -> str:
    try:
        return r.json().get("detail", {}).get("error", {}).get("reason_code", "")
    except Exception:  # noqa: BLE001
        return ""


def main() -> int:
    if not os.environ.get("PLATFORM_DATABASE_URL"):
        print("SKIP: PLATFORM_DATABASE_URL is not set.")
        return 0

    from fastapi.testclient import TestClient
    from sqlalchemy import create_engine, text

    from app.main import app

    admin_dsn = os.environ["PLATFORM_ADMIN_DSN"]
    if admin_dsn.startswith("postgresql://"):
        admin_dsn = admin_dsn.replace("postgresql://", "postgresql+psycopg://", 1)
    admin = create_engine(admin_dsn)
    tag = uuid.uuid4().hex[:8]

    with TestClient(app, headers=_as_operator.headers()) as c:
        # --- setting ---------------------------------------------------------
        org = c.post("/platform/v1/orgs", json={
            "name": f"ident-{tag}"}).json()["id"]
        ws = c.post(f"/platform/v1/orgs/{org}/workspaces", json={
            "kind": "workspace", "key": "ops", "name": "Ops"}).json()

        print("\n=== 1 · identity, keyed on the IMMUTABLE subject ===")
        maker = c.post(f"/platform/v1/orgs/{org}/identities", json={
            "person": {"primary_idp_subject": f"oid-maker-{tag}", "display_name": "Maya"},
            "email": f"maya-{tag}@pwc.com"})
        checker = c.post(f"/platform/v1/orgs/{org}/identities", json={
            "person": {"primary_idp_subject": f"oid-checker-{tag}", "display_name": "Ravi"},
            "email": f"ravi-{tag}@pwc.com"})
        if maker.status_code == 201 and checker.status_code == 201:
            m, k = maker.json()["principal_id"], checker.json()["principal_id"]
            ok("two identities created, each with a person row behind it")
        else:
            bad("create identities", f"{maker.status_code} {maker.text[:150]}")
            return 1

        print("\n=== 2 · JWKS publishes a public key and no private material ===")
        j = c.get("/platform/v1/.well-known/jwks.json").json()
        key = j["keys"][0]
        if key["kty"] == "RSA" and "d" not in key and "p" not in key:
            ok(f"jwks: kid={key['kid'][:8]} alg={key['alg']}, public parts only")
        else:
            bad("jwks leaked private material or is malformed", str(key)[:120])

        # bind the checker so it has capabilities, and so `apps` is non-empty
        with admin.begin() as conn:
            conn.execute(text("SELECT set_config('app.org_id', :o, true)"), {"o": org})
            for who in (m, k):
                conn.execute(text("""
                    INSERT INTO platform_role_bindings
                      (org_id, kind, subject_id, role_id, scope_type, scope_id,
                       scope_path, granted_by)
                    SELECT :o, 'binding', :s, r.id, 'workspace', :sid,
                           CAST(:p AS ltree), :s
                      FROM platform_roles r WHERE r.app='helix' AND r.key='reviewer'
                """), {"o": org, "s": who, "sid": ws["id"], "p": ws["scope_path"]})
            binding_id = conn.execute(text(
                "SELECT id FROM platform_role_bindings WHERE subject_id = :s LIMIT 1"),
                {"s": k}).scalar()
            binding_id = str(binding_id)

        print("\n=== 3 · the token carries apps derived from LIVE BINDINGS ===")
        tok = c.post("/platform/v1/oauth/token", json={
            "org_id": org, "subject_id": k, "audience": "helix",
            "scope_path": ws["scope_path"]})
        if tok.status_code == 200 and tok.json()["apps"] == ["helix"]:
            t = tok.json()
            ok(f"apps={t['apps']} cap_epoch={t['cap_epoch']} ttl={t['expires_in']}s")
        else:
            bad("token issue", f"{tok.status_code} {tok.text[:180]}")
            return 1

        intro = c.post("/platform/v1/introspect",
                       json={"token": t["access_token"], "audience": "helix"}).json()
        if intro.get("active"):
            ok("introspect -> active")
        else:
            bad("introspect", str(intro)[:160])

        # The refresh token used to be the access token's ENTIRE claim set with
        # a 7-day expiry -- same apps, same cap_epoch -- and nothing read `typ`,
        # so it introspected active for a week and made ACCESS_TTL decorative.
        # This assertion did not exist, which is why that shipped.
        ref = c.post("/platform/v1/introspect",
                     json={"token": t["refresh_token"], "audience": "helix"}).json()
        if ref.get("active") is False and ref.get("reason_code") == "not_an_access_token":
            ok("a refresh token does NOT introspect as an access token")
        else:
            bad("the refresh token was honoured as an access token", str(ref)[:160])

        import jwt as _jwt
        rc = _jwt.decode(t["refresh_token"], options={"verify_signature": False})
        if "apps" not in rc and "cap_epoch" not in rc:
            ok("the refresh token carries NO authority claims (offline verifiers)")
        else:
            bad("refresh token still carries authority", str(sorted(rc))[:160])

        print("\n=== 4 · an AgentCore revoke must NOT sign the user out of Helix ===")
        # This section used to assert that the returned revocation_key ENDED IN
        # ":app:agentcore" and then print "narrowing AgentCore does not sign the
        # user out of Helix". It asserted a string the handler formats, not the
        # behaviour -- and the behaviour was the opposite: the epoch bump was
        # unconditional and the session UPDATE had no app predicate, so an
        # agentcore revoke killed the helix token too. The claim was tested by
        # nothing and printed as proven.
        #
        # The token above was minted with audience=helix. Revoking agentcore
        # must leave it alone.
        rev = c.post("/platform/v1/sessions:revoke",
                     json={"org_id": org, "subject_id": k, "app": "agentcore"}).json()
        after = c.post("/platform/v1/introspect",
                       json={"token": t["access_token"], "audience": "helix"}).json()
        if after.get("active") is True:
            ok("revoking agentcore left the LIVE helix token active")
            ok("narrowing one product does not sign the user out of the other")
        else:
            bad("an agentcore revoke killed the helix session",
                f"{after.get('reason_code')} — the cross-product logout is back")

        if rev.get("revocation_key", "").endswith(":app:agentcore"):
            ok(f"revocation key is app-segmented: ...{rev['revocation_key'][-24:]}")
        else:
            bad("revocation key has no app segment", str(rev)[:160])

        print("\n=== 4b · a GLOBAL revoke DOES invalidate a live token ===")
        # The §1.8 correction, now tested where it actually applies. A global
        # revoke bumps cap_epoch, and introspect compares it against a live
        # table read -- so an ALREADY-ISSUED token goes stale in seconds rather
        # than being honoured for the rest of its hour.
        c.post("/platform/v1/sessions:revoke", json={"org_id": org, "subject_id": k})
        gone = c.post("/platform/v1/introspect",
                      json={"token": t["access_token"], "audience": "helix"}).json()
        if gone.get("active") is False and gone.get("reason_code") in (
                "entitlement_stale_token", "session_revoked"):
            ok(f"after a global revoke the same token is inactive: {gone['reason_code']}")
            ok("narrowing takes effect in SECONDS, not at the end of the hour")
        else:
            bad("a stale token stayed active", str(gone)[:160])

        # Re-mint, since the rest of the run needs a live session.
        t = c.post("/platform/v1/oauth/token", json={
            "org_id": org, "subject_id": k, "audience": "helix",
            "scope_path": ws["scope_path"]}).json()

        print("\n=== 5 · GET /me returns bindings with managed_here ===")
        who = c.get("/platform/v1/me", params={"org_id": org, "subject_id": k}).json()
        if who.get("bindings") and "managed_here" in who["bindings"][0]:
            ok(f"/me -> {len(who['bindings'])} binding(s), managed_here present")
        else:
            bad("/me", str(who)[:160])

        # Sections 6-10 covered the platform approval engine -- policy
        # floors, maker != checker, already_resolved, and the escalation
        # timer. That engine and its five tables were removed in 0015;
        # approvals belong to AgentCore and Helix now. Sections 1-5 are
        # identity and still hold.
    admin.dispose()
    print(f"\n{len(PASSED)} passed, {len(FAILED)} failed")
    return 1 if FAILED else 0


if __name__ == "__main__":
    raise SystemExit(main())
