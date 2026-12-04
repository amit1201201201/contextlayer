import hmac

from fastapi import Depends, HTTPException, Security
from fastapi.security import APIKeyHeader

from app.config import Settings, get_settings

api_key_header = APIKeyHeader(name="x-api-key", auto_error=False)


async def verify_api_key(
    api_key: str | None = Security(api_key_header),
    settings: Settings = Depends(get_settings),
) -> str:
    # FAIL CLOSED (SDK expansion plan, Phase 0 / G1): a service with no key configured refuses everything rather than
    # serving anyone who can reach it. Configure the key (or its Key Vault secret name) in this service's env file.
    if not settings.api_key:
        raise HTTPException(status_code=503, detail="This service has no API key configured, so it accepts no requests.")
    if not api_key:
        raise HTTPException(status_code=401, detail="Missing x-api-key header")
    if not hmac.compare_digest(api_key.encode(), settings.api_key.encode()):
        raise HTTPException(status_code=403, detail="Invalid API key")
    return api_key


config_key_header = APIKeyHeader(name="x-config-key", auto_error=False)


async def verify_config_key(
    config_key: str | None = Security(config_key_header),
    settings: Settings = Depends(get_settings),
) -> None:
    """The extra key for decrypted provider credentials (G2). Fails closed like `verify_api_key`."""
    if not settings.config_key:
        raise HTTPException(status_code=503, detail="This service has no config key configured, so it returns no credentials.")
    if not config_key or not hmac.compare_digest(config_key.encode(), settings.config_key.encode()):
        raise HTTPException(status_code=403, detail="Decrypted model config needs the config key.")
