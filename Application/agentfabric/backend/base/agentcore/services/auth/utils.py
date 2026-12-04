import base64
import hashlib
import random
import secrets
import warnings
from collections.abc import Coroutine
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING, Annotated
from uuid import UUID

from cryptography.fernet import Fernet
from fastapi import Depends, HTTPException, Security, WebSocketException, status, Request
from fastapi.security import APIKeyHeader, APIKeyQuery,HTTPBearer, OAuth2PasswordBearer
from jose import JWTError, jwt
from loguru import logger
from sqlalchemy.exc import IntegrityError
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession
from starlette.websockets import WebSocket

from agentcore.services.database.models.user.crud import (
    get_user_by_id,
    get_user_by_username,
    update_user_last_login_at,
)
from agentcore.services.database.models.user.model import User, UserRead
from agentcore.services.deps import get_db_service, get_session, get_settings_service
from agentcore.services.settings.service import SettingsService
from agentcore.services.auth.permissions import get_permissions_for_role

# API key to Azure Key Vault

# tokenUrl is documentation for Swagger's Authorize button, not a route
# this service serves. AgentCore stopped issuing tokens when identity
# moved; the control plane does it.
oauth2_login = OAuth2PasswordBearer(
    tokenUrl="/platform/v1/auth/login", auto_error=False)
# HTTPBearer scheme — allows pasting a raw access token in Swagger's Authorize dialog
http_bearer = HTTPBearer(auto_error=False, description="Paste your access_token_ag value here")
API_KEY_NAME = "x-api-key"

api_key_query = APIKeyQuery(name=API_KEY_NAME, scheme_name="API key query", auto_error=False)
api_key_header = APIKeyHeader(name=API_KEY_NAME, scheme_name="API key header", auto_error=False)

MINIMUM_KEY_LENGTH = 32
def require_permission(action: str):
    async def permission_dependency(current_user: User = Depends(get_current_active_user)):
        allowed_actions = await get_permissions_for_role(current_user.role)
        if action not in allowed_actions:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"User {current_user.username} lacks permission: {action}"
            )
        return current_user
    return permission_dependency

def _validate_service_api_key(api_key: str) -> User | None:
    """Validate an x-api-key as a backend service-to-service key.

    Used by the region-gateway to call dashboard endpoints on remote regions.
    Returns a synthetic User with role='root' so dashboard role checks pass.
    Returns None if the key doesn't match (caller should try other auth methods).
    """
    settings_service = get_settings_service()
    expected_key = getattr(settings_service.settings, "backend_service_api_key", "")
    if not expected_key or not api_key:
        return None
    if not secrets.compare_digest(api_key, expected_key):
        return None

    # Return a synthetic service user — not persisted in DB.
    # role='root' allows it to pass dashboard role checks.
    return User(
        id=UUID("00000000-0000-0000-0000-000000000000"),
        username="__region_gateway_service__",
        email=None,
        password="",
        is_active=True,
        is_superuser=True,
        role="root",
    )


async def api_key_security(
    query_param: Annotated[str, Security(api_key_query)],
    header_param: Annotated[str, Security(api_key_header)],
) -> UserRead | None:
    """API key security - currently disabled for user API keys."""
    # User API key authentication disabled — migrating to Azure Key Vault
    raise HTTPException(
        status_code=status.HTTP_403_FORBIDDEN,
        detail="API key authentication is currently disabled. Will be migrated to Azure Key Vault.",
    )


async def ws_api_key_security(
    api_key: str | None,
) -> UserRead:
    """WebSocket API key security - currently disabled, migrating to Azure Key Vault."""
    raise WebSocketException(
        code=status.WS_1008_POLICY_VIOLATION,
        reason="API key authentication is currently disabled. Will be migrated to Azure Key Vault.",
    )


async def get_current_user(
    token: Annotated[str, Security(oauth2_login)],
    bearer: Annotated[object | None, Security(http_bearer)],
    query_param: Annotated[str, Security(api_key_query)],
    header_param: Annotated[str, Security(api_key_header)],
    db: Annotated[AsyncSession, Depends(get_session)],
    request: Request,
) -> User:
     # 1. Try OAuth2 password-flow token (Swagger's Authorize button)
    if token:
        return await get_current_user_by_jwt(token, db)

    # 1b. THE COOKIE THE CONTROL PLANE ACTUALLY SETS.
    #
    # This comment used to say "from Swagger login or cookie", but neither
    # OAuth2PasswordBearer nor HTTPBearer reads a cookie -- both read the
    # Authorization header. So a browser that signed in through the control
    # plane arrived here with `access_token_ag` in its cookie jar and no
    # header, got 401, and the SPA bounced straight back to the sign-in page:
    # a login loop with a perfectly valid token in the request.
    #
    # `access_token_ag` is AgentCore's OWN cookie name, kept deliberately when
    # identity moved so existing sessions were not signed out, and the
    # WebSocket path below has always read it. This makes the HTTP path agree
    # with the WebSocket one rather than inventing a new mechanism.
    #
    # The cookie is HttpOnly and SameSite=Lax (app/api/auth.py:_set_cookies),
    # so this does not widen CSRF exposure beyond what the product had before
    # the cutover, when this same cookie was the only credential.
    cookie_token = request.cookies.get("access_token_ag")
    if cookie_token:
        return await get_current_user_by_jwt(cookie_token, db)

    # 2. Try HTTPBearer token (pasted in Swagger Authorize → Bearer)
    if bearer and hasattr(bearer, "credentials") and bearer.credentials:
        return await get_current_user_by_jwt(bearer.credentials, db)

    # 3. Try service-to-service API key (region-gateway → backend)
    raw_api_key = header_param or query_param
    if raw_api_key:
        service_user = _validate_service_api_key(raw_api_key)
        if service_user:
            # DECO-10 / Gate G4 · ENFORCED. The key is valid; that decides WHO,
            # not WHAT. It resolves to User(role="root", is_superuser=True) and
            # is validated here, on the GENERIC dependency, so before this check
            # existed one static shared secret administered all 332 routes that
            # depend on `get_current_user` -- not the six the region-gateway
            # actually calls.
            #
            # The scope is read off the gateway rather than sampled; see
            # `service_key_scope`. Observation continues because the interesting
            # signal has moved: it is now what the key is DENIED.
            from agentcore.services.auth.service_key_observer import (
                record_service_key_use,
            )
            from agentcore.services.auth.service_key_scope import is_in_scope

            record_service_key_use(request)
            if not is_in_scope(request.method, request.url.path):
                # ERROR, not a warning. Either a caller nobody knew about has
                # been relying on administrator reach, or the key has leaked and
                # is being tried elsewhere. Both need a person, and the log line
                # carries what a person needs to tell them apart.
                logger.error(
                    "service key refused outside its scope: {} {} -- if this is "
                    "a legitimate caller, add it to ALLOWED_PREFIXES in "
                    "services/auth/service_key_scope.py; if it is not, the key "
                    "has leaked and must be rotated",
                    request.method, request.url.path,
                )
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail=("This service key is not authorised for this "
                            "endpoint."),
                )
            return service_user

    raise HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Could not validate credentials",
        headers={"WWW-Authenticate": "Bearer"},
    )


async def get_current_user_by_jwt(
    token: str,
    db: AsyncSession,
) -> User:
    """Verify a control-plane token and return the local user it names.

    THE CUTOVER LIVES HERE. AgentCore used to sign its own HS256 tokens with
    SECRET_KEY and look the user up by the `sub` claim. Login, signup and SSO
    now belong to the control plane, which is the sole issuer for both
    products, so this verifies RS256 against its published JWKS instead.

    This is the ONLY place a user token is decoded, which is why the move is
    one function rather than a sweep: all ~460 guarded routes reach their user
    through `get_current_user`, and `get_current_user` reaches it through here.

    Service-to-service API keys are unaffected -- they take the separate
    `_validate_service_api_key` path in get_current_user and never arrive here.
    """
    from agentcore.services.auth.platform_identity import (
        resolve_local_user,
        verify_platform_token,
    )

    if isinstance(token, Coroutine):
        token = await token

    claims = await verify_platform_token(token)

    # A refresh token is a credential for GETTING a credential. Both are RS256
    # and both verify against the same key; only `typ` separates them, so it is
    # checked rather than assumed -- otherwise a seven-day refresh token calls
    # every endpoint a ten-minute access token can.
    if claims.get("typ") == "refresh":
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="A refresh token cannot be used to call the API.",
            headers={"WWW-Authenticate": "Bearer"},
        )

    # THE CONTROL PLANE'S SIGN-OUT APPLIES HERE.
    #
    # Checked before `resolve_local_user`, which PROVISIONS a row on first
    # sight -- a recalled token must not create an AgentCore user on its way to
    # being refused.
    #
    # This is the path the check belonged on all along. AgentCore already had
    # `is_user_token_revoked`, and it was wired into `create_refresh_token`,
    # which has no route -- so the machinery existed, was correct, and could
    # never fire. Every guarded route reaches its user through the function you
    # are reading; this is the only place a user token is decoded.
    from agentcore.services.auth.token_revocation import is_platform_token_revoked

    from agentcore.services.auth.token_revocation import RevocationUnavailable

    try:
        recalled = await is_platform_token_revoked(
            claims.get("sub"), claims.get("sid"), claims.get("iat")
        )
    except RevocationUnavailable as exc:
        # 503, NEVER 401. Reached only when AUTH_REVOCATION_REQUIRED=true: the
        # deployment has said a missed revocation is worse than an outage, so
        # the honest answer is "cannot verify", not "your credential is wrong".
        # Same choice the control plane makes on the same failure.
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Cannot verify session status. Try again shortly.",
        ) from exc

    if recalled:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="That session has been ended. Sign in again.",
            headers={"WWW-Authenticate": "Bearer"},
        )

    user = await resolve_local_user(claims, db)

    if not user.is_active:
        logger.info("User is inactive.")
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="User not found or is inactive.",
            headers={"WWW-Authenticate": "Bearer"},
        )

    # Account expiry is AgentCore's own rule and survives the move: the control
    # plane authenticates the human, this decides whether the account is still
    # allowed to be used.
    if user.expires_at is not None:
        now = datetime.now(timezone.utc)
        expires_at = user.expires_at if user.expires_at.tzinfo else user.expires_at.replace(tzinfo=timezone.utc)
        if now >= expires_at:
            user.is_active = False
            db.add(user)
            await db.commit()
            logger.info(f"User {user.username} account has expired, auto-deactivated.")
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="User account has expired.",
                headers={"WWW-Authenticate": "Bearer"},
            )

    return user


async def get_current_user_for_websocket(
    websocket: WebSocket,
    db: AsyncSession,
) -> User | UserRead:
    token = websocket.cookies.get("access_token_ag") or websocket.query_params.get("token")
    if token:
        user = await get_current_user_by_jwt(token, db)
        if user:
            return user

    api_key = (
        websocket.query_params.get("x-api-key")
        or websocket.query_params.get("api_key")
        or websocket.headers.get("x-api-key")
        or websocket.headers.get("api_key")
    )
    if api_key:
        user_read = await ws_api_key_security(api_key)
        if user_read:
            return user_read

    raise WebSocketException(
        code=status.WS_1008_POLICY_VIOLATION, reason="Missing or invalid credentials (cookie, token or API key)."
    )


async def get_current_active_user(current_user: Annotated[User, Depends(get_current_user)]):
    if not current_user.is_active:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Inactive user")
    return current_user


async def get_current_active_superuser(current_user: Annotated[User, Depends(get_current_user)]) -> User:
    if not current_user.is_active:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Inactive user")
    if not current_user.is_superuser:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="The user doesn't have enough privileges")
    return current_user


def verify_password(plain_password, hashed_password):
    settings_service = get_settings_service()
    return settings_service.auth_settings.pwd_context.verify(plain_password, hashed_password)


def get_password_hash(password):
    settings_service = get_settings_service()
    return settings_service.auth_settings.pwd_context.hash(password)


def create_token(data: dict, expires_delta: timedelta):
    settings_service = get_settings_service()

    to_encode = data.copy()
    now = datetime.now(timezone.utc)
    expire = now + expires_delta
    to_encode["exp"] = expire
    to_encode["iat"] = int(now.timestamp())

    return jwt.encode(
        to_encode,
        settings_service.auth_settings.SECRET_KEY.get_secret_value(),
        algorithm=settings_service.auth_settings.ALGORITHM,
    )


async def create_super_user(
    username: str,
    password: str,
    db: AsyncSession,
) -> User:
    super_user = await get_user_by_username(db, username)

    if not super_user:
        super_user = User(
            username=username,
            password=get_password_hash(password),
            is_superuser=True,
            is_active=True,
            last_login_at=None,
        )

        db.add(super_user)
        try:
            await db.commit()
            await db.refresh(super_user)
        except IntegrityError:
            # Race condition - another worker created the user
            await db.rollback()
            super_user = await get_user_by_username(db, username)
            if not super_user:
                raise  # Re-raise if it's not a race condition
        except Exception:  # noqa: BLE001
            logger.opt(exception=True).debug("Error creating superuser.")

    return super_user


async def create_user_longterm_token(db: AsyncSession) -> tuple[UUID, dict]:
    settings_service = get_settings_service()

    username = settings_service.auth_settings.SUPERUSER
    super_user = await get_user_by_username(db, username)
    if not super_user:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Super user hasn't been created")
    access_token_expires_longterm = timedelta(days=365)
    access_token = create_token(
        data={"sub": str(super_user.id), "type": "access"},
        expires_delta=access_token_expires_longterm,
    )

    # Update: last_login_at
    await update_user_last_login_at(super_user.id, db)

    return super_user.id, {
        "access_token": access_token,
        "refresh_token": None,
        "token_type": "bearer",
    }
def create_user_api_key(user_id: UUID) -> dict:
    access_token = create_token(
        data={"sub": str(user_id), "type": "api_key"},
        expires_delta=timedelta(days=365 * 2),
    )

    return {"api_key": access_token}


def get_user_id_from_token(token: str) -> UUID:
    try:
        user_id = jwt.get_unverified_claims(token)["sub"]
        return UUID(user_id)
    except (KeyError, JWTError, ValueError):
        return UUID(int=0)


async def _resolve_runtime_token_config(db: AsyncSession) -> tuple[int, int, bool]:
    """Token lifetimes, from this service's own settings.

    IT NO LONGER READS A TABLE. `agentcore_timeout_settings` is gone: session
    and cookie lifetimes are platform-wide and are set once, in the control
    plane's Platform Configurations page, which writes platform_timeout_settings
    and is read by app/api/auth.py when it MINTS the token.

    That is where the value has to be read, because that is where tokens are
    now issued -- AgentCore stopped issuing them when identity moved, so this
    whole chain (create_refresh_token -> create_user_tokens -> here) has had no
    caller since api/login.py was deleted. It is kept, rather than removed with
    the table, only because create_user_tokens is still exported.
    """
    settings_service = get_settings_service()
    return (settings_service.auth_settings.ACCESS_TOKEN_EXPIRE_SECONDS,
            settings_service.auth_settings.REFRESH_TOKEN_EXPIRE_SECONDS,
            True)


async def create_user_tokens(user_id: UUID, db: AsyncSession, *, update_last_login: bool = False) -> dict:
    access_seconds, refresh_seconds, persistent_cookie = await _resolve_runtime_token_config(db)
    access_token_expires = timedelta(seconds=access_seconds)
    access_token = create_token(
        data={"sub": str(user_id), "type": "access"},
        expires_delta=access_token_expires,
    )

    refresh_token_expires = timedelta(seconds=refresh_seconds)
    refresh_token = create_token(
        data={"sub": str(user_id), "type": "refresh"},
        expires_delta=refresh_token_expires,
    )

    # Update: last_login_at
    if update_last_login:
        await update_user_last_login_at(user_id, db)

    return {
        "access_token": access_token,
        "refresh_token": refresh_token,
        "token_type": "bearer",
        "user_id": str(user_id),
        "access_expires_in": access_seconds,
        "refresh_expires_in": refresh_seconds,
        "persistent_cookie": persistent_cookie,
    }


async def create_refresh_token(refresh_token: str, db: AsyncSession):
    settings_service = get_settings_service()

    try:
        # Ignore warning about datetime.utcnow
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            payload = jwt.decode(
                refresh_token,
                settings_service.auth_settings.SECRET_KEY.get_secret_value(),
                algorithms=[settings_service.auth_settings.ALGORITHM],
            )
        user_id: UUID = payload.get("sub")  # type: ignore[assignment]
        token_type: str = payload.get("type")  # type: ignore[assignment]
        token_iat: int | None = payload.get("iat")  # type: ignore[assignment]

        if user_id is None or token_type == "":
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid refresh token")

        # AgentCore's own revocation check stood here and is deleted with the
        # mechanism behind it -- see token_revocation. This function has had no
        # route since `api/login.py` was removed, so the check never ran; the
        # one that does run is `is_platform_token_revoked`, on the path every
        # guarded route actually takes.

        user_exists = await get_user_by_id(db, UUID(str(user_id)))

        if user_exists is None or not user_exists.is_active:
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid refresh token")

        # Check if user account has expired
        if user_exists.expires_at is not None:
            now = datetime.now(timezone.utc)
            expires_at = user_exists.expires_at if user_exists.expires_at.tzinfo else user_exists.expires_at.replace(tzinfo=timezone.utc)
            if now >= expires_at:
                user_exists.is_active = False
                db.add(user_exists)
                await db.commit()
                raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="User account has expired")

        return await create_user_tokens(UUID(str(user_id)), db)

    except JWTError as e:
        logger.exception("JWT decoding error")
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid refresh token",
        ) from e


async def authenticate_user(username: str, password: str, db: AsyncSession) -> User | None:
    user = await get_user_by_username(db, username)

    if not user:
        return None

    # Check if user account has expired
    if user.expires_at is not None:
        from datetime import datetime, timezone

        now = datetime.now(timezone.utc)
        expires_at = user.expires_at
        if expires_at.tzinfo is None:
            expires_at = expires_at.replace(tzinfo=timezone.utc)
        if now >= expires_at:
            # Auto-deactivate expired user
            user.is_active = False
            db.add(user)
            await db.commit()
            await db.refresh(user)
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="User account has expired",
            )

    if not user.is_active:
        if not user.last_login_at:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Waiting for approval")
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Inactive user")

    return user if verify_password(password, user.password) else None


def add_padding(s):
    # Calculate the number of padding characters needed
    padding_needed = 4 - len(s) % 4
    return s + "=" * padding_needed


def ensure_valid_key(s: str) -> bytes:
    # If the key is too short, we'll use it as a seed to generate a valid key
    if len(s) < MINIMUM_KEY_LENGTH:
        # Use the input as a seed for the random number generator
        random.seed(s)
        # Generate 32 random bytes
        key = bytes(random.getrandbits(8) for _ in range(32))
        key = base64.urlsafe_b64encode(key)
    else:
        key = add_padding(s).encode()
    return key


def get_fernet(settings_service: SettingsService):
    secret_key: str = settings_service.auth_settings.SECRET_KEY.get_secret_value()
    valid_key = ensure_valid_key(secret_key)
    return Fernet(valid_key)


def encrypt_api_key(api_key: str, settings_service: SettingsService):
    fernet = get_fernet(settings_service)
    # Two-way encryption
    encrypted_key = fernet.encrypt(api_key.encode())
    return encrypted_key.decode()


def decrypt_api_key(encrypted_api_key: str, settings_service: SettingsService):
    """Decrypt the provided encrypted API key using Fernet decryption.

    This function first attempts to decrypt the API key by encoding it,
    assuming it is a properly encoded string. If that fails, it logs a detailed
    debug message including the exception information and retries decryption
    using the original string input.

    Args:
        encrypted_api_key (str): The encrypted API key.
        settings_service (SettingsService): Service providing authentication settings.

    Returns:
        str: The decrypted API key, or an empty string if decryption cannot be performed.
    """
    fernet = get_fernet(settings_service)
    if isinstance(encrypted_api_key, str):
        try:
            return fernet.decrypt(encrypted_api_key.encode()).decode()
        except Exception as primary_exception:  # noqa: BLE001
            logger.debug(
                "Decryption using UTF-8 encoded API key failed. Error: %s. "
                "Retrying decryption using the raw string input.",
                primary_exception,
            )
            return fernet.decrypt(encrypted_api_key).decode()
    return ""


# MCP-specific authentication functions - requires JWT token
async def get_current_user_mcp(
    token: Annotated[str, Security(oauth2_login)],
    query_param: Annotated[str, Security(api_key_query)],
    header_param: Annotated[str, Security(api_key_header)],
    db: Annotated[AsyncSession, Depends(get_session)],
) -> User:
    """MCP-specific user authentication.

    This function provides authentication for MCP endpoints:
    - If a JWT token is provided, it uses standard JWT authentication
    - API key authentication is disabled (migrating to Azure Key Vault)
    """
    if token:
        return await get_current_user_by_jwt(token, db)

    # API key authentication disabled - require JWT token
    raise HTTPException(
        status_code=status.HTTP_403_FORBIDDEN,
        detail="API key authentication is disabled. Please use JWT authentication for MCP endpoints.",
    )


async def get_current_active_user_mcp(current_user: Annotated[User, Depends(get_current_user_mcp)]):
    """MCP-specific active user dependency.

    This dependency is temporary and will be removed once MCP is fully integrated.
    """
    if not current_user.is_active:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Inactive user")
    return current_user


# ═══════════════════════════════════════════════════════════════════════════
# Agent API Key — generation & validation
# ═══════════════════════════════════════════════════════════════════════════

def generate_agent_api_key() -> tuple[str, str, str]:
    """Generate a new agent API key.

    Returns:
        tuple: (plaintext_key, key_hash, key_prefix)
            - plaintext_key: The full key to return to the user once (e.g. "agk_abc123...")
            - key_hash: SHA-256 hex digest for storage in DB
            - key_prefix: First 8 chars for UI display
    """
    raw = secrets.token_urlsafe(32)
    plaintext = f"agk_{raw}"
    key_hash = hashlib.sha256(plaintext.encode()).hexdigest()
    key_prefix = plaintext[:8]
    return plaintext, key_hash, key_prefix


def is_internal_call(request) -> bool:
    """True when the caller holds AGENTCORE_INTERNAL_SECRET (Agent Fabric calling itself). Never true when unset."""
    import os

    expected = os.environ.get("AGENTCORE_INTERNAL_SECRET", "")
    given = request.headers.get("X-Internal-Secret") or ""
    return bool(expected) and secrets.compare_digest(given.encode(), expected.encode())


async def validate_agent_api_key(
    header_param: Annotated[str | None, Security(api_key_header)] = None,
    query_param: Annotated[str | None, Security(api_key_query)] = None,
):
    """FastAPI dependency: validate an agent API key from header or query param.

    Returns the AgentApiKey record if valid, None if no key provided.
    Raises 401 if key is provided but invalid/expired.
    """
    from agentcore.services.database.models.agent_api_key.model import AgentApiKey
    from agentcore.services.deps import session_scope

    raw_key = header_param or query_param
    if not raw_key:
        return None

    key_hash = hashlib.sha256(raw_key.encode()).hexdigest()

    async with session_scope() as session:
        record = (
            await session.exec(
                select(AgentApiKey)
                .where(AgentApiKey.key_hash == key_hash)
                .where(AgentApiKey.is_active == True)  # noqa: E712
            )
        ).first()

    if not record:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid API key",
        )

    if record.expires_at and record.expires_at < datetime.now(timezone.utc):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="API key has expired",
        )

    # Update last_used_at in background (non-blocking)
    try:
        async with session_scope() as session:
            db_record = await session.get(AgentApiKey, record.id)
            if db_record:
                db_record.last_used_at = datetime.now(timezone.utc)
                session.add(db_record)
                await session.commit()
    except Exception:  # noqa: BLE001
        logger.debug("Failed to update last_used_at for agent API key")

    return record
