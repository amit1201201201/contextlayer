"""/platform/v1/auth — the control plane is where you sign in.

This is the move the whole programme points at. Identity used to live in
AgentCore: `POST /api/login`, `POST /api/signup` and the Azure SSO handler all
sat in `agentcore/api/login.py`, signing HS256 with AgentCore's SECRET_KEY. So
Context Helix, when it arrives, would either have grown a second login or
called AgentCore to authenticate its users -- and "one identity, one role
binding" would have been a diagram rather than a fact.

Now: one signup, one login, one SSO, one issuer. Both products verify the same
RS256 token against the same JWKS.

WHAT DID NOT MOVE, AND WHY. Authorisation. AgentCore keeps `agentcore_user.role`
and its permission matrix; the control plane keeps role bindings. This module
answers "is this who they say they are" and nothing else. Moving authentication
and authorisation in one change would mean cutting over the login path and the
permission model of a live product simultaneously, and there would be no way to
tell which half broke.

THE TOKEN IS THE SAME SHAPE `/oauth/token` ALREADY MINTS -- RS256, kid in the
header, `iss`, `aud`, `sid`, `exp` -- because products verify with the JWKS and
must not need to know which endpoint minted it.
"""
from __future__ import annotations

import logging
import secrets
import os
import time
import uuid
from typing import Any, Literal

import jwt
from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from pydantic import EmailStr, BaseModel, Field
from sqlalchemy import text

from app import redis_support
from app.api.identity import ACCESS_TTL_SECONDS, REFRESH_TTL_SECONDS, keyring
from app.api.tenancy import fail, _engine, require_service_or_operator
from app.db.session import operator_tx
from app.deps.auth import ACCESS_COOKIE, current_principal

router = APIRouter(prefix="/platform/v1/auth", tags=["auth"])

REFRESH_COOKIE = "refresh_token_ag"
ISSUER = "platform-control-plane"

# Cookie names are AgentCore's, deliberately. The browser talks to ONE origin
# (the dev proxy, one nginx in a deployment) and both services read the same
# jar, so renaming them here would simply log everybody out for no gain and
# leave AgentCore's own reader looking for a cookie nobody sets.


# --------------------------------------------------------------------------
#  Password hashing
# --------------------------------------------------------------------------
def _hasher():
    """passlib bcrypt, the same scheme AgentCore's own hashes use.

    Same scheme matters: this service must be able to verify a hash that
    AgentCore wrote, or every existing account is locked out at cutover with
    no way back except a password reset for each one.
    """
    from passlib.context import CryptContext
    return CryptContext(schemes=["bcrypt"], deprecated="auto")


def hash_password(raw: str) -> str:
    return _hasher().hash(raw)


def verify_password(raw: str, stored: str) -> bool:
    try:
        return _hasher().verify(raw, stored)
    except Exception:  # noqa: BLE001
        # An unparseable hash -- a placeholder, a truncated column, a scheme
        # this build does not carry -- is a failed login, not a 500. It must
        # never be a SUCCESSFUL one.
        return False


# --------------------------------------------------------------------------
#  Models
# --------------------------------------------------------------------------
#: Passwords that a length check happily accepts and an attacker tries first.
#: DELIBERATELY SMALL AND OFFLINE. A real breach-list check means asking
#: haveibeenpwned per sign-up, which is a network call on the registration path
#: and a dependency on somebody else's uptime -- worth doing, but it is an
#: integration with a failure mode to design, not a line in a validator. This
#: closes the embarrassing cases now without pretending to be that.
_OBVIOUS_PASSWORDS = frozenset({
    "password", "password1", "password123", "passw0rd", "p@ssword",
    "12345678", "123456789", "1234567890", "qwertyui", "qwerty123",
    "letmein1", "welcome1", "iloveyou", "admin123", "administrator",
    "changeme", "secret123", "abc12345", "trustno1", "sunshine",
    "football", "baseball", "superman", "starwars", "monkey123",
})


def _reject_weak_password(password: str, email: str) -> None:
    """Raise 422 if this password is weak in a way length cannot see -- F11.

    The rule was 8-200 characters and nothing else, so `password` and `12345678`
    were both accepted. Length is a poor proxy on its own: it treats the most
    guessed strings in the world as equal to a random passphrase of the same
    size.

    NOT A COMPLEXITY RULE. No "one uppercase, one digit, one symbol" -- that
    reliably produces `Password1!`, which is on every list, and pushes people
    towards writing it down. What is refused here is the small set of strings
    that are tried FIRST, and reuse of the address itself.
    """
    lowered = password.strip().lower()
    if lowered in _OBVIOUS_PASSWORDS:
        raise HTTPException(
            status_code=422,
            detail=("That password is one of the most commonly used, so it is "
                    "among the first an attacker tries. Please choose another."))

    local = (email or "").split("@", 1)[0].strip().lower()
    # 3 characters, or "a@..." makes every password containing an "a" illegal.
    if len(local) >= 3 and local in lowered:
        raise HTTPException(
            status_code=422,
            detail=("Your password cannot contain your email address. Anyone "
                    "guessing at your account already knows it."))

    if len(set(password)) < 4:
        raise HTTPException(
            status_code=422,
            detail=("That password repeats too few distinct characters to be "
                    "hard to guess, whatever its length."))


class SignupIn(BaseModel):
    # EmailStr, NOT a length check. This was `min_length=3` on a plain string,
    # which the comment beside it called validation: "a@b" passed, and so did
    # "not an email at all" at four characters. An address nobody can receive
    # mail at is not merely untidy -- it is the address a password reset is
    # sent to.
    email: EmailStr
    password: str = Field(min_length=8, max_length=200)

    # BOTH REQUIRED, AND KEPT APART. Sign-up used to take one optional
    # "Full name" -- so a person could arrive with no name at all, and a name
    # that did arrive could only be split later by guessing where the family
    # name starts. `min_length=1` after the form trims means an empty box is a
    # 422 rather than a person called " ".
    first_name: str = Field(min_length=1, max_length=100)
    last_name: str = Field(min_length=1, max_length=100)

    # DERIVED, NOT SUPPLIED. Everything that only wants something to print --
    # the console list, the account menu, the CSV export -- reads
    # `display_name`, and it keeps working because signup still writes it. It
    # is no longer something a caller can set independently of the two parts,
    # which is what let the three disagree.
    @property
    def display_name(self) -> str:
        return f"{self.first_name.strip()} {self.last_name.strip()}".strip()


class LoginIn(BaseModel):
    email: str
    password: str


class AuthOut(BaseModel):
    # `refresh_token` USED TO BE HERE, AND NOTHING COULD USE IT -- F14.
    #
    # It is the LONG-lived half: the access token expires in minutes, this one
    # lasts a week. It was returned in the body of signup, login, refresh and
    # sso/azure, which means it reached anything that logs responses, any proxy
    # that buffers them, and any script on the page -- while the same value was
    # already being set as an HttpOnly cookie that script cannot read.
    #
    # And no client ever sent it back. `POST /refresh` reads the token from the
    # cookie, deliberately and by documented design, so the copy in the body was
    # write-only: stored by two front ends and presented to nobody. Removing it
    # from the model removes it from every one of those responses -- the
    # response_model filters it -- while the cookie the endpoint actually reads
    # is untouched.
    #
    # `access_token` IS GONE TOO NOW -- the rest of F14.
    #
    # The note here used to say it had to stay because "AgentFabric still reads
    # it and sends it as a bearer". That was not true, and the evidence is in
    # AgentFabric's own code: `customGetAccessToken()` reads the token from the
    # `access_token_ag` COOKIE, which this module sets `httponly=True`. Script
    # cannot read an HttpOnly cookie, so that helper returns null on every call
    # and the `Authorization: Bearer` line it guards has never once executed.
    #
    # Requests authenticate because the axios client sets `withCredentials`,
    # and the browser attaches the HttpOnly cookie unasked. AgentFabric was
    # already on the cookie; the body copy was write-only -- stored into a
    # Zustand field and a JS cookie write that a browser refuses.
    #
    # Verified in a browser before removing: `document.cookie` lists only
    # `ag_session_exp`, never `access_token_ag`.
    #
    # So this was the same defect the `refresh_token` note above describes,
    # one field along: the short-lived half was still being published to
    # anything that logs a response body, while the value that actually
    # authorises the request sat in a cookie script cannot touch.
    token_type: str = "Bearer"
    expires_in: int
    person_id: uuid.UUID
    email: str
    display_name: str | None = None
    is_root: bool


# --------------------------------------------------------------------------
#  Helpers
# --------------------------------------------------------------------------
def _normalise(email: str) -> str:
    return (email or "").strip().lower()


def configured_root_email() -> str:
    """The one address that owns the platform. "" when unset.

    Returns "" rather than None so that `email == root` is False for everyone
    when it is not configured: unconfigured must never mean "everybody is
    root". The same rule, and the same failure mode, as AgentCore's
    _configured_root_email -- which is where it lived before identity moved.
    """
    # PLATFORM_ROOT_EMAIL AND NOTHING ELSE.
    #
    # This used to fall back to AGENTCORE_PLATFORM_ROOT_EMAIL, from the window
    # when AgentCore was still the issuer. That fallback is what allowed two
    # declarations of the same fact to exist, and two values kept equal by hand
    # eventually differ -- the symptom being root in one product and consumer
    # in the other, with nothing on either screen saying why.
    #
    # There is one root for the whole platform, it is declared here, and it
    # reaches the products in the token (see `mint`), never in their own
    # environment.
    value = os.environ.get("PLATFORM_ROOT_EMAIL") or ""
    return value.strip().lower()


async def _every_org_deleted(conn, person_id) -> bool:
    """True when the person belongs to organisations and every one of them is deleted (deletion plan U3): they
    cannot sign in or refresh until root restores one. Somebody in no organisation yet is not refused here."""
    row = (await conn.execute(text("""
        SELECT count(*) AS orgs,
               count(*) FILTER (WHERE COALESCE(o.status, 'active') IN ('active', 'provisioning')) AS live
          FROM platform_principals pr JOIN platform_organizations o ON o.id = pr.org_id
         WHERE pr.person_id = :p AND pr.deprovisioned_at IS NULL"""), {"p": person_id})).mappings().one()
    return row["orgs"] > 0 and row["live"] == 0


def is_root_email(email: str) -> bool:
    root = configured_root_email()
    return bool(root) and _normalise(email) == root


def mint(person_id: uuid.UUID | str, email: str, *,
         audience: str = "agentcore",
         session_id: uuid.UUID | str | None = None,
         access_ttl: int | None = None,
         refresh_ttl: int | None = None) -> tuple[str, str, int]:
    """An access token and a refresh token, RS256, kid in the header.

    The refresh token carries NO authority -- no `apps`, no `cap_epoch`, only
    enough to identify the session it can renew. `/oauth/token` learned that
    the hard way: it used to mint `{**claims, "typ": "refresh"}`, a token that
    introspected as fully authorised for seven days while the ten-minute access
    token it shadowed expired on schedule.
    """
    # The module constants are the FALLBACK, not the answer. The operator
    # console edits platform_timeout_settings and this is where that has to
    # land --
    # otherwise the page saves a number nothing reads, which looks identical
    # to working.
    access_ttl = access_ttl or ACCESS_TTL_SECONDS
    refresh_ttl = refresh_ttl or REFRESH_TTL_SECONDS
    now = int(time.time())
    kr = keyring()
    sid = str(session_id or uuid.uuid4())
    # `is_root` TRAVELS WITH THE TOKEN, so no product needs its own copy.
    #
    # There is one platform operator, declared once in PLATFORM_ROOT_EMAIL.
    # Products used to answer "is this person root?" from their own environment
    # variable, which made the same fact configurable in three places and true
    # in whichever the deployment happened to set.
    #
    # Safe to trust because it is inside the RS256 signature: a client can read
    # this claim but cannot change it without the private key. It is also the
    # only place the products need to look, which is the point.
    #
    # It is a SNAPSHOT, deliberately. Change PLATFORM_ROOT_EMAIL and tokens
    # already issued keep the old answer until they expire -- at most one
    # access TTL, and the refresh that follows carries the new one. Re-reading
    # the environment per request would mean a control-plane round trip on
    # every authenticated call in both products, which is exactly what offline
    # verification exists to avoid.
    access = jwt.encode(
        {"sub": str(person_id), "email": email, "aud": audience, "iss": ISSUER,
         "sid": sid, "typ": "access", "iat": now,
         "is_root": is_root_email(email),
         "exp": now + access_ttl},
        kr.pem, algorithm="RS256", headers={"kid": kr.kid})
    refresh = jwt.encode(
        # `jti` IS WHAT MAKES ROTATION DETECTABLE.
        #
        # Without a unique id per refresh token there is nothing to mark as
        # spent, so `refresh` could mint a new pair forever from the same old
        # token and a stolen copy would replay alongside the victim's with
        # nothing to distinguish them. With it, the second use of one id is a
        # provable replay -- see `redis_support.consume_refresh`.
        {"sub": str(person_id), "aud": audience, "iss": ISSUER, "sid": sid,
         "typ": "refresh", "iat": now, "jti": str(uuid.uuid4()),
         "exp": now + refresh_ttl},
        kr.pem, algorithm="RS256", headers={"kid": kr.kid})
    return access, refresh, access_ttl


# Readable by design, and holding nothing worth stealing: the unix time the
# access token stops working. AgentCore's SPA needs it to know a session
# exists and when to refresh; the token itself stays HttpOnly.
SESSION_MARKER_COOKIE = "ag_session_exp"


logger = logging.getLogger(__name__)

_insecure_cookie_warned = False


def _warn_insecure_cookies_once() -> None:
    """Say it once, at ERROR, not once per sign-in.

    Per-request would bury it; never would make PLATFORM_COOKIE_SECURE=false
    indistinguishable from the old silent default, which is what F10 was.
    """
    global _insecure_cookie_warned
    if _insecure_cookie_warned:
        return
    _insecure_cookie_warned = True
    logger.error(
        "PLATFORM_COOKIE_SECURE=false -- session cookies will be sent over "
        "plaintext HTTP and are interceptable on the wire. This is correct "
        "ONLY for local development; any deployment reachable by anyone else "
        "must remove the override.")


def _set_cookies(response: Response, access: str, refresh: str, *,
                 access_ttl: int | None = None,
                 refresh_ttl: int | None = None) -> None:
    # SECURE BY DEFAULT (F10). This read `"false"` as its default, so a
    # deployment that configured nothing sent session cookies over plaintext
    # HTTP -- the insecure state was the one you got by doing nothing, which is
    # the same shape of defect as a permissive CORS default: nobody chooses it,
    # everybody inherits it.
    #
    # Turning it OFF is now the deliberate act, and it says so out loud once per
    # process. Local HTTP development is the only honest reason, and it does not
    # need the opt-out on most machines: browsers treat http://localhost and
    # http://127.0.0.1 as secure contexts, so Secure cookies are accepted there.
    secure = os.environ.get("PLATFORM_COOKIE_SECURE", "true").lower() == "true"
    same_site = os.environ.get("PLATFORM_COOKIE_SAMESITE", "lax")
    domain = os.environ.get("PLATFORM_COOKIE_DOMAIN") or None

    # SameSite=None WITHOUT Secure IS NOT A WEAKER COOKIE, IT IS NO COOKIE.
    # Every current browser rejects that combination outright, so the two
    # settings being independent env vars meant one plausible misconfiguration
    # -- relaxing SameSite for a cross-site embed while leaving Secure off --
    # silently broke sign-in entirely rather than weakening it. Refusing to
    # emit the combination turns a mystery into a log line.
    if same_site.lower() == "none" and not secure:
        logger.error(
            "PLATFORM_COOKIE_SAMESITE=none requires PLATFORM_COOKIE_SECURE=true; "
            "browsers reject that pair and nobody would be able to sign in. "
            "Forcing secure=true for this response.")
        secure = True

    if not secure:
        _warn_insecure_cookies_once()
    # httponly on both: the SPA never needs to READ these, it needs the browser
    # to SEND them. A token JavaScript can read is a token an injected script
    # can exfiltrate.
    response.set_cookie(ACCESS_COOKIE, access, httponly=True, samesite=same_site,
                        secure=secure, max_age=access_ttl or ACCESS_TTL_SECONDS, domain=domain,
                        path="/")
    response.set_cookie(REFRESH_COOKIE, refresh, httponly=True, samesite=same_site,
                        secure=secure, max_age=refresh_ttl or REFRESH_TTL_SECONDS, domain=domain,
                        path="/")

    # A READABLE MARKER, CARRYING NO SECRET.
    #
    # The comment above is right about the console and wrong about AgentCore's
    # SPA, which reads the cookie in JavaScript to decide whether anyone is
    # signed in (stores/authStore.ts: `isAuthenticated: !!cookies.get(...)`)
    # and to schedule its own refresh from the token's `exp`. HttpOnly makes
    # the cookie invisible to that code, so every API call succeeded -- the
    # browser attaches the cookie itself -- while the app concluded it was
    # logged out and bounced back to the shell. A redirect loop with a working
    # session behind it.
    #
    # The answer is NOT to drop httponly from the token. This publishes the one
    # fact the SPA actually needs -- WHEN THE SESSION EXPIRES -- as a value that
    # is useless to steal: an integer already inside a token the holder has. The
    # credential itself stays unreadable to script.
    expires_at = int(time.time()) + (access_ttl or ACCESS_TTL_SECONDS)
    response.set_cookie(SESSION_MARKER_COOKIE, str(expires_at), httponly=False,
                        samesite=same_site, secure=secure,
                        max_age=refresh_ttl or REFRESH_TTL_SECONDS,
                        domain=domain, path="/")


async def _lifetimes(conn) -> tuple[int, int]:
    """(access, refresh) in seconds, from platform_timeout_settings.

    Read on EVERY mint rather than cached at import, because the operator
    console can change them at any moment and a cached lifetime means the page
    reports a value the issuer is not using. It is one indexed lookup on a
    four-row table, on a path that already does bcrypt.

    Falls back to the module constants when the row or the table is missing,
    so a database that predates 0003 still issues tokens: failing closed here
    would lock everybody out over a cosmetic setting.
    """
    from app.api.settings import effective

    return (await effective(conn, "session_timeout", ACCESS_TTL_SECONDS),
            await effective(conn, "refresh_timeout", REFRESH_TTL_SECONDS))


async def _revocation_ttl(conn) -> int:
    """How long a revocation record is kept, from the operator console.

    THIS IS WHAT `redis_ttl` NOW DOES. The Platform Configurations page has
    always offered it, and its own description admitted the truth -- "Advisory
    until a cache reads it" -- because nothing read it. It is read here.

    FLOORED AT THE REFRESH LIFETIME, and the floor is the whole reason this is
    a function rather than one call to `effective`. A revocation has to outlive
    the longest-lived credential it cancels; set `redis_ttl` to 60 seconds
    without this clamp and every sign-out would quietly stop applying a minute
    later, while the seven-day refresh token it was meant to kill carried on
    working. The setting can therefore make revocations last LONGER than
    strictly needed -- harmless -- and cannot make them expire early.

    Both values come from the same table the token issuer reads on every mint,
    so the page cannot report one number while the issuer uses another.
    """
    from app.api.settings import effective

    configured = await effective(conn, "redis_ttl", 3600)
    refresh_ttl = await effective(conn, "refresh_timeout", REFRESH_TTL_SECONDS)
    return max(configured, refresh_ttl)


async def _open_session(conn, person_id, audience: str) -> uuid.UUID | None:
    """A row in platform_sessions, so revocation has something to revoke.

    platform_sessions is tenant-scoped and a person signing in may belong to no
    organisation yet, which is every first user. When there is no org there is
    no session row -- the token still works, it simply cannot be revoked
    individually until the person is placed in an org. Recorded here rather
    than hidden because it is a real limitation.
    """
    # THE PRINCIPAL'S ID, NOT THE PERSON'S.
    #
    # `platform_sessions.user_id` carries a composite foreign key
    # `(org_id, user_id) -> platform_principals(org_id, id)`, so it wants the
    # PRINCIPAL -- the person *in this organisation* -- and this query used to
    # select only `org_id` and then insert `person_id`. A person and their
    # principal are different rows with different ids, so the insert violated
    # the FK and `POST /auth/login` answered 500.
    #
    # IT HID BEHIND THE EARLY RETURN BELOW. Every account in testing was an
    # orphan -- signed up, never placed in an organisation -- so `org_id` came
    # back NULL and this function returned before reaching the INSERT. The
    # defect was therefore invisible for exactly as long as nobody was properly
    # onboarded, and fired the moment somebody was: login broke for the users
    # who had been set up correctly and kept working for the ones who had not.
    # Found 2026-08-13 by placing a person in an organisation.
    row = (await conn.execute(text("""
        SELECT id, org_id FROM platform_principals
         WHERE person_id = :p AND deprovisioned_at IS NULL
         ORDER BY created_at LIMIT 1
    """), {"p": person_id})).first()
    if row is None:
        # No organisation yet, which is every first user. The token still
        # works; it simply cannot be revoked individually until the person is
        # placed somewhere. Recorded rather than hidden -- it is a real limit.
        return None
    principal_id, org_id = row
    return (await conn.execute(text("""
        INSERT INTO platform_sessions
          (org_id, user_id, audience, issued_at, expires_at, auth_time)
        VALUES (:o, :s, :aud, now(), now() + make_interval(secs => :ttl), now())
        RETURNING id
    """), {"o": org_id, "s": principal_id, "aud": audience,
           "ttl": ACCESS_TTL_SECONDS})).scalar()


async def _adopt_agentcore_account(conn, email: str, password: str):
    """First sign-in of a pre-existing AgentCore account, moved across.

    Returns the same row shape `login` reads, or None when there is nothing to
    adopt. The password is verified against AGENTCORE's stored hash before
    anything is written: without that check this would mint a platform
    credential for any address that happens to exist in agentcore_user, which
    is an account takeover with extra steps.

    Both sides hash with bcrypt at cost 12 ($2b$12$), so the hash is carried
    across verbatim and nobody has to change their password.
    """
    existing = (await conn.execute(text("""
        SELECT id, password, is_active, display_name, username
          FROM agentcore_user
         WHERE lower(email) = :e OR lower(username) = :e
    """), {"e": email})).mappings().first()
    if existing is None or not verify_password(password, existing["password"] or ""):
        return None

    person_id = (await conn.execute(text("""
        SELECT id FROM platform_persons
         WHERE contact_email = :email_ci OR primary_idp_subject = :subject
    """), {"email_ci": email, "subject": email})).scalar()
    if person_id is None:
        person_id = (await conn.execute(text("""
            INSERT INTO platform_persons
              (primary_idp_subject, display_name, contact_email)
            VALUES (:subject, :n, :email_ci) RETURNING id
        """), {"subject": email, "email_ci": email,
               "n": existing["display_name"]})).scalar()

    cred_id = (await conn.execute(text("""
        INSERT INTO platform_credentials (person_id, email, password_hash, is_active)
        VALUES (:p, :e, :h, :a)
        ON CONFLICT (person_id) DO UPDATE SET password_hash = EXCLUDED.password_hash
        RETURNING id
    """), {"p": person_id, "e": email, "h": existing["password"],
           "a": bool(existing["is_active"])})).scalar()

    return {"id": cred_id, "person_id": person_id,
            "password_hash": existing["password"],
            "is_active": bool(existing["is_active"]),
            "display_name": existing["display_name"]}


# --------------------------------------------------------------------------
#  Signup
# --------------------------------------------------------------------------
async def _self_join_org(conn, person_id, email: str, display_name: str | None) -> None:
    """Place a new signup in an organisation that has opened itself to their domain.

    WHY THIS EXISTS. Signup creates a PERSON and nothing else, deliberately.
    AgentCore tolerates that -- `agentcore_user.org_id` is nullable and its row
    grants nothing -- but Helix cannot: a Helix role IS a role binding,
    `org_id` is NOT NULL, RLS is `org_id = app_current_org()`, and
    `/me/orgs?product=helix` filters on the bindings join. So a person with no
    organisation has no Helix identity to resolve and the product refuses them.

    Making the organisation optional was measured and rejected: 577 uses of
    `.org_id` and 200 routes behind `get_scoped` all assume a tenant.

    So the person needs an organisation, and the only question is who decides.
    `platform_organizations.self_join_domains` is an operator naming the domains
    their organisation accepts -- once, as a policy, instead of approving each
    person. That is still the operator's act; it has only moved earlier.

    INERT UNLESS TURNED ON. Every organisation starts with NULL, no domain
    matches, and this returns having done nothing. Existing deployments behave
    exactly as before, which is the property that makes this safe to add.

    NOT KEYED ON THE EMAIL DOMAIN. That was the first attempt and it is a poor
    discriminator: it ties membership to whatever address somebody happens to
    use, breaks for contractors and personal addresses, and hides the rule from
    anyone reading the organisation. `self_join_enabled` is a switch on the
    organisation instead -- no addresses, no patterns.

    `self_join_domains` survives as an optional NARROWING. Enabled with no
    domains means anyone who signs up may join; enabled WITH domains means only
    those addresses may. It can restrict, never grant, which is the safe
    direction for a column to have.

    IT REFUSES TO GUESS. If two organisations both accept self-signups the rule
    is ambiguous, and the safe answer to an ambiguous rule is to do nothing --
    landing somebody in a tenant nobody chose for them is worse than leaving
    them for an operator to place deliberately.

    CONSUMER ONLY, NEVER MORE. The floor, in whichever products the
    organisation actually carries. A self-service path must not be able to mint
    anything above read-only.
    """
    domain = email.rsplit("@", 1)[-1].lower().strip()

    # THE SWITCH DECIDES; THE DOMAINS ONLY NARROW.
    #
    # `self_join_domains IS NULL OR domain = ANY(...)` is the whole of that
    # rule: an organisation with the switch on and no domains listed accepts
    # anyone, and one with domains listed accepts only those. An organisation
    # with the switch OFF is never considered, whatever its domains say --
    # which is what stops 0028's column from being able to grant on its own.
    rows = (await conn.execute(text("""
        SELECT id, name, products
          FROM platform_organizations
         WHERE status = 'active'
           AND self_join_enabled
           AND (self_join_domains IS NULL
                OR cardinality(self_join_domains) = 0
                OR :domain = ANY(self_join_domains))
    """), {"domain": domain})).mappings().all()

    if len(rows) != 1:
        # Zero is the normal case and the default. More than one is a
        # misconfiguration, and silence is the correct response to it.
        if len(rows) > 1:
            logger.warning(
                "signup: %s organisations accept self-signups and match %r; "
                "refusing to choose between them. Turn self_join_enabled off "
                "on all but one, or give them non-overlapping "
                "self_join_domains.", len(rows), email)
        return

    org = rows[0]
    org_id, products = org["id"], (org["products"] or [])

    # The principal is this organisation's view of the person. ON CONFLICT
    # because a person who was invited and then signed up themselves already
    # has one, and this must adopt it rather than fail the whole signup.
    principal_id = (await conn.execute(text("""
        INSERT INTO platform_principals
               (org_id, type, email, display_name, person_id, status)
        VALUES (:o, 'human', :e, :n, :p, 'active')
        -- (org_id, email) is the actual unique constraint on this table;
        -- naming a target that is not one is a runtime error, not a no-op.
        ON CONFLICT (org_id, email) DO UPDATE
           SET person_id = COALESCE(platform_principals.person_id, EXCLUDED.person_id)
        RETURNING id
    """), {"o": org_id, "e": email, "n": display_name, "p": person_id})).scalar()

    if principal_id is None:                    # a conflict target that did not match
        principal_id = (await conn.execute(text("""
            SELECT id FROM platform_principals
             WHERE org_id = :o AND type = 'human' AND lower(email) = lower(:e)
        """), {"o": org_id, "e": email})).scalar()
    if principal_id is None:
        return

    from app.api.tenancy import org_slug_from_name

    scope_path = f"org.{org_slug_from_name(org['name'])}"
    for app_name in ("agentcore", "helix"):
        if app_name not in products:
            continue
        role_id = (await conn.execute(text(
            "SELECT id FROM platform_roles WHERE app = :a AND key = 'consumer'"),
            {"a": app_name})).scalar()
        if role_id is None:
            continue
        # `granted_by` is the person themselves: nobody else acted, and a NULL
        # grantor is refused by `rb_binding_has_role_and_grantor`. The reason
        # string is what an access review reads to tell this apart from a
        # grant an administrator made deliberately.
        await conn.execute(text("""
            INSERT INTO platform_role_bindings
                   (org_id, kind, subject_type, subject_id, role_id,
                    scope_type, scope_id, scope_path, granted_by,
                    grant_reason, source)
            SELECT :o, 'binding', 'user', :s, :r, 'org', NULL,
                   CAST(:path AS ltree), :by,
                   'self-joined at signup; this organisation accepts them', 'manual'
             WHERE NOT EXISTS (
                SELECT 1 FROM platform_role_bindings
                 WHERE org_id = :o AND subject_id = :s AND role_id = :r
                   AND revoked_at IS NULL)
        """), {"o": org_id, "s": principal_id, "r": role_id,
               "path": scope_path, "by": person_id})

    logger.info("signup: %s self-joined %s as consumer", email, org["name"])


async def _agentcore_consumer_floor(conn, person_id, email: str,
                                    display_name: str | None) -> None:
    """Give a new account AgentCore's `consumer` floor at SIGNUP.

    WHAT THIS RESTORES, AND WHY IT IS SAFE THIS TIME. An unconditional
    `INSERT INTO agentcore_user` used to stand in signup and was removed for
    three measured reasons -- chiefly that on a database carrying only
    `platform_` tables, 60 of 60 server errors in a smoke run were
    `relation "agentcore_user" does not exist`, and the control plane could not
    serve at all. The reasoning was right; the implementation had no guard.

    THE GUARD IS THE WHOLE DIFFERENCE. `to_regclass` returns NULL when the
    table is absent, so a platform-only deployment skips this and nothing is
    coupled. AgentFabric present, the row is written; AgentFabric absent, it is
    not. That is what the removal was actually asking for.

    WHY AT SIGNUP RATHER THAN FIRST SIGN-IN. AgentCore already provisions this
    row itself, in `resolve_local_user` -- "matched on email, and provisioned on
    first sight" -- with exactly this role. So the floor was never in doubt;
    only its TIMING was. An operator looking at User Management the moment
    somebody signs up saw a blank role and reasonably concluded the sign-up had
    failed, and the role appeared later for no reason they could see.

    THIS IS NOT AN AUTHORISATION GRANT. `agentcore_user.role` "is no longer
    consulted for authorisation ... a foreign-key anchor rather than a source of
    truth" -- every permission resolves from `platform_role_bindings` through
    the control plane. Writing it early changes what the console DISPLAYS and
    what AgentCore can hang a foreign key on. It grants nothing, which is why it
    can be done without an organisation.

    NO ORGANISATION IS ASSIGNED, deliberately -- `org_id` stays NULL, and that
    is the state signup's own docstring reserves for the operator to resolve.
    A Helix role cannot work this way: it IS a role binding, `org_id` is NOT
    NULL, and RLS is keyed on it. The two products differ here because their
    schemas do, not because one was forgotten.
    """
    present = (await conn.execute(
        text("SELECT to_regclass('public.agentcore_user')")
    )).scalar()
    if present is None:
        return                      # platform-only deployment; nothing to do

    # THE PLATFORM OPERATOR GETS NO PRODUCT ROW.
    #
    # `PLATFORM_ROOT_EMAIL` administers the platform; it is not somebody's
    # AgentCore account. Writing one put `root` in the AgentCore user list on a
    # deployment where nobody had provisioned it, which is an identity appearing
    # in a product it does not belong to.
    #
    # AgentCore still provisions its own row if the operator actually opens
    # AgentCore -- that is AgentCore's business and its foreign keys need it --
    # and the listing keeps it out of the product tabs either way.
    if is_root_email(email):
        return

    root = False
    await conn.execute(text("""
        INSERT INTO agentcore_user
               (id, username, email, display_name, password, role,
                is_superuser, is_active, platform_person_id,
                create_at, updated_at)
        -- EVERY PARAMETER CAST, because each is used in two contexts and
        -- Postgres will not deduce one type for both: `:email_ci` fills a
        -- varchar column AND appears inside lower(), `:person` fills a uuid
        -- column AND is compared to one. Left uncast it fails outright with
        -- "AmbiguousParameter: inconsistent types deduced for parameter $1",
        -- which is a 500 at signup, not a subtle bug.
        SELECT gen_random_uuid(),
               CAST(:email_ci AS varchar), CAST(:email_ci AS varchar),
               CAST(:name AS varchar), CAST(:pw AS varchar),
               CAST(:role AS varchar), CAST(:root AS boolean), true,
               CAST(:person AS uuid), now(), now()
         WHERE NOT EXISTS (
            SELECT 1 FROM agentcore_user
             WHERE deleted_at IS NULL
               AND (platform_person_id = CAST(:person AS uuid)
                    OR lower(email) = lower(CAST(:email_ci AS text))))
    """), {
        "email_ci": email,
        "name": display_name,
        # NEVER USED, and random rather than empty so nothing can verify
        # against it by accident. This account authenticates at the control
        # plane; the column is NOT NULL and has to hold something.
        "pw": secrets.token_urlsafe(32),
        "role": "root" if root else "consumer",
        "root": root,
        "person": person_id,
    })


@router.post("/signup", response_model=AuthOut,
             status_code=status.HTTP_201_CREATED)
async def signup(body: SignupIn, request: Request, response: Response) -> Any:
    """Create an account and land signed in.

    No organisation is assigned. A person exists before they belong anywhere --
    that is what platform_persons is for -- and putting them in an org is the
    operator's act, in the console. A signup form that quietly created an
    organisation is exactly the behaviour this programme is removing from
    AgentCore.
    """
    email = _normalise(body.email)
    # The `"@" not in email` check that lived here is gone: `SignupIn.email` is
    # an EmailStr now, so an address that cannot receive mail is a 422 from the
    # model and never reaches this line. Keeping both would mean two different
    # answers -- 400 or 422 -- for the same bad input, decided by which rule was
    # stricter that day.
    _reject_weak_password(body.password, email)

    engine = _engine(request)
    async with operator_tx(engine) as conn:
        taken = (await conn.execute(
            text("SELECT 1 FROM platform_credentials WHERE email = :e"),
            {"e": email})).scalar()
        if taken:
            raise fail(409, "conflict", "email_taken",
                       "An account with that email already exists.")

        # The person may already exist -- invited into an org by an operator,
        # or created by an SSO login -- in which case this adds the password to
        # the human who is already there rather than making a second one.
        person_id = (await conn.execute(text("""
            SELECT id FROM platform_persons
             WHERE contact_email = :email_ci OR primary_idp_subject = :subject
        """), {"email_ci": email, "subject": email})).scalar()
        if person_id is None:
            person_id = (await conn.execute(text("""
                INSERT INTO platform_persons
                  (primary_idp_subject, display_name, first_name, last_name,
                   contact_email)
                VALUES (:subject, :n, :first, :last, :email_ci)
                RETURNING id
            """), {"subject": email, "email_ci": email,
                   "n": body.display_name,
                   "first": body.first_name.strip(),
                   "last": body.last_name.strip()})).scalar()
        else:
            # ADOPTING AN EXISTING PERSON -- invited by an operator, or created
            # by an SSO login -- who has no name split yet. Fill it in from what
            # they just typed rather than leaving the row half-empty, but do NOT
            # overwrite a name already there: the operator's spelling of a
            # colleague's name is not this form's to correct.
            await conn.execute(text("""
                UPDATE platform_persons
                   SET first_name   = COALESCE(first_name, :first),
                       last_name    = COALESCE(last_name, :last),
                       display_name = COALESCE(display_name, :n)
                 WHERE id = :p
            """), {"p": person_id, "n": body.display_name,
                   "first": body.first_name.strip(),
                   "last": body.last_name.strip()})

        try:
            await conn.execute(text("""
                INSERT INTO platform_credentials
                  (person_id, email, password_hash)
                VALUES (:p, :e, :h)
            """), {"p": person_id, "e": email, "h": hash_password(body.password)})
        except Exception as exc:  # noqa: BLE001
            if getattr(getattr(exc, "orig", None), "sqlstate", None) == "23505":
                raise fail(409, "conflict", "email_taken",
                           "An account with that email already exists.") from exc
            raise

        # DEFECT-2 · THE CONTROL PLANE NO LONGER WRITES INTO `agentcore_`.
        #
        # An `INSERT INTO agentcore_user` stood here, unconditional and with no
        # guard for "AgentFabric is not deployed on this database". It gave a
        # new account a `consumer` floor in AgentCore, which was a reasonable
        # thing to want and the wrong place to do it. Three costs, measured:
        #
        #  * On a database carrying only `platform_`, 60 of 60 server errors in
        #    the 2026-08-13 smoke run were `relation "agentcore_user" does not
        #    exist` -- and not only from signup. /auth/me, /orgs, /identities
        #    and /help all 500'd, because the same coupling runs through
        #    require_operator. The control plane could not serve at all.
        #  * "Either product can still be sold on its own" was false: Platform
        #    + ContextLayer could not be deployed without AgentFabric's 196
        #    migrations.
        #  * It crossed the ownership rule the whole three-prefix design rests
        #    on -- `agentcore_` is AgentFabric's, and nothing else may write it.
        #
        # NOTHING IS LOST BY REMOVING IT. AgentFabric provisions its own row
        # just-in-time the first time a person actually arrives there --
        # `agentcore/services/auth/platform_identity.py:188`, "matched on
        # email, and provisioned on first sight". A person who never opens
        # AgentFabric now simply has no row in it, which is correct: they are a
        # platform account, not an AgentCore user.
        #
        # This is the first of the three steps that converge AgentFabric on the
        # model ContextLayer already uses -- Helix has NO user table at all, 73
        # tables and not one of them holds a person; it resolves every role from
        # `platform_role_bindings` per request. Step 2 has since happened:
        # AgentCore resolves every permission from the control plane, so
        # `agentcore_user.role` is no longer consulted for authorisation and
        # that table is a foreign-key anchor rather than a source of truth.

        # THE AGENTCORE FLOOR, from the moment of signup rather than from
        # first sign-in. Skipped entirely when AgentFabric is not deployed.
        await _agentcore_consumer_floor(conn, person_id, email, body.display_name)

        # SELF-JOIN, if an operator has switched this organisation on. Does
        # nothing unless one has -- see `_self_join_org`.
        #
        # Inside the same transaction as the person, so a failure here cannot
        # leave a person with a half-built membership; and BEFORE the session
        # is opened, so the token the caller leaves with already reflects it.
        await _self_join_org(conn, person_id, email, body.display_name)

        sid = await _open_session(conn, person_id, "agentcore")
        access_ttl, refresh_ttl = await _lifetimes(conn)

    access, refresh, ttl = mint(person_id, email, session_id=sid,
                                access_ttl=access_ttl, refresh_ttl=refresh_ttl)
    _set_cookies(response, access, refresh,
                 access_ttl=access_ttl, refresh_ttl=refresh_ttl)
    return {"access_token": access, "refresh_token": refresh, "expires_in": ttl,
            "person_id": person_id, "email": email,
            "display_name": body.display_name, "is_root": is_root_email(email)}


# --------------------------------------------------------------------------
#  Login
# --------------------------------------------------------------------------
@router.post("/login", response_model=AuthOut)
async def login(body: LoginIn, request: Request, response: Response) -> Any:
    """Verify a password and issue tokens.

    ONE message for a wrong email and a wrong password. Saying which was wrong
    turns this endpoint into a "does this person have an account here" oracle,
    and that is a disclosure whether or not the password is ever guessed.
    """
    email = _normalise(body.email)

    # THROTTLE BEFORE VERIFYING, not after.
    #
    # `platform_credentials.failed_attempts` has always been incremented here
    # and has never been read by anything, so this endpoint accepted unlimited
    # guesses against a known-valid address. A column also cannot express a
    # window: ten failures spread over a year look exactly like ten in a
    # minute. This is a counter with a TTL, which is the difference between a
    # rate limit and a number nobody looks at.
    #
    # Checked BEFORE the bcrypt verify, because bcrypt is the expensive part --
    # an attacker who can make the server hash 10,000 candidates has a denial
    # of service even when every guess is wrong.
    client_ip = request.client.host if request.client else None
    retry_after = await redis_support.is_throttled(email, client_ip)
    if retry_after:
        raise HTTPException(
            status_code=429,
            detail={"error": {"code": "too_many_requests",
                              "reason_code": "too_many_attempts",
                              "message": "Too many sign-in attempts. "
                                         "Try again shortly."}},
            headers={"Retry-After": str(retry_after)},
        )

    engine = _engine(request)
    async with operator_tx(engine) as conn:
        row = (await conn.execute(text("""
            SELECT c.id, c.person_id, c.password_hash, c.is_active,
                   p.display_name
              FROM platform_credentials c
              JOIN platform_persons p ON p.id = c.person_id
             WHERE c.email = :e
        """), {"e": email})).mappings().first()

        if row is None:
            # ADOPTION, NOT A DATA MIGRATION.
            #
            # Every account that existed before login moved here has its hash
            # in agentcore_user and no row in platform_credentials. Copying
            # them all in a migration would mean the platform lineage reading
            # AgentCore's tables -- a dependency between two lineages that are
            # deliberately independent, and one that breaks a platform-only
            # deployment.
            #
            # So the first successful sign-in adopts the account instead: same
            # password, same bcrypt hash ($2b$12$ on both sides, verified), a
            # person row created for them, and from then on this table is the
            # only thing consulted. Nobody is locked out and nothing is copied
            # for accounts that never sign in again.
            row = await _adopt_agentcore_account(conn, email, body.password)

        # The hash is verified even when no row was found, against a dummy of
        # the same cost. Skipping it returns "no such account" measurably
        # faster than "wrong password", which is the same oracle by another
        # route.
        stored = row["password_hash"] if row else (
            "$2b$12$" + "x" * 53)
        good = verify_password(body.password, stored)

        if not row or not good:
            if row:
                await conn.execute(
                    text("UPDATE platform_credentials"
                         " SET failed_attempts = failed_attempts + 1,"
                         "     updated_at = now() WHERE id = :i"),
                    {"i": row["id"]})
            # Recorded for EVERY failure, including one against an address that
            # does not exist. Counting only known accounts would make the
            # throttle itself an enumeration oracle: unlimited guesses against
            # unknown addresses and a limit on real ones is a way to ask which
            # is which.
            await redis_support.record_failure(email, client_ip)
            raise fail(401, "unauthenticated", "invalid_credentials",
                       "That email or password is not right.")
        if not row["is_active"]:
            # Said only after the password was right, so it reveals nothing to someone guessing.
            raise fail(401, "unauthenticated", "account_disabled",
                       "This account has been deactivated. Ask your administrator to activate it.")
        if not is_root_email(email) and await _every_org_deleted(conn, row["person_id"]):
            raise fail(403, "forbidden", "org_deleted", "Your organisation has been deleted.")

        await conn.execute(
            text("UPDATE platform_credentials"
                 " SET last_login_at = now(), failed_attempts = 0,"
                 "     updated_at = now() WHERE id = :i"),
            {"i": row["id"]})
        sid = await _open_session(conn, row["person_id"], "agentcore")
        access_ttl, refresh_ttl = await _lifetimes(conn)

    # The streak ends on a correct password, for the address AND the source.
    # A shared office IP would otherwise collect everyone's typos until every
    # person behind it was throttled.
    await redis_support.clear_failures(email, client_ip)

    access, refresh, ttl = mint(row["person_id"], email, session_id=sid,
                                access_ttl=access_ttl, refresh_ttl=refresh_ttl)
    _set_cookies(response, access, refresh,
                 access_ttl=access_ttl, refresh_ttl=refresh_ttl)
    return {"access_token": access, "refresh_token": refresh, "expires_in": ttl,
            "person_id": row["person_id"], "email": email,
            "display_name": row["display_name"], "is_root": is_root_email(email)}


# --------------------------------------------------------------------------
#  Refresh / logout / me
# --------------------------------------------------------------------------
@router.post("/refresh", response_model=AuthOut)
async def refresh(request: Request, response: Response) -> Any:
    """Exchange a refresh token for a new access token.

    Read from the cookie, not the body: the refresh token is httponly so the
    SPA cannot read it to send one, which is the point of it being httponly.
    """
    token = request.cookies.get(REFRESH_COOKIE) or ""
    if not token:
        raise fail(401, "unauthenticated", "no_refresh_token",
                   "No refresh token. Sign in again.")
    kr = keyring()
    try:
        claims = jwt.decode(token, kr.private.public_key(), algorithms=["RS256"],
                            audience=["agentcore", "helix", "platform"],
                            issuer=ISSUER)
    except jwt.PyJWTError as exc:
        raise fail(401, "unauthenticated", "invalid_refresh_token",
                   "That refresh token is not valid. Sign in again.") from exc
    # An ACCESS token presented here would otherwise be renewed into a fresh
    # pair, which quietly turns a ten-minute credential into an endless one.
    if claims.get("typ") != "refresh":
        raise fail(401, "unauthenticated", "wrong_token_type",
                   "That is not a refresh token.")

    async with operator_tx(_engine(request)) as conn:
        row = (await conn.execute(text("""
            SELECT c.person_id, c.email, c.is_active, p.display_name
              FROM platform_credentials c
              JOIN platform_persons p ON p.id = c.person_id
             WHERE c.person_id = :p
        """), {"p": claims["sub"]})).mappings().first()
        access_ttl, refresh_ttl = await _lifetimes(conn)
        revocation_ttl = await _revocation_ttl(conn)
    if row is None or not row["is_active"]:
        raise fail(401, "unauthenticated", "account_unavailable",
                   "That account is no longer active.")
    if not is_root_email(row["email"] or ""):
        async with operator_tx(_engine(request)) as conn:
            if await _every_org_deleted(conn, row["person_id"]):
                raise fail(403, "forbidden", "org_deleted", "Your organisation has been deleted.")

    # SPEND THE TOKEN. A SECOND USE IS A STOLEN COPY.
    #
    # Rotation already happened -- a new pair was minted each time -- but the
    # old token stayed valid, so a thief could refresh forever in parallel with
    # the victim and nothing distinguished them. Marking the `jti` spent makes
    # the second use provable, and the second use is the ONLY signal that a
    # copy exists: the legitimate holder and the thief present identical
    # credentials, so the only observable difference is that one token is used
    # twice.
    #
    # The response to that is to end the whole family, not just refuse this
    # request. Refusing alone leaves the other party -- whichever they are --
    # holding a working token; revoking makes both re-authenticate, and only
    # the person who knows the password can.
    if not await redis_support.consume_refresh(claims.get("jti", ""), refresh_ttl):
        await redis_support.revoke_person(row["person_id"], revocation_ttl)
        raise fail(401, "unauthenticated", "refresh_token_reused",
                   "That session has been ended for safety. Sign in again.")

    # The configured lifetimes, not the module constants. `refresh` used to
    # call `mint()` with neither, so an operator who shortened the session
    # timeout saw it applied at sign-in and silently undone at the first
    # refresh -- the page reporting a number the issuer had stopped using.
    access, new_refresh, ttl = mint(row["person_id"], row["email"],
                                    session_id=claims.get("sid"),
                                    access_ttl=access_ttl,
                                    refresh_ttl=refresh_ttl)
    _set_cookies(response, access, new_refresh,
                 access_ttl=access_ttl, refresh_ttl=refresh_ttl)
    return {"access_token": access, "refresh_token": new_refresh,
            "expires_in": ttl, "person_id": row["person_id"],
            "email": row["email"], "display_name": row["display_name"],
            "is_root": is_root_email(row["email"])}


@router.post("/logout")
async def logout(request: Request, response: Response) -> Any:
    """End the session: record the revocation, then clear the cookies.

    CLEARING COOKIES IS NOT SIGNING OUT. It used to be the whole of this
    function, and a token captured before logout therefore kept working for its
    full lifetime -- the browser had simply forgotten a credential that was
    still perfectly valid. Anyone holding a copy was unaffected.

    So the revocation is recorded FIRST, in Redis, where `current_principal`
    and both products consult it on every request. `revoked_after` is a
    timestamp rather than a token id, which is what makes one write cover every
    token the person holds, on every device, including the refresh token.

    THE ORDER MATTERS AND SO DOES THE FAILURE. If recording fails, the cookies
    are cleared anyway -- refusing to sign out because Redis is down would be a
    worse answer to "sign me out" than signing out locally. The failure is
    logged at ERROR by `revoke_person`, and `ok` in the response says whether
    the server-side half actually happened, so a caller can tell the difference
    between "signed out" and "signed out of this browser".
    """
    revoked = False
    token = request.cookies.get(ACCESS_COOKIE) or ""
    if token and redis_support.is_enabled():
        try:
            # Unverified on purpose: this is a sign-OUT. A token too expired or
            # too malformed to verify is exactly a token whose owner should
            # still be able to end the session it belongs to, and the worst a
            # forged `sub` achieves here is revoking the forger's own access.
            claims = jwt.decode(token, options={"verify_signature": False})
        except Exception:  # noqa: BLE001
            claims = {}
        person_id, sid = claims.get("sub"), claims.get("sid")
        if person_id:
            async with operator_tx(_engine(request)) as conn:
                ttl = await _revocation_ttl(conn)
            revoked = await redis_support.revoke_person(person_id, ttl)
            if sid:
                await redis_support.revoke_session(sid, ttl)

    domain = os.environ.get("PLATFORM_COOKIE_DOMAIN") or None
    # The marker goes too. Leaving it behind would tell AgentCore's SPA a
    # session still exists, and it would render the app around a token the
    # browser no longer has -- every panel 401ing at once.
    for name in (ACCESS_COOKIE, REFRESH_COOKIE, SESSION_MARKER_COOKIE):
        response.delete_cookie(name, domain=domain, path="/")
    return {"ok": True, "revoked": revoked}


class RevokePersonIn(BaseModel):
    """Whose sessions to end, and why."""

    #: Optional: end ONE session rather than every token the person holds.
    sid: str | None = None
    #: Recorded in the log line. A revocation nobody can explain later is the
    #: one an access review stops on.
    reason: str | None = None


@router.post("/persons/{person_id}/revoke")
async def revoke_person_tokens(
    person_id: uuid.UUID,
    request: Request,
    body: RevokePersonIn | None = None,
    caller: dict = Depends(require_service_or_operator),
) -> Any:
    """End every session this person holds. **For products, not for the person.**

    `/auth/logout` revokes the caller from their own cookie; this revokes
    SOMEBODY ELSE, which is what a product needs when it deletes or suspends a
    user. AgentCore had no way to ask, so its delete path wrote a Redis key of
    its own -- `auth:revoked_after:user:{id}` -- which no reader consults. The
    tokens carried on working.

    SERVICE OR OPERATOR. A product calls it with its service key; an operator
    session may call it too, which is what makes it usable from the console
    later without a second route.

    ONE WRITE COVERS EVERY DEVICE, because `revoked_after` is a timestamp
    rather than a token id -- the same property `/auth/logout` relies on. Pass
    `sid` to end a single session instead.

    THE TTL IS DECIDED HERE, by `_revocation_ttl`, which floors it at the
    refresh lifetime. That floor is the reason this is an endpoint rather than
    a key another product writes: a caller re-deriving the TTL would eventually
    get it wrong, and a revocation that expires before the refresh token it
    cancels is a sign-out that silently comes undone.

    `ok` REPORTS WHETHER IT WAS ACTUALLY RECORDED. Redis may be unreachable and
    `revoke_person` returns False rather than raising -- the caller is usually
    mid-delete and aborting that would be the worse outcome -- so the answer
    says which happened instead of implying success.
    """
    if not redis_support.is_enabled():
        # NOT AN ERROR, AND NOT A SILENT SUCCESS. A deployment with no Redis
        # has no revocation at all; saying so lets the caller log it rather
        # than believe the sessions are gone.
        return {"ok": False, "revoked": False, "reason": "redis is not configured"}

    async with operator_tx(_engine(request)) as conn:
        ttl = await _revocation_ttl(conn)

    revoked = await redis_support.revoke_person(person_id, ttl)
    if body is not None and body.sid:
        await redis_support.revoke_session(body.sid, ttl)

    logger.info(
        "revoked every token for person %s (ttl %ss, by %s): %s",
        person_id, ttl,
        caller.get("person_id") or caller.get("service") or "service",
        (body.reason if body else None) or "no reason given",
    )
    return {"ok": bool(revoked), "revoked": bool(revoked)}


@router.get("/me")
async def me(principal: dict = Depends(current_principal)) -> Any:
    """Who the caller is, as the control plane understands it."""
    return {"person_id": str(principal.get("person_id") or ""),
            "email": principal.get("email"),
            "display_name": principal.get("display_name"),
            "is_root": is_root_email(principal.get("email") or ""),
            "role": principal.get("role")}


# --------------------------------------------------------------------------
#  Azure / Entra SSO
#
#  Moved verbatim in behaviour from agentcore/api/login.py's `azure_sso_login`.
#  It belongs here for the same reason password login does: an SSO handler in
#  AgentCore would mean Helix either grows a second one or asks AgentCore to
#  authenticate its users.
# --------------------------------------------------------------------------
class AzureSSOIn(BaseModel):
    idToken: str  # noqa: N815 -- the field name the existing clients send


def sso_app() -> tuple[str | None, str | None]:
    """The Entra app people sign in with: (tenant, client id).

    PLATFORM_SSO_* first. In a container AZURE_CLIENT_ID and AZURE_TENANT_ID name the workload's OWN identity --
    the managed identity on Container Apps, the workload identity on AKS -- which is what DefaultAzureCredential
    reads to reach Key Vault and Redis. Reading the sign-in app from them made the two collide: set them for SSO and
    Key Vault breaks, set them for the identity and SSO verifies tokens against the wrong app. The laptop keeps
    working unchanged through the old names.
    """
    tenant = (os.environ.get("PLATFORM_SSO_TENANT_ID") or os.environ.get("AZURE_TENANT_ID")
              or os.environ.get("AGENTCORE_AZURE_TENANT_ID"))
    client_id = (os.environ.get("PLATFORM_SSO_CLIENT_ID") or os.environ.get("AZURE_CLIENT_ID")
                 or os.environ.get("AGENTCORE_AZURE_CLIENT_ID"))
    return tenant, client_id


@router.post("/sso/azure", response_model=AuthOut)
async def azure_sso(body: AzureSSOIn, request: Request, response: Response) -> Any:
    """Exchange an Entra id_token for a control-plane session.

    The id_token is verified against Microsoft's JWKS with BOTH audience and
    issuer checked. Audience alone is not enough: a token minted by a different
    tenant for the same application id would otherwise be accepted, which is
    precisely the multi-tenant confusion that makes SSO look like it works
    while authenticating the wrong directory.
    """
    tenant, client_id = sso_app()
    if not tenant or not client_id:
        raise fail(503, "control_plane_unavailable", "sso_not_configured",
                   "Entra SSO is not configured on this deployment.")

    # `jwt.decode(token, jwks, ...)` USED TO BE HANDED THE WHOLE JWKS DOCUMENT
    # -- a set of several keys -- AS IF IT WERE A SINGLE KEY. PyJWT rejects
    # that outright ("Expecting a PEM-formatted key"): it has no way to know
    # WHICH of the keys in the set signed this particular token. The token's
    # header names it -- `kid` -- and `PyJWKClient` is what resolves that id
    # against the JWKS to the one matching key. Cached across requests, so a
    # sign-in does not cost a round trip to Microsoft every time (the defect
    # `app/api/oidc.py`'s module docstring already describes this endpoint's
    # sibling as having, before it moved to the same client).
    jwks_url = f"https://login.microsoftonline.com/{tenant}/discovery/v2.0/keys"
    try:
        signing_key = jwt.PyJWKClient(jwks_url, cache_keys=True, lifespan=3600) \
            .get_signing_key_from_jwt(body.idToken)
        claims = jwt.decode(
            body.idToken, signing_key.key, algorithms=["RS256"], audience=client_id,
            issuer=f"https://login.microsoftonline.com/{tenant}/v2.0")
    except jwt.PyJWTError as exc:
        raise fail(401, "unauthenticated", "invalid_id_token",
                   "That sign-in could not be verified.") from exc
    except Exception as exc:  # noqa: BLE001
        raise fail(503, "control_plane_unavailable", "idp_unreachable",
                   "Could not reach the identity provider.") from exc

    email = _normalise(claims.get("preferred_username") or claims.get("email") or "")
    if not email:
        raise fail(400, "bad_request", "no_email_in_token",
                   "The identity provider returned no email address.")

    subject = claims.get("oid") or email
    async with operator_tx(_engine(request)) as conn:
        # SECURITY DEFINER, and the same call create_identity uses: persons is
        # membership-read, so a plain INSERT ... RETURNING cannot see its own
        # new row and a second org could not find an existing human.
        person_id = (await conn.execute(
            text("SELECT platform_upsert_person(:sub, :name, :email)"),
            {"sub": subject, "name": claims.get("name"), "email": email})).scalar()
        # No credential row is created. An SSO user has no password here, and
        # inventing one would be a second way into the account that the
        # directory does not know about and cannot disable.
        sid = await _open_session(conn, person_id, "agentcore")
        access_ttl, refresh_ttl = await _lifetimes(conn)

    access, refresh, ttl = mint(person_id, email, session_id=sid,
                                access_ttl=access_ttl, refresh_ttl=refresh_ttl)
    _set_cookies(response, access, refresh,
                 access_ttl=access_ttl, refresh_ttl=refresh_ttl)
    return {"access_token": access, "refresh_token": refresh, "expires_in": ttl,
            "person_id": person_id, "email": email,
            "display_name": claims.get("name"), "is_root": is_root_email(email)}


# --------------------------------------------------------------------------
#  Password reset
#
#  Moved for a concrete reason: the password now lives in
#  platform_credentials, so a reset endpoint left in AgentCore would rewrite
#  agentcore_user.password -- a column nothing consults at login any more. The
#  user would be told their password was changed and it would not be.
# --------------------------------------------------------------------------
class ResetRequestIn(BaseModel):
    email: str


class ResetConfirmIn(BaseModel):
    token: str
    new_password: str = Field(min_length=8, max_length=200)


RESET_TTL_SECONDS = 30 * 60


def _hash_token(raw: str) -> str:
    import hashlib
    return hashlib.sha256(raw.encode()).hexdigest()


@router.post("/password/reset-request")
async def request_password_reset(body: ResetRequestIn, request: Request) -> Any:
    """Begin a reset. Always answers the same way.

    A 404 for an unknown address turns this into a "does this person have an
    account" oracle that anyone can query without a credential. So the response
    is identical either way and the work simply does not happen for an address
    that is not here.

    The token is returned in the body ONLY when PLATFORM_RESET_TOKEN_IN_RESPONSE
    is set, which is a development affordance for a deployment with no mail
    transport. In any other configuration it is stored and nothing is echoed.
    """
    import secrets

    email = _normalise(body.email)
    raw = secrets.token_urlsafe(32)
    async with operator_tx(_engine(request)) as conn:
        updated = (await conn.execute(text("""
            UPDATE platform_credentials
               SET reset_token_hash = :h,
                   reset_token_expires_at = now() + make_interval(secs => :ttl),
                   updated_at = now()
             WHERE email = :e AND is_active
         RETURNING id
        """), {"h": _hash_token(raw), "ttl": RESET_TTL_SECONDS,
               "e": email})).scalar()

    out: dict[str, Any] = {"ok": True,
                           "message": "If that account exists, a reset link has been sent."}
    if updated and os.environ.get("PLATFORM_RESET_TOKEN_IN_RESPONSE", "").lower() == "true":
        out["reset_token"] = raw
    return out


@router.post("/password/reset")
async def reset_password(body: ResetConfirmIn, request: Request) -> Any:
    """Complete a reset. Single use, and expiry is enforced in the UPDATE.

    Matching the token and clearing it in ONE statement is what makes it
    single-use: two requests arriving together cannot both find it unspent,
    because the second one updates zero rows.
    """
    async with operator_tx(_engine(request)) as conn:
        row = (await conn.execute(text("""
            UPDATE platform_credentials
               SET password_hash = :h,
                   reset_token_hash = NULL,
                   reset_token_expires_at = NULL,
                   failed_attempts = 0,
                   updated_at = now()
             WHERE reset_token_hash = :t
               AND reset_token_expires_at > now()
               AND is_active
         RETURNING email, person_id
        """), {"h": hash_password(body.new_password),
               "t": _hash_token(body.token)})).mappings().first()
        if row is not None:
            ttl = await _revocation_ttl(conn)
    if row is None:
        raise fail(400, "bad_request", "invalid_or_expired_token",
                   "That reset link is not valid any more. Request a new one.")

    # A PASSWORD RESET THAT LEAVES OLD SESSIONS OPEN HAS NOT SECURED ANYTHING.
    #
    # The reason people reset a password is usually that someone else may know
    # it. Changing the secret while every session opened with the old one keeps
    # working addresses the next sign-in and not the intruder already inside --
    # who never needs to sign in again. So every token issued to this person
    # before now stops here, which is also what the user believes has happened.
    await redis_support.revoke_person(row["person_id"], ttl)
    return {"ok": True, "email": row["email"]}


class ResetTokenCheckIn(BaseModel):
    token: str


@router.post("/password/validate-token")
async def validate_reset_token(body: ResetTokenCheckIn, request: Request) -> Any:
    """Is this reset link still good? Asked before showing the form.

    Read-only: it must NOT consume the token. A check that spent it would mean
    opening the reset page twice silently invalidated the link the user is
    looking at.
    """
    async with operator_tx(_engine(request)) as conn:
        row = (await conn.execute(text("""
            SELECT email FROM platform_credentials
             WHERE reset_token_hash = :t AND reset_token_expires_at > now()
               AND is_active
        """), {"t": _hash_token(body.token)})).scalar()
    return {"valid": bool(row), "email": row}
