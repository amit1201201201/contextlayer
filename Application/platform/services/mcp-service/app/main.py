import logging
import os
from contextlib import asynccontextmanager

from dotenv import load_dotenv

# pydantic's `env_file` populates the Settings object, NOT os.environ --
# so os.getenv("USE_KEY_VAULT") below cannot see this service's .env
# without this. The model-service does the same for the same reason.
load_dotenv()

import uvicorn
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.config import get_settings
from app.routers.registry import router as registry_router
from app.routers.tools import router as tools_router


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()
    logging.basicConfig(level=getattr(logging, settings.log_level.upper(), logging.INFO))
    logger = logging.getLogger(__name__)
    logger.info("MCP Service starting on %s:%s", settings.host, settings.port)
    # DECO-BRINGUP - the same switch AgentCore, the model-service and the
    # control plane already carry, for the same reason: this service could not
    # be started at all without Azure reachable, so nothing behind it could be
    # exercised offline.
    #
    # Read exactly like agentcore.services.settings.key_vault.use_key_vault():
    # unset keeps today's behaviour, which is "the vault is required". Only an
    # explicit USE_KEY_VAULT=false reads secrets from the environment instead,
    # and it says so at WARNING rather than falling through quietly.
    _raw = os.getenv("USE_KEY_VAULT", "").strip().lower()
    _use_key_vault = False if _raw in {"0", "false", "no", "off"} else True
    if not _use_key_vault:
        logger.warning(
            "USE_KEY_VAULT=false - reading secrets from the environment and "
            "NOT from Azure Key Vault. Local development and offline "
            "bring-up only.")
    elif not settings.key_vault_url:
        msg = ("MCP Service requires Azure Key Vault. Set MCP_SERVICE_KEY_VAULT_URL, "
               "or USE_KEY_VAULT=false to read secrets from the environment "
               "instead.")
        raise RuntimeError(msg)

    # The platform console's Packages page: every service reports what it has installed (app/package_report.py).
    from app.package_report import report_in_background

    report_in_background("agentcore", "mcp-service")

    # Initialise database if configured
    if settings.database_url:
        from app.database import init_db
        from app.services.packages import sync_packages_to_db

        await init_db(settings.database_url)
        logger.info("Database connected")
        try:
            await sync_packages_to_db()
            logger.info("MCP-service package sync completed")
        except Exception:  # pragma: no cover - startup should not fail on package sync issues
            logger.exception("MCP-service package sync failed during startup")

    yield

    # Shutdown: clean up all MCP sessions/subprocesses
    logger.info("MCP Service shutting down — cleaning up sessions")
    from app.services.session_service import cleanup_all

    await cleanup_all()
    logger.info("MCP Service shutdown complete")


def create_app() -> FastAPI:
    settings = get_settings()

    application = FastAPI(
        title="MCP Service",
        description="MCP microservice (Model Context Protocol) for AgentCore",
        version="1.0.0",
        lifespan=lifespan,
    )

    # CORS
    origins = [origin.strip() for origin in settings.cors_origins.split(",")]
    application.add_middleware(
        CORSMiddleware,
        allow_origins=origins,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    # Routers
    application.include_router(registry_router)
    application.include_router(tools_router)

    @application.get("/health")
    async def health():
        return {"status": "healthy", "service": "mcp-service", "version": "1.0.0"}

    return application


app = create_app()


def run():
    """Entry point for the mcp-service script."""
    settings = get_settings()
    uvicorn.run(
        "app.main:app",
        host=settings.host,
        port=settings.port,
        reload=True,
    )


if __name__ == "__main__":
    run()
