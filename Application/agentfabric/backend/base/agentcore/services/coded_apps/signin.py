"""Agent Helix sign-in for coded apps (user decision, 2026-11-05): people open an app with their Agent Helix account,
and nobody needs an Entra account. Agent Fabric is a small OpenID Connect provider (api/coded_app_signin.py) that each
app's built-in sign-in (Container Apps authentication, custom OpenID Connect provider) uses; the access list holds
Agent Helix user ids, and only listed people get a sign-in code.

On when CODED_APPS_SIGNIN_URL is set: the issuer, `<public url>/api/app-signin`. Azure must reach it, so a stack Azure
cannot reach (the laptop) leaves it unset and its apps keep Microsoft sign-in. Any OpenID Connect client works with
the issuer, so the same provider serves an AKS ingress (oauth2-proxy) later.

The client id is the app's entry point (`<app>-<env>`) and its secret is derived from the signing key, so nothing is
stored per app. The signing key lives in Key Vault (KEY_SECRET) and is made on first use.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import os
import time

from jose import JWTError, jwt
from sqlmodel import func, or_, select

from . import azure

PROVIDER = "agenthelix"             # the provider's name in each app's sign-in settings and in its callback path
CALLBACK = f"/.auth/login/{PROVIDER}/callback"
KEY_SECRET = "helix-signin-key"     # Key Vault: the RSA key id_tokens are signed with
CODE_SECONDS = 120
TOKEN_SECONDS = 3600
SESSION = "01:00:00"                # how long an app keeps someone signed in: taking them off the list applies by then

_keys: tuple | None = None          # (private PEM, public PEM, kid, public numbers)


def issuer() -> str | None:
    return os.getenv("CODED_APPS_SIGNIN_URL", "").strip().rstrip("/") or None


def enabled() -> bool:
    return issuer() is not None


async def _key() -> tuple:
    global _keys
    if _keys is None:
        from azure.core.exceptions import ResourceNotFoundError
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric import rsa

        try:
            pem = await azure.get_secret(KEY_SECRET)
        except ResourceNotFoundError:
            # ponytail: two replicas making the first key at once can each keep their own; pre-create it if AF scales out
            await azure.set_secret(KEY_SECRET, rsa.generate_private_key(public_exponent=65537, key_size=2048)
                                   .private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                                  serialization.NoEncryption()).decode())
            pem = await azure.get_secret(KEY_SECRET)
        public = serialization.load_pem_private_key(pem.encode(), password=None).public_key()
        der = public.public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
        _keys = (pem, public.public_bytes(serialization.Encoding.PEM,
                                          serialization.PublicFormat.SubjectPublicKeyInfo).decode(),
                 hashlib.sha256(der).hexdigest()[:16], public.public_numbers())
    return _keys


async def _derived(label: str) -> str:
    pem = (await _key())[0]
    return hmac.new(pem.encode(), label.encode(), hashlib.sha256).hexdigest()


async def client_secret(client_id: str) -> str:
    """The secret an app's sign-in presents for `client_id`; the deploy puts it in the app as `sso-client-secret`."""
    return await _derived(f"client:{client_id}")


async def public_jwk() -> dict:
    _, _, kid, numbers = await _key()

    def b64(i: int) -> str:
        return base64.urlsafe_b64encode(i.to_bytes((i.bit_length() + 7) // 8, "big")).rstrip(b"=").decode()

    return {"kty": "RSA", "use": "sig", "alg": "RS256", "kid": kid, "n": b64(numbers.n), "e": b64(numbers.e)}


async def code(*, user, client_id: str, redirect_uri: str, nonce: str | None) -> str:
    """A one-time code, two minutes long, for the browser to carry back to the app. It holds only the person's own
    name and email, so it is signed but not secret; redeeming it also needs the app's client secret."""
    return jwt.encode({"sub": str(user.id), "email": (user.email or user.username).lower(),
                       "name": user.display_name or user.username, "client_id": client_id,
                       "redirect_uri": redirect_uri, "nonce": nonce, "exp": int(time.time()) + CODE_SECONDS},
                      await _derived("code"), algorithm="HS256")


async def redeem(value: str, client_id: str, redirect_uri: str) -> dict | None:
    """The id_token for a code the app's sign-in presents, or None when the code is not one, expired, or was
    issued to another app or callback."""
    try:
        c = jwt.decode(value, await _derived("code"), algorithms=["HS256"])
    except JWTError:
        return None
    if c.get("client_id") != client_id or c.get("redirect_uri") != redirect_uri:
        return None
    pem, _, kid, _ = await _key()
    now = int(time.time())
    claims = {"iss": issuer(), "sub": c["sub"], "aud": client_id, "iat": now, "exp": now + TOKEN_SECONDS,
              "email": c["email"], "preferred_username": c["email"], "name": c["name"]}
    if c.get("nonce"):
        claims["nonce"] = c["nonce"]
    return {"id_token": jwt.encode(claims, pem, algorithm="RS256", headers={"kid": kid}), "claims": claims}


async def verify(token: str) -> dict | None:
    """The claims of an id_token this provider issued (userinfo), or None."""
    try:
        return jwt.decode(token, (await _key())[1], algorithms=["RS256"], issuer=issuer(),
                          options={"verify_aud": False})
    except JWTError:
        return None


def auth_body(client_id: str, open_paths: list[str]) -> dict:
    """The app's built-in sign-in with Agent Helix as its only provider. Nobody is listed here: the access list is
    checked when a code is handed out."""
    return {"properties": {
        "platform": {"enabled": True},
        "globalValidation": {"unauthenticatedClientAction": "RedirectToLoginPage", "redirectToProvider": PROVIDER,
                             "excludedPaths": open_paths},
        "identityProviders": {"customOpenIdConnectProviders": {PROVIDER: {
            "enabled": True,
            "registration": {"clientId": client_id,
                             "clientCredential": {"clientSecretSettingName": "sso-client-secret"},
                             "openIdConnectConfiguration": {
                                 "wellKnownOpenIdConfiguration": f"{issuer()}/.well-known/openid-configuration"}},
            "login": {"nameClaimType": "email", "scopes": ["openid", "email", "profile"]},
        }}},
        "login": {"preserveUrlFragmentsForLogins": True,
                  "cookieExpiration": {"convention": "FixedTime", "timeToExpiration": SESSION}},
    }}


async def person(session, email: str) -> str | None:
    """Whom an access-list email names: an active Agent Helix account's id, or with Microsoft sign-in the Entra
    object id. None when there is nobody to name."""
    if not enabled():
        return await azure.find_user(email)
    from agentcore.services.database.models.user.model import User

    user = (await session.exec(select(User).where(
        or_(func.lower(User.email) == email, func.lower(User.username) == email),
        User.is_active.is_(True), User.deleted_at.is_(None)))).first()
    return str(user.id) if user else None


def not_found(email: str) -> str:
    if enabled():
        return f"No active Agent Helix account uses {email}; they need to sign up first."
    return f"{email} is not a user in the apps' Entra tenant; invite them as a guest first."
