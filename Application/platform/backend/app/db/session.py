"""Database sessions that carry a tenant context — and cannot forget to.

THIS FILE IS THE TENANCY BOUNDARY. Every policy in the platform namespace reads
`org_id = app_current_org()`, and `app_current_org()` RAISES when the context is
unset (app/sql/db-conventions/050_tenancy.sql). So a session that forgets to
set it does not leak — it fails, loudly, with ERRCODE 28000.

That is the design: fail-closed, not fail-quiet. A NULL tenant context would
make `org_id = NULL` evaluate to NULL rather than false, and every SELECT would
return zero rows while looking like an empty account.

HOW THE CONTEXT IS SET, and why it is this exact form.

    SELECT set_config('app.org_id', :org, true)

`true` is the third argument: the setting is TRANSACTION-LOCAL. Three
consequences, all deliberate:

  * Session-level SET is prohibited. Transaction pooling is the reference
    deployment, so a session variable outlives the checkout and request N+1
    inherits request N's tenant. That is a cross-tenant read with no bug in
    any query.
  * Literal `SET LOCAL` is prohibited too. It takes no parameters, so it forces
    string interpolation on the one statement that defines the tenancy
    boundary. set_config() is parameterised.
  * It resets at COMMIT or ROLLBACK, so a connection returned to the pool
    carries nothing.

AGENTCORE CANNOT DO THIS YET, and that is a named gate rather than an
oversight. A repo-wide grep across the AgentCore backend for `set_config`,
`current_setting`, `ROW LEVEL SECURITY` and `CREATE POLICY` returns nothing —
verified. Until it adopts this per request transaction (07 Gate 8a), AgentCore
reads the catalogue over HTTP, because a direct read of an RLS-protected
platform_ table would fail closed on it.
"""

from __future__ import annotations

import contextlib
import os
import uuid
from collections.abc import AsyncIterator

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine, create_async_engine


def build_engine(dsn: str | None = None) -> AsyncEngine:
    dsn = dsn or os.environ.get("PLATFORM_DATABASE_URL", "")
    if not dsn:
        raise RuntimeError("PLATFORM_DATABASE_URL is not set")
    if dsn.startswith("postgresql://"):
        dsn = dsn.replace("postgresql://", "postgresql+asyncpg://", 1)

    # Server-side prepared statements do not survive transaction-mode
    # PgBouncer, the reference deployment. HOW you disable them is
    # DRIVER-SPECIFIC, and passing the wrong one is not ignored -- it is a
    # connection failure:
    #
    #   psycopg.ProgrammingError: invalid connection option
    #   "prepared_statement_cache_size"
    #
    # That option is asyncpg's. This function accepts either driver (the DSN
    # decides), so it was fatal for every psycopg URL -- which is what the
    # tests and load_schema.sh both use. psycopg's equivalent is the
    # `prepare_threshold=None` execution option, not a connect arg.
    connect_args: dict[str, object] = {}
    if "+asyncpg" in dsn:
        connect_args["prepared_statement_cache_size"] = 0
    elif "+psycopg" in dsn:
        connect_args["prepare_threshold"] = None

    return create_async_engine(dsn, pool_pre_ping=True,
                               connect_args=connect_args)


@contextlib.asynccontextmanager
async def tenant_tx(engine: AsyncEngine, org_id: str | uuid.UUID) -> AsyncIterator[AsyncConnection]:
    """A transaction with the tenant context set. The ONLY way to read tenant data.

    Yields a connection inside a transaction whose `app.org_id` is set. On exit
    the transaction commits (or rolls back on exception) and the setting is
    discarded with it.

    There is deliberately no variant that takes no org: the type system should
    make an unscoped tenant read impossible to write by accident, and the
    database makes it impossible to execute.
    """
    # Reject anything that is not a UUID before it reaches set_config. The call
    # is parameterised so this is not an injection guard -- it is so that a
    # malformed org id fails here, with a clear error, rather than inside
    # app_current_org()'s `v::uuid` cast three frames down.
    org = str(uuid.UUID(str(org_id)))
    async with engine.begin() as conn:
        await conn.execute(
            text("SELECT set_config('app.org_id', :org, true)"), {"org": org}
        )
        yield conn


@contextlib.asynccontextmanager
async def operator_tx(engine: AsyncEngine) -> AsyncIterator[AsyncConnection]:
    """A transaction with NO tenant context, for platform-plane work only.

    Legitimate uses are the tables that carry no org_id and are allowlisted:
    platform_organizations, platform_operators, platform_roles,
    platform_action_catalogue, platform_timeout_settings and the rest of
    platform_global_control_plane_allowlist.

    Touching a tenant-owned table in here does not leak. It RAISES, because
    app_current_org() has nothing to return. That is the intended failure and
    the reason this function does not need a warning comment beyond this one.
    """
    async with engine.begin() as conn:
        yield conn
