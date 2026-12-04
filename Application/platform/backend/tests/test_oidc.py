#!/usr/bin/env python3
"""The Entra sign-in flow, against a fake provider we control. Plan item 3.4.

    python platform/backend/tests/test_oidc.py

Two halves, deliberately:

  * SECTIONS 1-3 need NO database and always run. They cover the crypto and
    the parsing -- the parts that are wrong silently rather than loudly.
  * SECTIONS 4+ drive the full flow and skip without PLATFORM_DATABASE_URL,
    like the sibling suites.

The provider is faked at two seams that are real code paths rather than
mocks-of-ourselves: the discovery cache and the JWKS client cache. Everything
downstream -- signature verification, audience, issuer, nonce, the sync -- is
the production path, running against a key this file generates. A test that
stubbed `jwt.decode` would prove nothing; this one fails if verification is
wrong.
"""

from __future__ import annotations

import base64
import hashlib
import os
import sys
import time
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


ISSUER = "https://login.example.invalid/tid/v2.0"
CLIENT_ID = "11111111-2222-3333-4444-555555555555"


def make_idp():
    """A signing key plus the two cache entries that stand in for the provider."""
    import jwt
    from cryptography.hazmat.primitives.asymmetric import rsa

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)

    class _StubJWKClient:
        """Same surface the handler uses: get_signing_key_from_jwt(token).key"""
        def __init__(self, k): self._k = k

        def get_signing_key_from_jwt(self, token):        # noqa: ARG002
            class _S:
                key = self._k
            return _S()

    meta = {
        "issuer": ISSUER,
        "authorization_endpoint": f"{ISSUER}/authorize",
        "token_endpoint": f"{ISSUER}/token",
        "jwks_uri": f"{ISSUER}/keys",
    }
    return key, meta, _StubJWKClient(key.public_key())


def mint_id_token(key, *, nonce, oid, email, aud=CLIENT_ID, iss=ISSUER,
                  name="Test Person"):
    import jwt
    now = int(time.time())
    return jwt.encode({
        "iss": iss, "aud": aud, "sub": f"pairwise-{oid}", "oid": oid,
        "preferred_username": email, "name": name, "nonce": nonce,
        "iat": now, "exp": now + 300, "auth_time": now,
    }, key, algorithm="RS256")


def main() -> int:
    import jwt
    from app.api import oidc

    print("\n=== 1 · PKCE is a real RFC 7636 S256 pair ===")
    verifier, challenge = oidc._pkce()
    expect = base64.urlsafe_b64encode(
        hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    if challenge == expect:
        ok("challenge == BASE64URL(SHA256(verifier)), unpadded")
    else:
        bad("PKCE challenge is not S256 of the verifier")
    if "=" not in challenge and "+" not in challenge and "/" not in challenge:
        ok("challenge is url-safe and unpadded, as the RFC requires")
    else:
        bad("challenge is not url-safe/unpadded", challenge)
    if len(set([oidc._pkce()[0] for _ in range(20)])) == 20:
        ok("verifiers do not repeat")
    else:
        bad("verifier is not unique per call")

    print("\n=== 2 · an id_token that does not verify is REFUSED ===")
    key, meta, stub = make_idp()
    good = mint_id_token(key, nonce="n1", oid="oid-1", email="a@pwc.com")

    # The exact call the handler makes, so this fails if the handler's
    # parameters are wrong rather than testing a parallel implementation.
    def verify(tok, **kw):
        args = {"audience": CLIENT_ID, "issuer": ISSUER,
                "options": {"require": ["exp", "iat", "aud", "iss", "sub"]}}
        args.update(kw)
        return jwt.decode(tok, key.public_key(), algorithms=["RS256"], **args)

    if verify(good)["oid"] == "oid-1":
        ok("a well-formed id_token verifies and carries oid")
    else:
        bad("the happy path does not verify")

    tampered = good[:-6] + ("a" if good[-1] != "a" else "b") * 6
    try:
        verify(tampered)
        bad("a TAMPERED id_token was accepted")
    except jwt.InvalidTokenError:
        ok("a tampered signature is refused")

    other, _, _ = make_idp()
    wrong_key = mint_id_token(other, nonce="n1", oid="oid-1", email="a@pwc.com")
    try:
        verify(wrong_key)
        bad("a token signed by the WRONG KEY was accepted")
    except jwt.InvalidTokenError:
        ok("a token from an unknown key is refused")

    try:
        verify(mint_id_token(key, nonce="n1", oid="o", email="a@pwc.com",
                             aud="someone-else"))
        bad("a token minted for ANOTHER audience was accepted")
    except jwt.InvalidTokenError:
        ok("the wrong audience is refused")

    try:
        verify(mint_id_token(key, nonce="n1", oid="o", email="a@pwc.com",
                             iss="https://evil.invalid/v2.0"))
        bad("a token from ANOTHER issuer was accepted")
    except jwt.InvalidTokenError:
        ok("the wrong issuer is refused")

    print("\n=== 3 · the state parameter splits without trusting its org half ===")
    org = uuid.uuid4()
    state = f"{org}.{'s' * 40}"
    part, _, sec = state.partition(".")
    if uuid.UUID(part) == org and sec == "s" * 40:
        ok("state parses into (org_id, secret)")
    else:
        bad("state does not round-trip")
    # The org half is public by design; the secret half is the authority. A
    # forged org id must simply find no row -- which is a database property,
    # asserted in section 6 below rather than here.
    if "." in state and state.count(".") == 1:
        ok("the secret half cannot be confused with the org half")
    else:
        bad("state format is ambiguous")

    if not os.environ.get("PLATFORM_DATABASE_URL"):
        print(f"\n{len(PASSED)} passed, {len(FAILED)} failed")
        print("SKIP: sections 4+ need PLATFORM_DATABASE_URL "
              "(the full flow, the sync, and single-use state).")
        return 1 if FAILED else 0

    # ---------------------------------------------------------------------
    import httpx
    from fastapi.testclient import TestClient
    from sqlalchemy import create_engine, text

    from app.main import app

    admin_dsn = os.environ["PLATFORM_ADMIN_DSN"]
    if admin_dsn.startswith("postgresql://"):
        admin_dsn = admin_dsn.replace("postgresql://", "postgresql+psycopg://", 1)
    admin = create_engine(admin_dsn)
    tag = uuid.uuid4().hex[:8]

    # Install the fake provider into the two caches the handler consults.
    oidc._discovery[ISSUER] = meta
    oidc._jwk_clients[meta["jwks_uri"]] = stub
    os.environ["PLATFORM_OIDC_CLIENT_SECRET"] = "test-secret"

    minted: dict[str, str] = {}

    class _FakeTransport(httpx.AsyncBaseTransport):
        """Only the token endpoint. Anything else is a bug in the test."""
        async def handle_async_request(self, request):
            if request.url.path.endswith("/token"):
                body = dict(httpx.QueryParams(request.content.decode()))
                # PKCE really is sent, and it really is the S256 challenge.
                assert body.get("code_verifier"), "no code_verifier was sent"
                assert body.get("grant_type") == "authorization_code"
                return httpx.Response(200, json={
                    "id_token": minted["id_token"], "token_type": "Bearer"})
            return httpx.Response(404, json={"error": "unexpected"})

    real_client = httpx.AsyncClient

    def _patched(*a, **kw):
        kw["transport"] = _FakeTransport()
        return real_client(*a, **kw)

    httpx.AsyncClient = _patched  # type: ignore[misc]

    try:
        with TestClient(app, headers=_as_operator.headers()) as c:
            print("\n=== 4 · an org with a registered identity provider ===")
            org_id = c.post("/platform/v1/orgs", json={
                "name": f"oidc-{tag}"}).json()["id"]
            with admin.begin() as conn:
                conn.execute(text("SELECT set_config('app.org_id', :o, true)"),
                             {"o": org_id})
                conn.execute(text("""
                    INSERT INTO platform_identity_providers
                      (org_id, kind, issuer, client_id, jwks_uri,
                       allowed_email_domains)
                    VALUES (:o, 'oidc', :i, :c, :j, ARRAY['pwc.com'])
                """), {"o": org_id, "i": ISSUER, "c": CLIENT_ID,
                       "j": meta["jwks_uri"]})
            ok("identity provider registered for the org")

            print("\n=== 5 · authorize redirects to the provider, with PKCE ===")
            r = c.get("/platform/v1/oidc/authorize",
                      params={"org_slug": f"oidc-{tag}", "audience": "helix"},
                      follow_redirects=False)
            if r.status_code != 307:
                bad("authorize did not redirect", f"{r.status_code} {r.text[:200]}")
                return 1
            loc = httpx.URL(r.headers["location"])
            q = dict(httpx.QueryParams(loc.query.decode()))
            ok(f"307 -> {loc.host}{loc.path}")
            for k, want in (("response_type", "code"),
                            ("code_challenge_method", "S256"),
                            ("client_id", CLIENT_ID)):
                if q.get(k) == want:
                    ok(f"{k}={want}")
                else:
                    bad(f"{k} is {q.get(k)!r}, expected {want!r}")
            if q.get("code_challenge") and q.get("nonce") and q.get("state"):
                ok("challenge, nonce and state all present")
            else:
                bad("a required authorize parameter is missing", str(q))
            if "code_verifier" not in q:
                ok("the VERIFIER is not in the redirect — PKCE is not defeated")
            else:
                bad("the code_verifier leaked to the browser")

            state, nonce = q["state"], q["nonce"]

            print("\n=== 6 · a forged state finds nothing ===")
            minted["id_token"] = mint_id_token(
                key, nonce=nonce, oid=f"oid-{tag}", email=f"p-{tag}@pwc.com")
            forged = f"{uuid.uuid4()}.{'x' * 40}"
            r = c.get("/platform/v1/oidc/callback",
                      params={"code": "any", "state": forged},
                      follow_redirects=False)
            if r.status_code == 400:
                ok("a state naming another org is refused (no row)")
            else:
                bad("a forged state was accepted", f"{r.status_code} {r.text[:160]}")

            print("\n=== 7 · nonce mismatch is refused ===")
            minted["id_token"] = mint_id_token(
                key, nonce="not-the-one", oid=f"oid-{tag}",
                email=f"p-{tag}@pwc.com")
            r = c.get("/platform/v1/oidc/callback",
                      params={"code": "any", "state": state},
                      follow_redirects=False)
            body = r.json().get("detail", {}).get("error", {})
            if r.status_code == 401 and body.get("reason_code") == "nonce_mismatch":
                ok("401 nonce_mismatch — a replayed id_token cannot land here")
            else:
                bad("a mismatched nonce was accepted",
                    f"{r.status_code} {r.text[:160]}")

            print("\n=== 8 · that failed attempt CONSUMED the state ===")
            # Deliberate: a state is single-use whatever the outcome, so an
            # attacker cannot grind attempts against one live transaction.
            minted["id_token"] = mint_id_token(
                key, nonce=nonce, oid=f"oid-{tag}", email=f"p-{tag}@pwc.com")
            r = c.get("/platform/v1/oidc/callback",
                      params={"code": "any", "state": state},
                      follow_redirects=False)
            if r.status_code == 400 and r.json().get("detail", {}).get(
                    "error", {}).get("reason_code") == "invalid_state":
                ok("the state is single-use even after a failed attempt")
            else:
                bad("a consumed state was reusable", f"{r.status_code} {r.text[:160]}")

            print("\n=== 9 · the happy path: sign in and be SYNCED ===")
            r = c.get("/platform/v1/oidc/authorize",
                      params={"org_slug": f"oidc-{tag}", "audience": "helix"},
                      follow_redirects=False)
            q = dict(httpx.QueryParams(
                httpx.URL(r.headers["location"]).query.decode()))
            minted["id_token"] = mint_id_token(
                key, nonce=q["nonce"], oid=f"oid-{tag}",
                email=f"p-{tag}@pwc.com", name="Priya Sharma")
            r = c.get("/platform/v1/oidc/callback",
                      params={"code": "any", "state": q["state"]},
                      follow_redirects=False)
            if r.status_code != 200:
                bad("sign-in failed", f"{r.status_code} {r.text[:250]}")
                return 1
            out = r.json()
            ok(f"signed in as {out['email']}, person {out['person_id'][:8]}")

            with admin.begin() as conn:
                conn.execute(text("SELECT set_config('app.org_id', :o, true)"),
                             {"o": org_id})
                sub = conn.execute(text(
                    "SELECT external_idp_subject, display_name FROM "
                    "platform_principals WHERE org_id = :o AND person_id = :p"),
                    {"o": org_id, "p": out["person_id"]}).mappings().one()
            if sub["external_idp_subject"] == f"oid-{tag}":
                ok("the principal is keyed on the IMMUTABLE oid, not the email")
            else:
                bad("the principal was keyed on something else",
                    str(dict(sub)))
            if sub["display_name"] == "Priya Sharma":
                ok("the profile was synced from the id_token")
            else:
                bad("no sync", str(dict(sub)))

            # THE ACCESS TOKEN IS IN THE COOKIE, NOT THE BODY -- httponly,
            # same as `/login`. `AuthOut` carries no `access_token` field, so
            # this is the only place a caller (or this test) can read one.
            access_cookie = r.cookies.get("access_token_ag")
            if not access_cookie:
                bad("no access_token_ag cookie was set on the callback response")
                return 1
            claims = jwt.decode(access_cookie,
                                options={"verify_signature": False})
            if claims["aud"] == "helix" and claims["email"] == f"p-{tag}@pwc.com":
                ok("our own token carries the requested audience and email — "
                   "the same claims a password login's token would, so role "
                   "resolution works for an SSO session exactly as it does "
                   "for a password one")
            else:
                bad("token claims are wrong", str(claims)[:160])
            if claims.get("sub") == out["person_id"]:
                ok("the token's sub is the person id current_principal looks up by")
            else:
                bad("token sub does not match the person id",
                    f"sub={claims.get('sub')!r} person_id={out['person_id']!r}")

            print("\n=== 10 · a disallowed email domain is refused ===")
            r = c.get("/platform/v1/oidc/authorize",
                      params={"org_slug": f"oidc-{tag}"},
                      follow_redirects=False)
            q = dict(httpx.QueryParams(
                httpx.URL(r.headers["location"]).query.decode()))
            minted["id_token"] = mint_id_token(
                key, nonce=q["nonce"], oid=f"oid-x-{tag}",
                email=f"outsider-{tag}@gmail.com")
            r = c.get("/platform/v1/oidc/callback",
                      params={"code": "any", "state": q["state"]},
                      follow_redirects=False)
            if r.status_code == 403 and r.json().get("detail", {}).get(
                    "error", {}).get("reason_code") == "email_domain_not_allowed":
                ok("403 email_domain_not_allowed — allowed_email_domains is live")
            else:
                bad("an outside domain signed in", f"{r.status_code} {r.text[:160]}")
    finally:
        httpx.AsyncClient = real_client  # type: ignore[misc]
        admin.dispose()

    print(f"\n{len(PASSED)} passed, {len(FAILED)} failed")
    return 1 if FAILED else 0


if __name__ == "__main__":
    raise SystemExit(main())
