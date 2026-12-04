import os
import secrets
from pathlib import Path
from typing import Literal
from dotenv import load_dotenv, find_dotenv
# override=False (the default). See settings/base.py for the full reason: a
# real environment variable must beat a file on disk, and this file's secrets
# are the ones where that matters most -- with override=True a `.env` left in
# an image would replace the deployment's signing key.
load_dotenv(find_dotenv())
from loguru import logger
from passlib.context import CryptContext
from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from agentcore.services.settings.utils import read_secret_from_file, write_secret_to_file


class AuthSettings(BaseSettings):
    # Login settings
    CONFIG_DIR: str
    SECRET_KEY: SecretStr = Field(
        default=SecretStr(""),
        description="Secret key for JWT. If not provided, a random one will be generated.",
        frozen=False,
    )
    ALGORITHM: str = "HS256"
    ACCESS_TOKEN_EXPIRE_SECONDS: int = 60 * 60  # 1 hour
    REFRESH_TOKEN_EXPIRE_SECONDS: int = 60 * 60 * 24 * 7  # 7 days

    # API Key to execute /process endpoint
    API_KEY_ALGORITHM: str = "HS256"
    API_V1_STR: str = "/api"
    AZURE_TENANT_ID: str = str(os.getenv("AZURE_TENANT_ID"))
    AZURE_CLIENT_ID: str =str(os.getenv("AZURE_CLIENT_ID"))
    # REMOVED: AGENTCORE_PLATFORM_ROOT_EMAIL.
    #
    # There is one root for the whole platform and it is declared once,
    # as PLATFORM_ROOT_EMAIL in the control plane's environment. The
    # control plane signs the answer into every access token, and
    # `platform_identity.is_root(claims)` reads it there.
    #
    # Keeping a second copy here meant the same fact was configurable in
    # two places with nothing reconciling them: set one and not the
    # other, and the same person was root in one product and consumer in
    # the other. The fix is that this no longer exists to disagree.
    NEW_USER_IS_ACTIVE: bool = True
    REFRESH_SAME_SITE: Literal["lax", "strict", "none"] = "lax"
    """The SameSite attribute of the refresh token cookie."""
    REFRESH_SECURE: bool = False
    """The Secure attribute of the refresh token cookie."""
    REFRESH_HTTPONLY: bool = True
    """The HttpOnly attribute of the refresh token cookie."""
    ACCESS_SAME_SITE: Literal["lax", "strict", "none"] = "lax"
    """The SameSite attribute of the access token cookie."""
    ACCESS_SECURE: bool = False
    """The Secure attribute of the access token cookie."""
    ACCESS_HTTPONLY: bool = False
    """The HttpOnly attribute of the access token cookie."""

    COOKIE_DOMAIN: str | None = None
    """The domain attribute of the cookies. If None, the domain is not set."""

    FRONTEND_URL: str = ""
    """Base URL of the frontend, used to build password-reset links in emails. E.g. https://myapp.com"""

    ALLOW_DIRECT_PASSWORD_RESET: bool = False
    """Temporary fallback: when True, users can reset password without email verification.
    Set AGENTCORE_ALLOW_DIRECT_PASSWORD_RESET=true in .env for local testing.
    Remove this flag and all DIRECT RESET FALLBACK blocks once SMTP is ready on client."""

    pwd_context: CryptContext = CryptContext(schemes=["bcrypt"], deprecated="auto")

    model_config = SettingsConfigDict(validate_assignment=True, extra="ignore", env_prefix="AGENTCORE_")


    @field_validator("SECRET_KEY", mode="before")
    @classmethod
    def get_secret_key(cls, value, info):
        config_dir = info.data.get("CONFIG_DIR")

        if not config_dir:
            logger.debug("No CONFIG_DIR provided, not saving secret key")
            return value or secrets.token_urlsafe(32)

        secret_key_path = Path(config_dir) / "secret_key"

        if value:
            logger.debug("Secret key provided")
            secret_value = value.get_secret_value() if isinstance(value, SecretStr) else value
            write_secret_to_file(secret_key_path, secret_value)
        else:
            logger.debug("No secret key provided, generating a random one")

            if secret_key_path.exists():
                value = read_secret_from_file(secret_key_path)
                logger.debug("Loaded secret key")
                if not value:
                    value = secrets.token_urlsafe(32)
                    write_secret_to_file(secret_key_path, value)
                    logger.debug("Saved secret key")
            else:
                value = secrets.token_urlsafe(32)
                write_secret_to_file(secret_key_path, value)
                logger.debug("Saved secret key")

        return value if isinstance(value, SecretStr) else SecretStr(value).get_secret_value()
