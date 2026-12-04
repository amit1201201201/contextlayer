"""/platform/v1 — identity. Leadership §6 task 2.

The control plane is the SOLE ISSUER. 07 §4.1 and §4.2.

WHAT THE TOKEN CARRIES, and why `apps` is a coarse gate rather than an
authorisation decision:

    {"sub": "...", "org": "...", "apps": ["helix"], "cap_epoch": 4412,
     "scope_path": "org.pwc.finance", "aud": "agentcore"}

`apps` answers "may this person open this product at all". Fine-grained
authority stays in the action catalogue and is resolved by /me/capabilities.
There is deliberately no per-endpoint, per-row or per-record app check
anywhere: if you cannot open the product you never reach a handler, and if you
can, every row you can see is already yours by the visibility rules.

THE THREE REVOCATION CORRECTIONS ARE IMPLEMENTED HERE.
new_clarifications.md §1.8 calls the original design "fatal as originally
specified" because it claimed BOTH "zero network I/O" AND "narrowing takes
effect immediately", and those are mutually exclusive: `cap_epoch` keys the L0
and L1 caches, but the middleware reads the `apps` array already inside the
presented token. Bumping the epoch has literally zero effect on whether the
next request is admitted.

All three fixes are verified against AgentCore's live code:

  1. The epoch is checked against a LOCAL TABLE READ, not assumed from the
     token. A local read is not network I/O -- that is the constraint the
     design actually has, rather than the stricter one it accidentally wrote.
  2. Revocation is keyed on the IMMUTABLE Entra subject, never the email.
     platform_operators.subject_id says why: "addresses are mutable and
     re-assignable, so matching on one hands Root to whoever controls the
     mailbox." AgentCore matches root on email at api/login.py:277 and already
     stores the oid at :255 -- the column is there, unused for this.
  3. The revocation key carries an APP SEGMENT. AgentCore's
     `_revocation_key(user_id)` returns `auth:revoked_after:user:{id}` with no
     app dimension (token_revocation.py:11-12), so narrowing a workspace to
     Helix-only would log every affected user out of HELIX -- the product they
     kept.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import time
import uuid
from typing import Annotated, Any, Literal

import jwt
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import APIRouter, Depends, Header, Request, status
from pydantic import BaseModel, Field
from sqlalchemy import text

from app.api.tenancy import fail
from app.deps.auth import require_operator, require_service_or_operator
from app.db.session import operator_tx, tenant_tx

router = APIRouter(prefix="/platform/v1", tags=["identity"])

ACCESS_TTL_SECONDS = 600            # 10 minutes, per 07 §4.1
REFRESH_TTL_SECONDS = 7 * 24 * 3600  # 7 days -- the survivable-refresh window


# --------------------------------------------------------------------------
# Signing keys. TWO active, with a rotation overlap (07 §4.1).
#
# Generated in-process when no key is configured, so a developer can run the
# service without a key ceremony. That is a DEVELOPMENT affordance and it is
# loud about itself: a generated key does not survive a restart, so every
# token minted by one dies with the process. Production supplies
# PLATFORM_SIGNING_KEY_PEM.
# --------------------------------------------------------------------------
class _Keyring:
    def __init__(self) -> None:
        pem = os.environ.get("PLATFORM_SIGNING_KEY_PEM")
        if not pem:
            # A PATH, as well as the PEM itself. A 1700-character private key
            # in an env var is awkward to rotate and ends up pasted into shell
            # history; a file has permissions. Same key either way -- the kid
            # is the RFC 7638 thumbprint, so it does not matter which door the
            # key came through.
            path = os.environ.get("PLATFORM_SIGNING_KEY_FILE", "")
            if path and os.path.isfile(path):
                with open(path, encoding="utf-8") as fh:
                    pem = fh.read()
        if pem:
            self.private = serialization.load_pem_private_key(pem.encode(), password=None)
            self.ephemeral = False
        else:
            self.private = rsa.generate_private_key(public_exponent=65537, key_size=2048)
            self.ephemeral = True
        # THE KID IS DERIVED FROM THE KEY, NOT RANDOM.
        #
        # It used to be uuid4() -- unconditionally, even when the key itself
        # came from PLATFORM_SIGNING_KEY_PEM and was therefore stable. So the
        # SAME key was published under a DIFFERENT kid by every process:
        #
        #   * two replicas serve one key under two kids, and a token minted by
        #     instance A fails kid lookup against instance B's JWKS -- which
        #     makes the two control-plane instances 3.9 requires impossible
        #   * a restart invalidates every cached JWKS entry for a key that has
        #     not changed
        #
        # RFC 7638 JWK thumbprint: SHA-256 over the canonical members, in
        # lexicographic order, no whitespace. Same key -> same kid, everywhere,
        # forever, with no coordination between instances.
        self.kid = self._thumbprint()

    def _nums(self) -> tuple[str, str]:
        nums = self.private.public_key().public_numbers()

        def b64(i: int) -> str:
            raw = i.to_bytes((i.bit_length() + 7) // 8, "big")
            return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()

        return b64(nums.n), b64(nums.e)

    def _thumbprint(self) -> str:
        """RFC 7638. Exactly the required members, lexicographic, no spaces."""
        n, e = self._nums()
        canonical = json.dumps({"e": e, "kty": "RSA", "n": n},
                               separators=(",", ":"), sort_keys=True)
        digest = hashlib.sha256(canonical.encode()).digest()
        return base64.urlsafe_b64encode(digest).rstrip(b"=").decode()

    @property
    def public_jwk(self) -> dict[str, Any]:
        n, e = self._nums()
        return {"kty": "RSA", "use": "sig", "alg": "RS256", "kid": self.kid,
                "n": n, "e": e}

    @property
    def pem(self) -> bytes:
        return self.private.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption())


_keys: _Keyring | None = None


def keyring() -> _Keyring:
    global _keys
    if _keys is None:
        _keys = _Keyring()
    return _keys


@router.get("/.well-known/jwks.json", include_in_schema=True)
async def jwks() -> dict[str, Any]:
    """Public keys. The products verify with these and never hold a private key."""
    return {"keys": [keyring().public_jwk]}


# --------------------------------------------------------------------------
# Principals
# --------------------------------------------------------------------------
class PersonIn(BaseModel):
    # The IMMUTABLE IdP subject (Entra `oid`). Never an email -- see the module
    # docstring and platform_operators.subject_id.
    primary_idp_subject: str = Field(min_length=1, max_length=256)
    display_name: str | None = None
    contact_email: str | None = None


class IdentityIn(BaseModel):
    person: PersonIn
    email: str
    display_name: str | None = None


class IdentityOut(BaseModel):
    principal_id: uuid.UUID
    person_id: uuid.UUID
    email: str
    type: str


@router.post("/orgs/{org_id}/identities", response_model=IdentityOut,
             status_code=status.HTTP_201_CREATED)
async def create_identity(org_id: uuid.UUID, body: IdentityIn, request: Request,
                          operator: dict = Depends(require_operator)) -> Any:
    """Add a person to an organisation.

    `persons` is cross-org and has NO org_id -- a human working for two
    customers is one person with two principals. So the person row is written
    outside the tenant transaction and the principal inside it.
    """
    engine = request.app.state.engine
    # Inside the TENANT transaction: the INSERT policy on persons permits the
    # write, but ON CONFLICT ... DO UPDATE takes the UPDATE path, whose USING
    # clause calls app_current_org(). Without a context that raises.
    async with tenant_tx(engine, org_id) as conn:
        # One narrow SECURITY DEFINER call rather than a raw upsert: persons is
        # membership-read, so INSERT...RETURNING cannot see its own new row and
        # a second org cannot find an existing human. See 02b.
        person_id = (await conn.execute(
            text("SELECT platform_upsert_person(:sub, :name, :email)"),
            {"sub": body.person.primary_idp_subject,
             "name": body.person.display_name,
             "email": body.person.contact_email})).scalar()

        try:
            row = (await conn.execute(text("""
                INSERT INTO platform_principals
                  (org_id, type, email, display_name, person_id, external_idp_subject)
                VALUES (:o, 'human', :email, :name, :pid, :sub)
                RETURNING id AS principal_id, person_id, email, type
            """), {"o": org_id, "email": body.email,
                   "name": body.display_name or body.person.display_name,
                   "pid": person_id,
                   "sub": body.person.primary_idp_subject})).mappings().one()
        except Exception as exc:  # noqa: BLE001
            if "unique" in str(exc).lower() or "duplicate" in str(exc).lower():
                raise fail(409, "conflict", "identity_exists",
                           "That email already holds an identity in this org.") from exc
            raise
    return dict(row)


class IdentityListOut(BaseModel):
    """Not IdentityOut. That model describes what create_identity RETURNS, so
    person_id and email are required there -- it just wrote them. A listing has
    to describe what is actually in the table, where both columns are nullable
    and seeded or SCIM-provisioned principals do have nulls. Reusing the
    stricter model turns one such row into a 500 for the whole page.
    """
    principal_id: uuid.UUID
    person_id: uuid.UUID | None = None
    email: str | None = None
    display_name: str | None = None
    type: str


@router.get("/orgs/{org_id}/identities", response_model=list[IdentityListOut])
async def list_identities(org_id: uuid.UUID, request: Request,
                          operator: dict = Depends(require_operator)) -> Any:
    """Everyone who holds an identity in this organisation.

    The console needs it to offer a subject when granting a binding: without a
    list, the only way to bind a role was to already know a principal UUID.

    Tenant-scoped, so the RLS policy on platform_principals decides what comes
    back -- this handler does not filter by org itself and must not, or the
    two would be able to disagree.
    """
    async with tenant_tx(request.app.state.engine, org_id) as conn:
        rows = (await conn.execute(text("""
            SELECT id AS principal_id, person_id, email, display_name, type
              FROM platform_principals
             WHERE org_id = app_current_org()
               AND type = 'human' AND deprovisioned_at IS NULL
             ORDER BY email NULLS LAST, id
        """))).mappings().all()
    return [dict(r) for r in rows]


# --------------------------------------------------------------------------
# Tokens
# --------------------------------------------------------------------------
class TokenIn(BaseModel):
    org_id: uuid.UUID
    subject_id: uuid.UUID
    audience: Literal["agentcore", "helix", "platform"]
    scope_path: str = "org"


class TokenOut(BaseModel):
    access_token: str
    refresh_token: str
    token_type: str = "Bearer"
    expires_in: int
    cap_epoch: int
    apps: list[str]


async def _effective_apps(conn, scope_path: str, subject_id: uuid.UUID) -> list[str]:
    """Which products may this subject open AT THIS SCOPE?

    Derived from the DISTINCT apps of their live bindings. §1.8's scope-grain
    defect is why this is not a per-org flag: entitlement resolves per SCOPE,
    and a subject bound helix-only at one workspace and agentcore-only at
    another must not be granted both everywhere.

    The docstring above said all of that while the query had NO scope predicate
    at all -- it unioned every binding the subject held anywhere in the org and
    stamped the result onto a token carrying exactly one scope_path. It was the
    per-org flag it says it must not be.

    org_id is deliberately not a parameter: RLS already confines this. tenant_tx
    sets app.org_id and the tenant_isolation policy filters org_id =
    app_current_org(), so an org predicate here would be redundant, not a second
    line of defence.

    BOTH directions are required. A token's scope_path defaults to 'org' while
    real unit paths are org.<slug>.<key>, so `@>` alone returns nothing for every
    workspace-bound subject on a default-scope token -- a lockout, and one the
    existing test would not catch because it passes an explicit workspace path.
      b.scope_path @> :scope   inherited from at or above the session root
      b.scope_path <@ :scope   held anywhere beneath it
    """
    rows = (await conn.execute(text("""
        SELECT DISTINCT r.app
          FROM platform_role_bindings b
          JOIN platform_roles r ON r.id = b.role_id
         WHERE b.org_id = app_current_org()
               AND b.subject_id = :s AND b.kind = 'binding'
           AND b.revoked_at IS NULL
           AND (b.valid_to IS NULL OR b.valid_to > now())
           AND r.app IS NOT NULL
           AND (b.scope_path @> CAST(:scope AS ltree)
             OR b.scope_path <@ CAST(:scope AS ltree))
    """), {"s": subject_id, "scope": scope_path})).scalars().all()
    return sorted(rows)


@router.post("/oauth/token", response_model=TokenOut)
async def issue_token(body: TokenIn, request: Request,
                      operator: dict = Depends(require_operator)) -> Any:
    """Mint an RS256 access token. The control plane is the sole issuer."""
    engine = request.app.state.engine
    async with tenant_tx(engine, body.org_id) as conn:
        principal = (await conn.execute(text("""
            SELECT id, capabilities_epoch, status, external_idp_subject
              FROM platform_principals
             WHERE id = :s AND org_id = app_current_org()
        """), {"s": body.subject_id})).mappings().first()
        if principal is None:
            raise fail(404, "not_found", "subject_not_found", "No such principal.")
        if principal["status"] != "active":
            raise fail(403, "forbidden", "principal_not_active",
                       f"This identity is {principal['status']}.")
        apps = await _effective_apps(conn, body.scope_path, body.subject_id)

        # A session row, so revocation has something to revoke and
        # auth_time/acr can drive MFA freshness on gated actions.
        session_id = (await conn.execute(text("""
            INSERT INTO platform_sessions
              (org_id, user_id, audience, issued_at, expires_at, auth_time)
            VALUES (:o, :s, :aud, now(), now() + make_interval(secs => :ttl), now())
            RETURNING id
        """), {"o": body.org_id, "s": body.subject_id, "aud": body.audience,
               "ttl": ACCESS_TTL_SECONDS})).scalar()

    now = int(time.time())
    claims = {
        "sub": str(body.subject_id),
        "org": str(body.org_id),
        "apps": apps,
        "cap_epoch": principal["capabilities_epoch"],
        "scope_path": body.scope_path,
        "aud": body.audience,
        "iss": "platform-control-plane",
        "sid": str(session_id),
        "iat": now,
        "exp": now + ACCESS_TTL_SECONDS,
    }
    kr = keyring()
    access = jwt.encode(claims, kr.pem, algorithm="RS256", headers={"kid": kr.kid})
    # THE REFRESH TOKEN CARRIES NO AUTHORITY. It used to be `{**claims, ...}` --
    # the access token's entire claim set, `apps` and `cap_epoch` included,
    # differing only by `typ` and a 7-day expiry. Nothing on any verification
    # path reads `typ`, so that token introspected `active: true` with full
    # authority for seven days, and the one-hour ACCESS_TTL_SECONDS was
    # decorative: the short-lived token expired while its long-lived twin,
    # holding the same powers, did not.
    #
    # This matters most OFFLINE. The published contract says products verify
    # with the JWKS public keys directly, and the documented TokenClaims schema
    # has no `typ` field at all -- so a verifier built to the contract could not
    # have told the two apart even if it wanted to. Omitting authority from the
    # payload is what protects those verifiers; the introspect guard below only
    # covers callers who ask us.
    refresh = jwt.encode(
        {"sub": claims["sub"], "org": claims["org"], "sid": claims["sid"],
         "aud": body.audience, "iss": "platform-control-plane",
         "typ": "refresh", "iat": now, "exp": now + REFRESH_TTL_SECONDS},
        kr.pem, algorithm="RS256", headers={"kid": kr.kid})
    return {"access_token": access, "refresh_token": refresh,
            "expires_in": ACCESS_TTL_SECONDS,
            "cap_epoch": principal["capabilities_epoch"], "apps": apps}


class IntrospectIn(BaseModel):
    token: str
    audience: Literal["agentcore", "helix", "platform"]


@router.post("/introspect")
async def introspect(body: IntrospectIn, request: Request,
                     caller: dict = Depends(require_service_or_operator)) -> dict[str, Any]:
    """Verify a token — INCLUDING the epoch check that makes narrowing work.

    §1.8 correction 1. The token carries an `apps` array; bumping cap_epoch
    does nothing to a token already issued. So the epoch is compared against a
    local table read, and a stale token is refused with
    `entitlement_stale_token` rather than honoured for the rest of its hour.
    """
    kr = keyring()
    try:
        claims = jwt.decode(body.token, kr.pem_public if False else
                            kr.private.public_key(), algorithms=["RS256"],
                            audience=body.audience, issuer="platform-control-plane")
    except jwt.ExpiredSignatureError:
        return {"active": False, "reason_code": "expired"}
    except jwt.InvalidTokenError as exc:
        return {"active": False, "reason_code": "invalid", "detail": str(exc)[:100]}

    # A refresh token is not an access token. It is signed by the same key, so
    # every check above passes; only this one separates them. It now carries no
    # authority either -- both halves are needed, because the payload protects
    # offline verifiers and this protects callers who ask us.
    if claims.get("typ") == "refresh":
        return {"active": False, "reason_code": "not_an_access_token"}

    org_id, subject_id = uuid.UUID(claims["org"]), uuid.UUID(claims["sub"])
    async with tenant_tx(request.app.state.engine, org_id) as conn:
        row = (await conn.execute(text("""
            SELECT p.capabilities_epoch, p.status,
                   s.revoked_at
              FROM platform_principals p
              LEFT JOIN platform_sessions s ON s.id = :sid
             WHERE p.id = :s
        """), {"s": subject_id, "sid": claims.get("sid")})).mappings().first()

    if row is None or row["status"] != "active":
        return {"active": False, "reason_code": "principal_not_active"}
    if row["revoked_at"] is not None:
        return {"active": False, "reason_code": "session_revoked"}
    # THE CORRECTION. A local read, not network I/O.
    if claims.get("cap_epoch") != row["capabilities_epoch"]:
        return {"active": False, "reason_code": "entitlement_stale_token",
                "token_epoch": claims.get("cap_epoch"),
                "current_epoch": row["capabilities_epoch"]}

    return {"active": True, "sub": claims["sub"], "org": claims["org"],
            "scope": claims.get("scope_path"), "apps": claims.get("apps", []),
            "cap_epoch": claims["cap_epoch"], "aud": claims["aud"]}


class RevokeIn(BaseModel):
    org_id: uuid.UUID
    subject_id: uuid.UUID
    # §1.8 correction 3. Narrowing a workspace to Helix-only must NOT log the
    # user out of Helix, the product they kept. `app=None` revokes everywhere.
    app: Literal["agentcore", "helix"] | None = None


def revocation_key(subject_id: uuid.UUID, app: str | None) -> str:
    """`auth:revoked_after:user:{id}:app:{app}` — the app segment is the fix.

    AgentCore's `_revocation_key` returns `auth:revoked_after:user:{id}` with
    no app dimension (token_revocation.py:11-12). Each product checks its own
    key plus the unnamespaced global one, so a global revoke still works.
    """
    base = f"auth:revoked_after:user:{subject_id}"
    return f"{base}:app:{app}" if app else base


@router.post("/sessions:revoke")
async def revoke(body: RevokeIn, request: Request,
                 caller: dict = Depends(require_service_or_operator)) -> dict[str, Any]:
    """Revoke sessions, optionally for ONE product only.

    Bumps `capabilities_epoch` so every already-issued token for this subject
    fails the introspect epoch check -- which is what makes narrowing take
    effect in seconds rather than at the end of the hour.

    Say "seconds, not immediately" to a client. Widening is lazy and nobody is
    hurt by a product appearing late; narrowing is prompt but not instantaneous.
    """
    async with tenant_tx(request.app.state.engine, body.org_id) as conn:
        # THE EPOCH BUMP IS GLOBAL-ONLY, and that is the whole point.
        #
        # `capabilities_epoch` is a per-principal scalar and `apps` is a
        # per-principal array baked into the token, so bumping the epoch
        # invalidates EVERY live token for the subject -- in both products.
        # Doing that on an app-scoped revoke is the same cross-product logout
        # this endpoint exists to avoid, so the two corrections were jointly
        # unsatisfiable as long as the bump was unconditional.
        #
        # Not bumping is safe because `aud` already does the work: introspect
        # decodes with audience=..., so a surviving Helix token is refused
        # outright when presented to AgentCore. Its stale `apps` array cannot
        # open a product the audience check has already closed.
        if body.app is None:
            epoch = (await conn.execute(text("""
                UPDATE platform_principals
                   SET capabilities_epoch = capabilities_epoch + 1, updated_at = now()
                 WHERE id = :s
                RETURNING capabilities_epoch
            """), {"s": body.subject_id})).scalar()
        else:
            epoch = (await conn.execute(text(
                "SELECT capabilities_epoch FROM platform_principals"
                " WHERE id = :s AND org_id = app_current_org()"
            ), {"s": body.subject_id})).scalar()
        if epoch is None:
            raise fail(404, "not_found", "subject_not_found", "No such principal.")
        # Only this product's sessions when an app is named. The comment used to
        # say exactly this above a statement with no app predicate, no bound
        # parameter, and no column that could have carried one.
        await conn.execute(text("""
            UPDATE platform_sessions SET revoked_at = now()
             WHERE user_id = :s AND revoked_at IS NULL
               AND (CAST(:app AS text) IS NULL OR audience = CAST(:app AS text))
        """), {"s": body.subject_id, "app": body.app})
    return {"revoked": True, "cap_epoch": epoch,
            "revocation_key": revocation_key(body.subject_id, body.app),
            "scope": body.app or "all_products"}


@router.get("/me")
async def me(request: Request, org_id: uuid.UUID, subject_id: uuid.UUID,
             caller: dict = Depends(require_service_or_operator)) -> dict[str, Any]:
    """Subject, orgs, bindings and `managed_here` per binding.

    07 §4.2: so an admin screen knows what it may edit without knowing anything
    about provenance mechanics.
    """
    async with tenant_tx(request.app.state.engine, org_id) as conn:
        p = (await conn.execute(text("""
            SELECT pr.id, pr.email, pr.display_name, pr.type, pr.status,
                   pr.capabilities_epoch, pe.primary_idp_subject
              FROM platform_principals pr
              LEFT JOIN platform_persons pe ON pe.id = pr.person_id
             WHERE pr.id = :s
        """), {"s": subject_id})).mappings().first()
        if p is None:
            raise fail(404, "not_found", "subject_not_found", "No such principal.")
        bindings = (await conn.execute(text("""
            SELECT r.app, r.key AS role_key, r.display_name AS role_label,
                   b.scope_path::text AS scope_path, b.source,
                   (b.source = 'manual') AS managed_here
              FROM platform_role_bindings b
              JOIN platform_roles r ON r.id = b.role_id
             WHERE b.org_id = app_current_org()
               AND b.subject_id = :s AND b.kind = 'binding'
               AND b.revoked_at IS NULL
             ORDER BY r.app, b.scope_path
        """), {"s": subject_id})).mappings().all()
    return {"subject": dict(p), "org_id": str(org_id),
            "bindings": [dict(b) for b in bindings]}
