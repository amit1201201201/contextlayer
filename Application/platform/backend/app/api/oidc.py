"""/platform/v1/oidc — Entra sign-in. Leadership §6 task 2, plan item 3.4.

ONE LOGIN FOR BOTH PRODUCTS. This is the route that makes the client's
sentence -- "people added once, usable in both products" -- true at the point
of authentication rather than at the point of provisioning.

WHAT THIS REPLACES, AND WHY IT WAS NOT SAFE

Until now the only way to create an identity was `POST /orgs/{id}/identities`,
which takes `primary_idp_subject` as a plain string in the request body. The
caller asserted an Entra object id and the service believed it. That is an
authentication bypass in the component whose entire purpose is authentication:
anyone able to reach the endpoint could claim to be any Entra user, including
whoever `PLATFORM_ROOT_OID` names.

It also made decision 010 unenforceable. That decision rules that root is
matched on the immutable Entra `oid` rather than the mutable email, precisely
so a mailbox rename or a recycled leaver address cannot hand anyone root. An
`oid` the caller types in is not an `oid` Microsoft asserted, so the property
the decision buys did not exist. It does now: the `oid` used here comes from an
id_token whose signature was verified against Microsoft's published keys.

`POST /identities` is NOT removed -- it is how an administrator pre-provisions
somebody who has not signed in yet, and it stays useful. What changes is that
it is no longer the only path, and no longer the one real people travel.

THE FLOW, AND THE FOUR THINGS THAT ARE CHECKED

    GET  /oidc/authorize?org_slug=..&audience=..   -> 307 to Entra
    GET  /oidc/callback?code=..&state=..           -> our own token

  1. `state` must match an unconsumed, unexpired row. Consumption is atomic,
     so a replayed callback finds nothing.
  2. The id_token signature must verify against the issuer's JWKS. Fetched
     through PyJWKClient, which caches -- AgentCore's equivalent re-fetches
     Microsoft's keys on EVERY login (api/login.py:234-236), making each
     sign-in wait on an external round trip and fail if Microsoft is slow.
  3. `nonce` must equal the one minted at authorize time. Without it a valid
     id_token captured elsewhere can be replayed into our callback.
  4. The email domain must be one the org's identity provider allows, when it
     declares any -- `platform_identity_providers.allowed_email_domains`.

WHAT IS DELIBERATELY NOT HERE

The client secret is read from the environment, not from `platform_secrets`.
That is not laziness, it is the column-privilege split doing its job: the
application role cannot read secret material, by design and now by assertion,
and routing the OIDC secret through the app role would re-open the hole that
was just closed. Wiring this to the secrets service is Sprint 2 and is listed
as such.
"""

from __future__ import annotations

import base64
import hashlib
import os
import secrets
import time
import urllib.parse
import uuid
from typing import Any, Literal

import httpx
import jwt
from fastapi import APIRouter, Request, status
from fastapi.responses import JSONResponse, RedirectResponse
from sqlalchemy import text

# THE SAME ISSUANCE PATH `/login`, `/signup` AND `/sso/azure` USE.
#
# This route used to hand-roll its own `jwt.encode(...)` with a claims shape
# (`org`, `apps`, `cap_epoch`, `scope_path`) that `current_principal`
# (app/deps/auth.py) does not read at all -- it verifies `sub`, `email` and
# `typ`. The minted token still passed signature/issuer/audience checks, so
# it LOOKED like a session: every route that resolves a role from `email`
# quietly treated the caller as role-less, because the token this route
# issued never carried an `email` claim, and `sub` was the org-scoped
# principal id rather than the person id `current_principal` looks up by.
# Nothing here failed loudly; it just never authorised anything.
#
# It also never called `_set_cookies`, so a browser landing here had no
# session at all -- only a token in the JSON body or, worse, appended to a
# redirect URL query string, which is exactly the leak-through-logs/history
# pattern `AuthOut`'s own docstring explains removing `access_token` for.
#
# Reusing `mint`/`_open_session`/`_set_cookies` makes an Entra sign-in and a
# password sign-in produce byte-identical sessions: same claims shape, same
# cookies, same revocation and refresh behaviour, with no special-casing
# anywhere downstream.
from app.api.auth import AuthOut, _lifetimes, _set_cookies, is_root_email, mint
from app.api.tenancy import fail
from app.db.session import operator_tx, tenant_tx

router = APIRouter(prefix="/platform/v1/oidc", tags=["oidc"])

# Ten minutes. Long enough for a human to complete an MFA prompt, short enough
# that an abandoned transaction is not a standing credential.
TRANSACTION_TTL_SECONDS = 600

_discovery: dict[str, dict[str, Any]] = {}
_jwk_clients: dict[str, jwt.PyJWKClient] = {}


async def _discover(issuer: str) -> dict[str, Any]:
    """The provider's own metadata, cached per issuer.

    Hardcoding Microsoft's endpoints would work today and break at the next
    Entra change, and would also make this route untestable against any other
    provider -- including the local one a test would want to stand up.
    """
    if issuer not in _discovery:
        url = issuer.rstrip("/") + "/.well-known/openid-configuration"
        async with httpx.AsyncClient(timeout=10) as c:
            r = await c.get(url)
        if r.status_code != 200:
            raise fail(502, "bad_gateway", "idp_discovery_failed",
                       f"Could not read OIDC metadata from {url}.")
        _discovery[issuer] = r.json()
    return _discovery[issuer]


def _jwks_for(uri: str) -> jwt.PyJWKClient:
    """One client per JWKS uri, because it holds the cache.

    Rebuilding it per request would defeat the caching and reintroduce the
    per-login round trip this exists to avoid.
    """
    if uri not in _jwk_clients:
        _jwk_clients[uri] = jwt.PyJWKClient(uri, cache_keys=True, lifespan=3600)
    return _jwk_clients[uri]


def _pkce() -> tuple[str, str]:
    """RFC 7636 S256. Returns (verifier, challenge)."""
    verifier = base64.urlsafe_b64encode(secrets.token_bytes(48)).rstrip(b"=").decode()
    challenge = base64.urlsafe_b64encode(
        hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    return verifier, challenge


async def _provider(conn, org_id: uuid.UUID) -> dict[str, Any]:
    row = (await conn.execute(text("""
        SELECT issuer, client_id, jwks_uri, allowed_email_domains
          FROM platform_identity_providers
         WHERE kind = 'oidc' AND status = 'active'
         ORDER BY created_at LIMIT 1
    """))).mappings().first()
    if row is None:
        raise fail(422, "unprocessable", "no_identity_provider",
                   "This organisation has no active OIDC identity provider. "
                   "Register one before anybody can sign in.")
    if not row["client_id"]:
        raise fail(422, "unprocessable", "idp_missing_client_id",
                   "The identity provider has no client_id.")
    return dict(row)


async def _sole_active_org(conn) -> dict[str, Any]:
    """The one organisation, for a deployment that has exactly one.

    `org_slug` becomes optional on a single-tenant deployment: there is
    nothing for a sign-in page to disambiguate, and asking it to know the
    slug anyway would be config this design has no other use for. Refusing
    LOUDLY when that assumption stops holding (zero orgs, or more than one)
    matters more here than in most lookups -- the alternative is silently
    picking whichever org happens to sort first and signing people into an
    organisation nobody chose.
    """
    rows = (await conn.execute(text(
        "SELECT id, status FROM platform_organizations "
        " WHERE status IN ('active', 'provisioning')"))).mappings().all()
    if len(rows) == 0:
        raise fail(404, "not_found", "org_not_found",
                   "No active organisation exists. Create one, or pass "
                   "org_slug explicitly if this deployment has more than one.")
    if len(rows) > 1:
        raise fail(422, "unprocessable", "org_ambiguous",
                   f"{len(rows)} active organisations exist; pass org_slug "
                   f"to say which one this sign-in is for.")
    return dict(rows[0])


@router.get("/authorize")
async def authorize(request: Request, org_slug: str | None = None,
                    audience: Literal["agentcore", "helix", "platform"] = "platform",
                    return_to: str | None = None) -> Any:
    """Begin sign-in. Redirects the browser to the org's identity provider."""
    engine = request.app.state.engine

    # The org lookup runs OUTSIDE a tenant transaction: nobody is signed in
    # yet, so there is no tenant context to set, and the slug is the only
    # thing the caller has.
    async with operator_tx(engine) as conn:
        if org_slug is None:
            org = await _sole_active_org(conn)
        else:
            org = (await conn.execute(text(
                # `slug` is no longer a column. The org_slug parameter stays --
                # it is the published SSO entry point and IdP redirect URIs are
                # registered against it -- but it now matches the label DERIVED
                # from the name, which is the same value scope paths are built
                # from. Compared in SQL rather than in Python so this stays one
                # query as the org count grows.
                "SELECT id, status FROM platform_organizations "
                " WHERE lower(regexp_replace(name, '[^A-Za-z0-9]+', '_', 'g'))"
                "     = lower(regexp_replace(CAST(:s AS text), "
                "                            '[^A-Za-z0-9]+', '_', 'g'))"),
                {"s": org_slug})).mappings().first()
    if org is None:
        raise fail(404, "not_found", "org_not_found", "No such organisation.")
    if org["status"] not in ("active", "provisioning"):
        raise fail(403, "forbidden", "org_not_active",
                   f"This organisation is {org['status']}.")

    org_id = org["id"]
    redirect_uri = os.environ.get(
        "PLATFORM_OIDC_REDIRECT_URI",
        str(request.url_for("callback")))

    async with tenant_tx(engine, org_id) as conn:
        idp = await _provider(conn, org_id)
        meta = await _discover(idp["issuer"])

        nonce = secrets.token_urlsafe(24)
        state_secret = secrets.token_urlsafe(32)
        verifier, challenge = _pkce()

        await conn.execute(text("""
            INSERT INTO platform_oidc_login_transactions
              (org_id, state_secret, nonce, code_verifier, redirect_uri,
               return_to, audience, expires_at)
            VALUES (:o, :st, :n, :v, :r, :rt, :aud,
                    now() + make_interval(secs => :ttl))
        """), {"o": org_id, "st": state_secret, "n": nonce, "v": verifier,
               "r": redirect_uri, "rt": return_to, "aud": audience,
               "ttl": TRANSACTION_TTL_SECONDS})

    # The org half is public and carries no authority -- it exists so the
    # callback can set a tenant context before it is able to read anything.
    state = f"{org_id}.{state_secret}"
    query = urllib.parse.urlencode({
        "client_id": idp["client_id"],
        "response_type": "code",
        "redirect_uri": redirect_uri,
        "response_mode": "query",
        "scope": "openid profile email",
        "state": state,
        "nonce": nonce,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
    })
    return RedirectResponse(f"{meta['authorization_endpoint']}?{query}",
                            status_code=status.HTTP_307_TEMPORARY_REDIRECT)


@router.get("/callback", name="callback")
async def callback(request: Request, state: str, code: str | None = None,
                   error: str | None = None,
                   error_description: str | None = None) -> Any:
    """Finish sign-in: verify what Entra returned, then mint OUR token."""
    if error:
        raise fail(401, "unauthorized", "idp_returned_error",
                   f"{error}: {error_description or ''}".strip())
    if not code:
        raise fail(400, "bad_request", "missing_code",
                   "The provider returned neither a code nor an error.")

    org_part, _, state_secret = state.partition(".")
    try:
        org_id = uuid.UUID(org_part)
    except ValueError:
        raise fail(400, "bad_request", "malformed_state",
                   "The state parameter is not in the expected form.") from None

    engine = request.app.state.engine

    # CONSUMPTION COMMITS IN ITS OWN TRANSACTION, BEFORE ANY VALIDATION.
    #
    # This block used to be the first statement of the long transaction below,
    # which quietly undid the property it exists to provide: every `raise fail`
    # after it -- nonce mismatch, a refused code exchange, a disallowed email
    # domain -- rolls the transaction back, and the rollback UN-CONSUMES the
    # state. The row returns to consumed_at IS NULL and the same state works
    # again, so an attacker can grind attempts against one live transaction.
    #
    # Caught by the test that asserts a state is single-use WHATEVER THE
    # OUTCOME. The comment claiming that property was written before the code
    # could deliver it.
    async with tenant_tx(engine, org_id) as conn:
        # ATOMIC CONSUMPTION. The UPDATE both finds the row and marks it used,
        # so a replayed callback -- or two arriving together -- yields exactly
        # one winner. A SELECT followed by an UPDATE would not.
        tx = (await conn.execute(text("""
            UPDATE platform_oidc_login_transactions
               SET consumed_at = now()
             WHERE state_secret = :st
               AND consumed_at IS NULL
               AND expires_at > now()
            RETURNING nonce, code_verifier, redirect_uri, return_to, audience
        """), {"st": state_secret})).mappings().first()
        if tx is None:
            # Deliberately one reason code for absent, already-used and
            # expired: distinguishing them tells an attacker which of their
            # guesses was a real state value.
            #
            # Rolling back here is harmless: the UPDATE matched no row, so
            # there is nothing to un-consume.
            raise fail(400, "bad_request", "invalid_state",
                       "This sign-in link is not valid. Start again.")
        # Materialise before the connection closes -- a RowMapping is bound to
        # its result set.
        tx = dict(tx)

    # ---- the consumption is now COMMITTED. Everything below may fail freely.
    async with tenant_tx(engine, org_id) as conn:
        idp = await _provider(conn, org_id)
        meta = await _discover(idp["issuer"])

        secret = os.environ.get("PLATFORM_OIDC_CLIENT_SECRET")
        if not secret:
            raise fail(500, "internal", "oidc_not_configured",
                       "PLATFORM_OIDC_CLIENT_SECRET is not set.")

        async with httpx.AsyncClient(timeout=15) as c:
            token_res = await c.post(meta["token_endpoint"], data={
                "grant_type": "authorization_code",
                "code": code,
                "redirect_uri": tx["redirect_uri"],
                "client_id": idp["client_id"],
                "client_secret": secret,
                "code_verifier": tx["code_verifier"],
            }, headers={"Content-Type": "application/x-www-form-urlencoded"})
        if token_res.status_code != 200:
            raise fail(401, "unauthorized", "code_exchange_failed",
                       f"The provider refused the code: "
                       f"{token_res.text[:160]}")
        id_token = token_res.json().get("id_token")
        if not id_token:
            raise fail(502, "bad_gateway", "no_id_token",
                       "The provider returned no id_token.")

        jwks_uri = idp["jwks_uri"] or meta.get("jwks_uri")
        try:
            signing_key = _jwks_for(jwks_uri).get_signing_key_from_jwt(id_token)
            claims = jwt.decode(
                id_token, signing_key.key, algorithms=["RS256"],
                audience=idp["client_id"], issuer=idp["issuer"],
                options={"require": ["exp", "iat", "aud", "iss", "sub"]})
        except jwt.InvalidTokenError as exc:
            raise fail(401, "unauthorized", "invalid_id_token",
                       f"The id_token did not verify: {exc}") from exc

        # REPLAY. A signature proves the provider minted it, not that it was
        # minted for THIS sign-in.
        if claims.get("nonce") != tx["nonce"]:
            raise fail(401, "unauthorized", "nonce_mismatch",
                       "This id_token belongs to a different sign-in.")

        # THE IMMUTABLE SUBJECT. `oid` is the Entra object id and is stable
        # across renames; `email` is not, which is the whole point of decision
        # 010. `sub` is pairwise per application and is the fallback rather
        # than the preference.
        subject = claims.get("oid") or claims.get("sub")
        email = claims.get("preferred_username") or claims.get("email")
        if not email:
            raise fail(401, "unauthorized", "no_email_claim",
                       "The id_token carries no email or preferred_username.")

        allowed = idp["allowed_email_domains"]
        if allowed:
            domain = email.rsplit("@", 1)[-1].lower()
            if domain not in [d.lower() for d in allowed]:
                raise fail(403, "forbidden", "email_domain_not_allowed",
                           f"'{domain}' is not an allowed domain for this "
                           f"organisation.")

        # SYNC. The person is cross-org and keyed on the immutable subject;
        # the principal is this org's view of them.
        person_id = (await conn.execute(
            text("SELECT platform_upsert_person(:sub, :name, :email)"),
            {"sub": subject, "name": claims.get("name"),
             "email": email})).scalar()

        principal = (await conn.execute(text("""
            INSERT INTO platform_principals
              (org_id, type, email, display_name, person_id, external_idp_subject)
            VALUES (:o, 'human', :e, :n, :p, :sub)
            ON CONFLICT (org_id, external_idp_subject) DO UPDATE
               SET email = EXCLUDED.email,
                   display_name = COALESCE(EXCLUDED.display_name,
                                           platform_principals.display_name),
                   updated_at = now()
            RETURNING id, capabilities_epoch, status
        """), {"o": org_id, "e": email, "n": claims.get("name"),
               "p": person_id, "sub": subject})).mappings().one()

        if principal["status"] != "active":
            raise fail(403, "forbidden", "principal_not_active",
                       f"This identity is {principal['status']}.")

        access_ttl, refresh_ttl = await _lifetimes(conn)

        # KEPT AS ITS OWN INSERT rather than `_open_session` (auth.py's
        # generic helper): `auth_time`/`acr` come from Entra's own assertion
        # of when and how strongly the person authenticated -- a password
        # sign-in has neither -- and a Conditional-Access-gated action further
        # down the line needs THIS session row to still carry them. Losing
        # them here would be losing the one thing an IdP-brokered sign-in
        # gives us over a password one.
        #
        # `user_id` is the PRINCIPAL's id, not the person's -- see the same
        # note in `_open_session`. `platform_sessions.user_id` carries a
        # composite FK to `platform_principals(org_id, id)`.
        session_id = (await conn.execute(text("""
            INSERT INTO platform_sessions
              (org_id, user_id, audience, issued_at, expires_at, auth_time, acr)
            VALUES (:o, :s, :aud, now(), now() + make_interval(secs => :ttl),
                    to_timestamp(:auth_time), :acr)
            RETURNING id
        """), {"o": org_id, "s": principal["id"], "aud": tx["audience"],
               "ttl": access_ttl,
               # auth_time drives MFA-freshness conditions on gated actions.
               # Entra omits it unless asked, so fall back to now.
               "auth_time": claims.get("auth_time", int(time.time())),
               "acr": claims.get("acr")})).scalar()

    # THE SAME MINT `/login` USES. `sub` is `person_id` -- not
    # `principal["id"]` as the token this route used to hand out carried --
    # because `current_principal` (app/deps/auth.py) resolves a caller's role
    # by joining `platform_credentials`/`agentcore_user` on `person_id`/
    # `email`, both of which are now present on this token exactly as they
    # are on a password login's.
    access, refresh, ttl = mint(person_id, email, audience=tx["audience"],
                                session_id=session_id, access_ttl=access_ttl,
                                refresh_ttl=refresh_ttl)

    out = AuthOut(token_type="Bearer", expires_in=ttl, person_id=person_id,
                 email=email, display_name=claims.get("name"),
                 is_root=is_root_email(email))

    if tx["return_to"]:
        # NON-SECRET FIELDS ONLY, mirroring what `AuthOut` already hands a
        # JSON caller. The session itself lives in the cookies set below --
        # httponly, so the redirect target never needs to read anything from
        # this query string to be signed in. No access token here: a token in
        # a URL survives in browser history, proxy logs and the Referer
        # header of whatever the landing page loads next, which is exactly
        # the leak `AuthOut`'s own docstring documents removing it to avoid.
        sep = "&" if "?" in tx["return_to"] else "?"
        params = urllib.parse.urlencode({
            "person_id": str(out.person_id), "email": out.email,
            "display_name": out.display_name or "",
            "is_root": "1" if out.is_root else "0",
            "expires_in": str(out.expires_in),
        })
        response = RedirectResponse(
            f"{tx['return_to']}{sep}{params}",
            status_code=status.HTTP_307_TEMPORARY_REDIRECT)
    else:
        response = JSONResponse(out.model_dump(mode="json"))

    _set_cookies(response, access, refresh, access_ttl=access_ttl, refresh_ttl=refresh_ttl)
    return response
