"""Agent Helix sign-in for coded apps: the OpenID Connect provider each app's built-in sign-in uses
(services/coded_apps/signin.py says why and when it is on).

    GET  /api/app-signin/.well-known/openid-configuration
    GET  /api/app-signin/jwks
    GET  /api/app-signin/authorize   the browser: signed in to Agent Helix (or sent to sign in first) and on the app's
                                     access list for that environment -> back to the app with a one-time code
    POST /api/app-signin/token       the app's sign-in, server to server: code + client secret -> id_token
    GET  /api/app-signin/userinfo
"""
from __future__ import annotations

import base64
import binascii
import hmac
from html import escape
from urllib.parse import parse_qsl, unquote_plus, urlencode

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from sqlmodel import select

from agentcore.api.utils import DbSession
from agentcore.services.auth.utils import get_current_user_by_jwt
from agentcore.services.coded_apps import signin
from agentcore.services.database.models.coded_app.model import CodedApp, CodedAppAccess, CodedAppDeployment

router = APIRouter(prefix="/app-signin", tags=["Coded apps sign-in"])

ENVIRONMENTS = ("dev", "uat", "prod")
NO_STORE = {"Cache-Control": "no-store"}


def _issuer() -> str:
    if not signin.enabled():
        raise HTTPException(status_code=404, detail="Not Found")
    return signin.issuer()


def _page(status: int, title: str, text: str) -> HTMLResponse:
    return HTMLResponse(f"<!doctype html><meta charset=utf-8><title>{escape(title)}</title>"
                        f"<body style='font-family:system-ui,sans-serif;max-width:38rem;margin:4rem auto;padding:0 1rem'>"
                        f"<h2>{escape(title)}</h2><p>{escape(text)}</p></body>", status_code=status, headers=NO_STORE)


@router.get("/.well-known/openid-configuration")
async def discovery():
    iss = _issuer()
    return {"issuer": iss, "authorization_endpoint": f"{iss}/authorize", "token_endpoint": f"{iss}/token",
            "userinfo_endpoint": f"{iss}/userinfo", "jwks_uri": f"{iss}/jwks",
            "response_types_supported": ["code"], "subject_types_supported": ["public"],
            "id_token_signing_alg_values_supported": ["RS256"], "scopes_supported": ["openid", "email", "profile"],
            "token_endpoint_auth_methods_supported": ["client_secret_post", "client_secret_basic"],
            "claims_supported": ["sub", "email", "name", "preferred_username"]}


@router.get("/jwks")
async def jwks():
    _issuer()
    return {"keys": [await signin.public_jwk()]}


async def _entry(session, client_id: str) -> tuple | None:
    """(app, environment, callback) for a client id `<app>-<env>`: the callback is the one address codes go to."""
    name, _, env = client_id.rpartition("-")
    if env not in ENVIRONMENTS or not name:
        return None
    app = (await session.exec(select(CodedApp).where(CodedApp.name == name, CodedApp.status != "deleted"))).first()
    if app is None:
        return None
    dep = (await session.exec(select(CodedAppDeployment).where(
        CodedAppDeployment.app_id == app.id, CodedAppDeployment.environment == env,
        CodedAppDeployment.url.is_not(None)).order_by(CodedAppDeployment.created_at.desc()))).first()
    return (app, env, f"{dep.url}{signin.CALLBACK}") if dep else None


async def _signed_in(request: Request, session):
    """The Agent Helix account this browser is signed in with, or None."""
    token = request.cookies.get("access_token_ag")
    if not token:
        return None
    try:
        user = await get_current_user_by_jwt(token, session)
    except HTTPException:
        return None
    return user if user.is_active and user.deleted_at is None else None


@router.get("/authorize")
async def authorize(request: Request, session: DbSession):
    _issuer()
    p = dict(request.query_params)
    again = p.pop("again", None)
    if "q" in p:   # back from Agent Helix sign-in: the original request, in hex so no decoding on the way changes it
        try:
            p = dict(parse_qsl(bytes.fromhex(p["q"]).decode()))
        except (ValueError, UnicodeDecodeError):
            p = {}
    entry = await _entry(session, p.get("client_id", ""))
    # Checked before anything redirects: an unknown callback must never receive a code or an error.
    if entry is None or p.get("redirect_uri") != entry[2]:
        return _page(400, "This sign-in link is not valid", "Open the app from its own address and try again.")
    app, env, callback = entry
    if p.get("response_type") != "code":
        return RedirectResponse(f"{callback}?{urlencode({'error': 'unsupported_response_type', 'state': p.get('state', '')})}",
                                status_code=302)
    user = await _signed_in(request, session)
    if user is None:
        if again:   # the sign-in page sent them back still signed out: say so rather than loop
            return _page(401, "Sign-in did not complete",
                         "Sign in to Agent Helix in this browser, then open the app again.")
        here = "/api/app-signin/authorize?" + urlencode({"q": urlencode(p).encode().hex(), "again": "1"})
        return RedirectResponse("/#/signin?" + urlencode({"next": here}), status_code=302, headers=NO_STORE)
    listed = (await session.exec(select(CodedAppAccess).where(
        CodedAppAccess.app_id == app.id, CodedAppAccess.environment == env,
        CodedAppAccess.object_id == str(user.id)))).first()
    if listed is None:
        return _page(403, f"You do not have access to {app.name} ({env.upper()})",
                     f"You are signed in to Agent Helix as {user.email or user.username}. Ask the app's owner to add "
                     f"you under Settings, Who can sign in ({env.upper()}).")
    code = await signin.code(user=user, client_id=p["client_id"], redirect_uri=callback, nonce=p.get("nonce"))
    return RedirectResponse(f"{callback}?{urlencode({'code': code, 'state': p.get('state', '')})}",
                            status_code=302, headers=NO_STORE)


@router.post("/token")
async def token(request: Request):
    _issuer()
    form = await request.form()
    client_id, secret = str(form.get("client_id", "")), str(form.get("client_secret", ""))
    auth = request.headers.get("authorization", "")
    if auth[:6].lower() == "basic ":   # client_secret_basic: both parts form-encoded first (RFC 6749 2.3.1)
        try:
            raw_id, _, raw_secret = base64.b64decode(auth[6:].strip()).decode().partition(":")
            client_id, secret = unquote_plus(raw_id), unquote_plus(raw_secret)
        except (ValueError, binascii.Error, UnicodeDecodeError):
            client_id = secret = ""
    if not client_id or not hmac.compare_digest(secret.encode(), (await signin.client_secret(client_id)).encode()):
        return JSONResponse({"error": "invalid_client"}, status_code=401, headers=NO_STORE)
    issued = None
    if form.get("grant_type") == "authorization_code":
        issued = await signin.redeem(str(form.get("code", "")), client_id, str(form.get("redirect_uri", "")))
    if issued is None:
        return JSONResponse({"error": "invalid_grant"}, status_code=400, headers=NO_STORE)
    return JSONResponse({"access_token": issued["id_token"], "id_token": issued["id_token"], "token_type": "Bearer",
                         "expires_in": signin.TOKEN_SECONDS}, headers=NO_STORE)


@router.get("/userinfo")
async def userinfo(request: Request):
    _issuer()
    auth = request.headers.get("authorization", "")
    claims = await signin.verify(auth[7:].strip()) if auth[:7].lower() == "bearer " else None
    if claims is None:
        return JSONResponse({"error": "invalid_token"}, status_code=401, headers={"WWW-Authenticate": "Bearer"})
    return {k: claims[k] for k in ("sub", "email", "name", "preferred_username") if k in claims}
