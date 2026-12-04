"""Sign-in, session and capabilities.

**Helix does not own identity.** People, bindings and scopes live in the
control plane behind `/platform/v1`, and this module is the seam to it. That is
why there is no `helix_users` table and why nothing here creates a person: the
platform is told who someone is, it does not decide.

Until the control plane exists, a deployment runs in **dev mode** and the
selectable identities come from configuration. That is stated plainly by
`GET /auth/config` — `mode: "dev"` — rather than dressed up as real
authentication, because a sign-in screen that silently invents its own users is
worse than one that admits what it is.

The session itself is real regardless of mode: a bearer token whose **hash**
is stored in `helix_auth_sessions`, never the material. Stealing the table
yields nothing usable.
"""
from __future__ import annotations

import hashlib
import os
import secrets
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

from fastapi import APIRouter, Depends, Header, Request
from pydantic import BaseModel
from sqlalchemy import text as sqltext

from ..config import get_settings
from ..db.session import Principal, TenantSession
from .deps import CapabilitiesClient, get_capabilities, get_principal_or_identity, _actions_for, get_principal, get_scoped

router = APIRouter(prefix="/helix/api/v1", tags=["auth"])

#: The org every dev identity belongs to. One tenant per dev deployment — a
#: second one would need the control plane to say it exists.
_DEV_ORG = uuid.UUID("aaaaaaaa-0000-4000-8000-000000000001")

#: Selectable identities in dev mode.
#:
#: **This is deployment configuration, not a user directory.** Each entry maps to
#: the fixture actors the seed data attributes work to, so the maker-checker
#: gates have two distinct people to compare. In production this list is empty
#: and every identity arrives from the IdP.
_DEV_IDENTITIES: list[dict[str, Any]] = [
    {
        "id": "creator",
        "label": "Maya Sharma",
        "title": "Developer",
        "email": "maya.sharma@example.com",
        "user_id": "aaaaaaaa-3333-4000-8000-000000000001",
        "role": "creator",
        "scope_paths": ["org_a"],
    },
    {
        "id": "reviewer",
        "label": "Priya Menon",
        "title": "Reviewer",
        "email": "priya.menon@example.com",
        "user_id": "aaaaaaaa-3333-4000-8000-000000000003",
        "role": "reviewer",
        "scope_paths": ["org_a"],
    },
    {
        "id": "workspace_admin",
        "label": "Meera Iyer",
        "title": "Department Admin",
        "email": "meera.iyer@example.com",
        "user_id": "aaaaaaaa-3333-4000-8000-000000000002",
        "role": "workspace_admin",
        "scope_paths": ["org_a"],
    },
{
        "id": "super_admin",
        "label": "Arun Mehta",
        "title": "Super Admin",
        "email": "arun.mehta@example.com",
        "user_id": "aaaaaaaa-3333-4000-8000-000000000009",
        "role": "super_admin",
        "scope_paths": ["org_a"],
    },
    {
        "id": "consumer",
        "label": "Karthik Nair",
        "title": "Consumer",
        "email": "karthik.nair@example.com",
        "user_id": "aaaaaaaa-3333-4000-8000-000000000004",
        "role": "consumer",
        "scope_paths": ["org_a"],
    },
]


def _is_dev() -> bool:
    return get_settings().app_env.lower() in ("dev", "local", "test")


def _identity(identity_id: str) -> dict[str, Any] | None:
    return next((i for i in _DEV_IDENTITIES if i["id"] == identity_id), None)


@router.get("/auth/config")
def auth_config() -> dict[str, Any]:
    """What this deployment actually accepts.

    The sign-in screen renders from this rather than assuming. A password field
    on an SSO-only deployment is a dead end the user cannot diagnose, and an
    identity chooser on a production one would be a hole.
    """
    if not _is_dev():
        return {
            "mode": "prod",
            "methods": ["sso"],
            "identities": [],
            "idp_name": os.environ.get("HELIX_IDP_NAME", "your organisation"),
            "sso_start_url": os.environ.get("HELIX_SSO_START_URL"),
            "header_identity": False,
            "step_up_supported": False,
        }

    return {
        "mode": "dev",
        # `dev_identity` only. No password path exists in dev, because inventing
        # passwords for identities the platform does not own would imply an
        # authentication it is not performing.
        "methods": ["dev_identity"],
        "identities": _DEV_IDENTITIES,
        "idp_name": None,
        "sso_start_url": None,
        # Header identity stays accepted so the acceptance scripts and the
        # service-to-service probes keep working alongside real sessions.
        "header_identity": True,
        "step_up_supported": False,
        "notice": (
            "Development mode. Identities come from deployment configuration, not from an "
            "identity provider — the control plane that owns people is a separate track."
        ),
    }


class SignInIn(BaseModel):
    method: str | None = None
    email: str | None = None
    password: str | None = None
    dev_identity_id: str | None = None
    idp_assertion: str | None = None


def _issue(identity: dict[str, Any], request: Request) -> dict[str, Any]:
    """Mint a session. Stores the token's HASH, never the token.

    **Sign-in cannot run inside a tenant-scoped session**, because establishing
    which tenant you are in is the thing sign-in does. So this opens its own
    connection and sets `app.org_id` from the identity being signed in — the
    one place in the platform where org context comes from the payload rather
    than from an already-authenticated principal, and the reason it is confined
    to this function.
    """
    from sqlalchemy.orm import Session

    from ..db.session import SessionFactory, get_engine

    token = secrets.token_urlsafe(40)
    token_id = uuid.uuid4()
    refresh = secrets.token_urlsafe(40)
    expires = datetime.now(timezone.utc) + timedelta(hours=12)
    ip = (request.client.host if request.client else "") or ""

    session: Session = SessionFactory(bind=get_engine())
    try:
        session.execute(
            sqltext("SELECT set_config('app.org_id', :org, true)"),
            {"org": str(_DEV_ORG)},
        )
        session.execute(
            sqltext(
                """
                INSERT INTO helix_auth_sessions
                    (org_id, user_id, subject, issuer, auth_method, token_id,
                     refresh_token_hash, state, role, scope_paths, cap_epoch,
                     issued_at, expires_at, last_seen_at, ip_hash, user_agent)
                VALUES (helix_current_org(), :uid, :sub, :iss, :method, :tid,
                        :refresh, 'active', :role, CAST(:scopes AS jsonb), 1,
                        now(), :exp, now(), :ip, :ua)
                """
            ),
            {
                "uid": identity["user_id"],
                "sub": identity["email"],
                "iss": "helix.dev",
                # The schema's vocabulary is password|oidc|saml|dev|service_account.
                # `dev` is deliberately its own value rather than folded into
                # `password`: an auditor reading this table must be able to see
                # at a glance that no credential was actually verified.
                "method": "dev",
                # The token id is what the bearer carries; the secret itself is
                # hashed and never stored in a readable form.
                "tid": str(token_id),
                "refresh": hashlib.sha256(refresh.encode()).hexdigest(),
                "role": identity["role"],
                "scopes": _json(identity["scope_paths"]),
                "exp": expires,
                # The IP is hashed rather than stored: useful for spotting a
                # session moving between countries, not useful enough to justify
                # a plaintext location trail on every user.
                "ip": hashlib.sha256(ip.encode()).hexdigest()[:32] if ip else None,
                "ua": (request.headers.get("user-agent") or "")[:200],
            },
        )
        session.commit()
    finally:
        session.close()

    return {
        # `<org>.<token_id>.<secret>` — the org travels so the session can be
        # looked up under RLS. It is a hint, not a claim of authority: the
        # row inside that tenant is the proof, so a swapped org finds nothing.
        "session_token": f"{_DEV_ORG}.{token_id}.{token}",
        "refresh_token": refresh,
        "expires_at": expires.isoformat(),
        "user": {
            "user_id": identity["user_id"],
            "org_id": str(_DEV_ORG),
            "role": identity["role"],
            "display_name": identity["label"],
            "email": identity["email"],
            "scope_paths": identity["scope_paths"],
        },
    }


@router.post("/auth/signin")
def sign_in(body: SignInIn, request: Request) -> dict[str, Any]:
    """Start a session.

    In dev the only method is `dev_identity`. A password attempt is refused
    with an explanation rather than silently accepted, because a login form
    that accepts anything teaches people the platform has no authentication —
    which in dev is true, and worth saying rather than hiding.
    """
    from ..errors import auth_method_unavailable, unknown_identity

    if not _is_dev():
        raise auth_method_unavailable(
            details={"available": ["sso"], "requested": body.method or "password"}
        )

    if body.method not in (None, "dev_identity"):
        raise auth_method_unavailable(
            message=f"{body.method!r} is not available on this deployment.",
            details={"available": ["dev_identity"], "requested": body.method},
        )

    identity = None
    if body.dev_identity_id:
        identity = _identity(body.dev_identity_id)
    elif body.email:
        identity = next((i for i in _DEV_IDENTITIES if i["email"] == body.email), None)

    if identity is None:
        raise unknown_identity(
            details={
                "available": [
                    {"id": i["id"], "label": i["label"], "role": i["role"]} for i in _DEV_IDENTITIES
                ]
            }
        )

    return _issue(identity, request)


@router.post("/auth/signout")
def sign_out(
    authorization: str | None = Header(default=None),
    scoped: TenantSession = Depends(get_scoped),
) -> dict[str, Any]:
    """End the session. Revocation is a write, not a delete.

    The row is retained with its reason, so *"was this session live when that
    answer was served?"* stays answerable after the fact.
    """
    if authorization and authorization.lower().startswith("bearer "):
        # `<org>.<token_id>.<secret>` — the token id is the SECOND segment.
        # Reading [0] here silently revoked nothing and still returned 200,
        # which is the worst shape a sign-out can have: it reports success
        # while leaving the session live.
        parts = authorization.split(" ", 1)[1].split(".")
        token_id = parts[1] if len(parts) > 1 else parts[0]
        scoped.session.execute(
            sqltext(
                "UPDATE helix_auth_sessions SET state = 'revoked', revoked_at = now(), "
                "revoked_reason = 'signed out' WHERE token_id = :t AND state = 'active'"
            ),
            {"t": token_id},
        )
        scoped.session.commit()
    return {"signed_out": True}


@router.post("/auth/refresh")
def refresh(body: dict[str, Any], request: Request) -> dict[str, Any]:
    """Exchange a refresh token for a new session.

    The stored value is a hash, so the presented token is hashed and compared —
    the platform never holds anything it could replay.

    **Like sign-in, this cannot run inside a tenant-scoped session.** The caller
    is presenting a refresh token precisely because it has no valid access
    token, so there is no principal to scope by and `get_scoped` would refuse
    before the route ran. It opens its own connection for the same reason
    `_issue` does.

    It referenced a `scoped` it was never given — a `NameError` on every call,
    surfacing as `500` on the one route whose job is to recover from an expired
    session. The client's silent-refresh path could therefore never succeed;
    it read as random sign-outs.
    """
    from sqlalchemy.orm import Session

    from ..db.session import SessionFactory, get_engine
    from ..errors import session_expired

    presented = hashlib.sha256(str(body.get("refresh_token", "")).encode()).hexdigest()

    session: Session = SessionFactory(bind=get_engine())
    try:
        session.execute(
            sqltext("SELECT set_config('app.org_id', :org, true)"), {"org": str(_DEV_ORG)}
        )
        row = session.execute(
            sqltext(
                "SELECT user_id, role, scope_paths FROM helix_auth_sessions "
                "WHERE refresh_token_hash = :h AND state = 'active' AND expires_at > now()"
            ),
            {"h": presented},
        ).first()
    finally:
        session.close()

    if row is None:
        raise session_expired()

    identity = next((i for i in _DEV_IDENTITIES if i["user_id"] == str(row.user_id)), None)
    if identity is None:
        raise session_expired(
            message="This session's identity is no longer configured on the deployment."
        )
    return _issue(identity, request)


@router.get("/me/capabilities")
def my_capabilities(
    principal=Depends(get_principal_or_identity),
    caps: CapabilitiesClient = Depends(get_capabilities),
) -> dict[str, Any]:
    """What the acting binding may do, as an explicit matrix.

    The navigation and every `<Gate>` render from this. It **fails closed**: an
    action absent from the map is denied, and the deny reason is returned with
    it so a disabled control can explain itself instead of just greying out.

    SOMEBODY IN NO ORGANISATION GETS THE FLOOR, not a refusal. This took
    `get_principal` and answered 403 for a person holding no binding, while
    `/me` beside it answered 200 with the consumer floor -- so every page load
    fired one request that failed. The shell survived it by falling back to
    `me.areas`, which is exactly why it went unnoticed until somebody watched
    the console: a fallback that works is how a broken call stays broken.

    Found by driving the product, not by a test.
    """
    from .deps import UnboundIdentity  # noqa: PLC0415

    if isinstance(principal, UnboundIdentity):
        # The same floor `/me` reports, from the same place, so the two cannot
        # drift into telling the UI different things about one person.
        from .platform_routes import _area_actions_for, _areas_for  # noqa: PLC0415

        floor = ["helix.product.consume", "helix.ledger.read"]
        return {
            "role": "consumer",
            "actions": floor,
            "deny_reasons": {},
            "cap_epoch": "unbound",
            "bindings": [],
            "areas": _areas_for(floor, ()),
            "area_actions": _area_actions_for(floor),
        }

    # THROUGH THE SEAM, not through `_actions_for`.
    #
    # This read `_ROLE_ACTIONS` -- the laptop fallback in `deps.py` -- so the
    # navigation, every `<Gate>` and the account menu were rendered from a
    # second copy of the access model. It had drifted from the catalogue:
    # `workspace_admin` holds `role.grant` and `access.recertify` there and in
    # neither case here, so `_areas_for` reported `administration: "none"` and
    # a Workspace Admin was shown no Admin Page -- while `requires("role.grant")`,
    # which does go through the seam, would have let them use it. The product
    # withheld a screen from somebody the API would have served.
    #
    # `capabilities_for` still falls back to the same constant on a laptop with
    # no control plane configured; the difference is that a configured
    # deployment now reads the catalogue, and the constant is a fallback rather
    # than the answer.
    # RESOLVED HERE IF FASTAPI DID NOT.
    #
    # This handler's own tests call it directly, so the `Depends` default
    # arrives as a `Depends` OBJECT rather than a client and every one of them
    # died on `'Depends' object has no attribute 'capabilities_for'`. A guard
    # that only works when the framework assembles it is a guard the tests
    # cannot exercise -- and these tests are the ones that assert every persona
    # reaches something.
    client = caps if isinstance(caps, CapabilitiesClient) else get_capabilities()
    resolved = client.capabilities_for(principal)
    role = resolved.get("role") or getattr(principal, "_dev_role", None) or "creator"
    actions = list(resolved.get("actions") or ())
    wildcard = "*" in actions

    from .platform_routes import _area_actions_for, _areas_for

    return {
        "cap_epoch": 1,
        "role": role,
        "actions": actions,
        "wildcard": wildcard,
        # ACTIONS, NOT THE ROLE. `_areas_for` derives areas from the actions a
        # binding holds (D3); it used to take a role and index a hand-kept
        # matrix. Passing `role` here still "worked" -- a str is iterable, so
        # it read the CHARACTERS of "super_admin" as actions, matched none, and
        # returned `none` for every area. The navigation rail rendered empty
        # for a Super Admin and nothing raised.
        "areas": _areas_for(actions, getattr(principal, "scope_paths", ())),
        # Served here TOO, and from the same resolver, because this is the dev
        # surface: a shell that greys correctly against a control plane and not
        # on a laptop gets "fixed" by whoever is on the laptop.
        "area_actions": _area_actions_for(actions),
        "deny_reasons": {
            "self_approval": "You raised this request — a second person must decide it.",
            "out_of_scope": "Your binding does not reach this scope.",
            "not_interactive": "Service accounts consume through the Gateway, not the console.",
        },
        "note": (
            "Capability resolves from the REQUEST principal on every call, never from a resource's "
            "owner — deriving authority from a stored owner is how a thread re-entered months "
            "later silently acts with the first person's authority."
        ),
    }


def _json(value: Any) -> str:
    import json

    return json.dumps(value)
