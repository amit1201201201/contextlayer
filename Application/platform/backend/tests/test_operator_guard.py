"""Who may change the shape of the platform. The guard, driven for real.

    PLATFORM_DATABASE_URL=... PLATFORM_ADMIN_DSN=... PYTHONPATH=platform/backend \
      python platform/backend/tests/test_operator_guard.py

Before `app/deps/auth.py` existed, `POST /orgs` created organisations for
anyone who could reach the port and `POST /oauth/token` minted a token for any
`subject_id` with no credential at all -- both under a docstring saying
"Platform operator only".

The assertions here are the negative ones. A test that only checks the
operator CAN create an org passes just as happily with the guard deleted; what
has to be pinned is that everybody else CANNOT, and for the right reason code.

REWRITTEN FOR THE CUTOVER. This used to mint HS256 tokens with a secret shared
with AgentCore. The control plane issues its own RS256 tokens now, so the
forged-token case is a token signed with a DIFFERENT RSA key -- which is the
only thing that distinguishes verifying a signature from decoding a payload.
"""

from __future__ import annotations

import datetime as _dt
import os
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


def bad(m: str, detail: str = "") -> None:
    global FAIL
    FAIL += 1
    print(f"  FAIL  {m}")
    if detail:
        print(f"        {detail}")


def _org_body(prefix: str) -> dict:
    return {"name": f"{prefix}-{uuid.uuid4().hex[:8]}", "tier": "standard"}


def _reason(r) -> str:
    try:
        return r.json().get("detail", {}).get("error", {}).get("reason_code", "")
    except Exception:  # noqa: BLE001
        return ""


def main() -> int:
    available, why = _as_operator.available()
    if not available:
        # Reported, never skipped quietly: a security test that silently does
        # not run is indistinguishable from one that passes.
        print(f"SKIP: {why}")
        return 0

    import jwt
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from fastapi.testclient import TestClient
    from sqlalchemy import create_engine, text

    from app.api.auth import mint
    from app.main import app

    admin = create_engine(_as_operator._admin_dsn(), future=True)
    now = _dt.datetime.now(_dt.timezone.utc)

    # An ordinary signed-in person and a deactivated one, created for this run.
    stamp = uuid.uuid4().hex[:8]
    plain_email = f"guard-plain-{stamp}@example.invalid"
    dead_email = f"guard-inactive-{stamp}@example.invalid"
    ids = {}
    with admin.begin() as conn:
        for label, email, active in (("plain", plain_email, True),
                                     ("dead", dead_email, False)):
            person = conn.execute(text("""
                INSERT INTO platform_persons
                  (primary_idp_subject, display_name, contact_email)
                VALUES (:subject, 'Guard Test', :email_ci) RETURNING id
            """), {"subject": email, "email_ci": email}).scalar()
            conn.execute(text("""
                INSERT INTO platform_credentials
                  (person_id, email, password_hash, is_active)
                VALUES (:p, :e, '!no-login', :a)
            """), {"p": person, "e": email, "a": active})
            ids[label] = person

    print("\n=== the guard ===")
    with TestClient(app) as c:
        r = c.post("/platform/v1/orgs", json=_org_body("anon"))
        if r.status_code == 401 and _reason(r) == "no_credential":
            ok("no credential          -> 401 no_credential")
        else:
            bad("no credential", f"{r.status_code} {r.text[:160]}")

        r = c.post("/platform/v1/orgs", json=_org_body("junk"),
                   headers={"Authorization": "Bearer not-a-token"})
        if r.status_code == 401 and _reason(r) == "invalid_token":
            ok("unparseable token      -> 401 invalid_token")
        else:
            bad("unparseable token", f"{r.status_code} {r.text[:160]}")

        # Signed with a DIFFERENT RSA key. This is the case that separates
        # "verifies a signature" from "decodes a payload", and no amount of
        # correct-looking claims should get past it.
        other = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        forged = jwt.encode(
            {"sub": _as_operator.ensure_operator(), "email": _as_operator.EMAIL,
             "aud": "agentcore", "iss": "platform-control-plane", "typ": "access",
             "exp": now + _dt.timedelta(hours=1)},
            other.private_bytes(serialization.Encoding.PEM,
                                serialization.PrivateFormat.PKCS8,
                                serialization.NoEncryption()),
            algorithm="RS256")
        r = c.post("/platform/v1/orgs", json=_org_body("forged"),
                   headers={"Authorization": f"Bearer {forged}"})
        if r.status_code == 401:
            ok("token signed with another key -> 401")
        else:
            bad("forged signature accepted", f"{r.status_code} {r.text[:160]}")

        # Correct key, wrong issuer. One control plane serves both products;
        # the issuer claim is what stops a token from somewhere else with the
        # same key material being honoured.
        from app.api.identity import keyring
        wrong_iss = jwt.encode(
            {"sub": _as_operator.ensure_operator(), "email": _as_operator.EMAIL,
             "aud": "agentcore", "iss": "somebody-else", "typ": "access",
             "exp": now + _dt.timedelta(hours=1)},
            keyring().pem, algorithm="RS256", headers={"kid": keyring().kid})
        r = c.post("/platform/v1/orgs", json=_org_body("iss"),
                   headers={"Authorization": f"Bearer {wrong_iss}"})
        if r.status_code == 401:
            ok("right key, wrong issuer -> 401")
        else:
            bad("issuer not checked", f"{r.status_code} {r.text[:160]}")

        expired = jwt.encode(
            {"sub": _as_operator.ensure_operator(), "email": _as_operator.EMAIL,
             "aud": "agentcore", "iss": "platform-control-plane", "typ": "access",
             "exp": now - _dt.timedelta(minutes=1)},
            keyring().pem, algorithm="RS256", headers={"kid": keyring().kid})
        r = c.post("/platform/v1/orgs", json=_org_body("expired"),
                   headers={"Authorization": f"Bearer {expired}"})
        if r.status_code == 401:
            ok("expired token          -> 401")
        else:
            bad("expired token accepted", f"{r.status_code} {r.text[:160]}")

        # A refresh token is a credential for GETTING a credential. Both are
        # RS256 and both verify against the same key; only `typ` separates them.
        _access, refresh, _ttl = mint(_as_operator.ensure_operator(),
                                      _as_operator.EMAIL)
        r = c.post("/platform/v1/orgs", json=_org_body("refresh"),
                   headers={"Authorization": f"Bearer {refresh}"})
        if r.status_code == 401 and _reason(r) == "wrong_token_type":
            ok("refresh token          -> 401 wrong_token_type")
        else:
            bad("refresh token accepted", f"{r.status_code} {r.text[:160]}")

        plain_access, _r, _t = mint(ids["plain"], plain_email)
        r = c.post("/platform/v1/orgs", json=_org_body("plain"),
                   headers={"Authorization": f"Bearer {plain_access}"})
        if r.status_code == 403 and _reason(r) == "not_an_operator":
            ok("authenticated ordinary user -> 403 not_an_operator")
        else:
            bad("ordinary user not refused", f"{r.status_code} {r.text[:160]}")

        dead_access, _r, _t = mint(ids["dead"], dead_email)
        r = c.post("/platform/v1/orgs", json=_org_body("dead"),
                   headers={"Authorization": f"Bearer {dead_access}"})
        if r.status_code == 401 and _reason(r) == "inactive_user":
            ok("deactivated account    -> 401 inactive_user")
        else:
            bad("deactivated account", f"{r.status_code} {r.text[:160]}")

        # 401 vs 403 is not cosmetic: 401 means "I do not know who you are",
        # 403 means "I do and you may not". Collapsing them tells a signed-in
        # user to sign in again, for ever.
        r = c.post("/platform/v1/orgs", json=_org_body("real"),
                   headers=_as_operator.headers())
        if r.status_code == 201:
            ok("the operator           -> 201")
        else:
            bad("operator refused", f"{r.status_code} {r.text[:160]}")

        print("\n=== every write route, not just the one ===")
        for path, body in (
                ("/platform/v1/oauth/token",
                 {"org_id": str(uuid.uuid4()), "subject_id": str(uuid.uuid4()),
                  "audience": "agentcore"}),
                (f"/platform/v1/orgs/{uuid.uuid4()}/workspaces",
                 {"kind": "workspace", "key": "k", "name": "n"}),
                (f"/platform/v1/orgs/{uuid.uuid4()}/identities",
                 {"email": "x@y.com", "person": {"primary_idp_subject": "s"}}),
                (f"/platform/v1/orgs/{uuid.uuid4()}/bindings",
                 {"subject_id": str(uuid.uuid4()), "app": "agentcore",
                  "role": "developer", "scope_path": "org.x"}),
        ):
            r = c.post(path, json=body)
            if r.status_code == 401:
                ok(f"unauthenticated {path.split('/')[-1]:12} -> 401")
            else:
                bad(f"unauthenticated {path}", f"{r.status_code} {r.text[:120]}")

    with admin.begin() as conn:
        conn.execute(text("DELETE FROM platform_credentials WHERE person_id = ANY(:i)"),
                     {"i": list(ids.values())})
        conn.execute(text("DELETE FROM platform_persons WHERE id = ANY(:i)"),
                     {"i": list(ids.values())})

    print(f"\n{PASS} passed, {FAIL} failed")
    return 1 if FAIL else 0


if __name__ == "__main__":
    raise SystemExit(main())
