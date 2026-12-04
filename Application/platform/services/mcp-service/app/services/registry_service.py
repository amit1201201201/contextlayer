"""CRUD operations for the MCP server registry."""

from __future__ import annotations

import asyncio
import json
import logging
from datetime import datetime, timezone
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import cast, literal_column, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.models.registry import (
    McpRegistry,
    McpRegistryCreate,
    McpRegistryRead,
    McpRegistryUpdate,
)
from app.utils.key_vault import (
    KeyVaultConfig,
    KeyVaultSecretStore,
    mcp_env_vars_secret_name,
    mcp_auth_secret_name,
    mcp_headers_secret_name,
)

logger = logging.getLogger(__name__)

def _build_key_vault_store() -> KeyVaultSecretStore | None:
    settings = get_settings()
    config = KeyVaultConfig(
        vault_url=settings.key_vault_url,
        secret_prefix=settings.key_vault_secret_prefix,
    )
    return KeyVaultSecretStore.from_config(config)


def _require_key_vault_store() -> KeyVaultSecretStore:
    kv = _build_key_vault_store()
    if kv is None:
        msg = "Azure Key Vault is required for MCP registry secrets. Set MCP_SERVICE_KEY_VAULT_URL."
        raise RuntimeError(msg)
    return kv


def _encode_json(payload: dict) -> str:
    return json.dumps(payload, separators=(",", ":"), ensure_ascii=True)


def _decode_json(payload: str) -> dict:
    return json.loads(payload)


async def create_server(
    session: AsyncSession,
    data: McpRegistryCreate,
) -> McpRegistryRead:
    """Register a new MCP server."""
    settings = get_settings()
    # THE VAULT IS REQUIRED ONLY WHEN THERE IS A SECRET TO PUT IN IT.
    #
    # This called `_require_key_vault_store()` unconditionally, so registering a
    # server with no headers, no env vars and no credentials -- a public endpoint,
    # or a governed one whose token is minted per connection -- failed with
    # "Azure Key Vault is required for MCP registry secrets" and a 500. The row
    # it was refusing to write contained no secret at all.
    #
    # That made the whole registry unusable on any deployment without a vault,
    # including local bring-up, for registrations that never needed one. Resolved
    # lazily below, at each of the three places that actually store something.
    key_vault = None
    row = McpRegistry(
        server_name=data.server_name,
        description=data.description,
        mode=data.mode,
        url=data.url,
        command=data.command,
        args=data.args,
        is_active=data.is_active,
        created_by=data.created_by,
        # Tenancy / RBAC fields
        deployment_env=getattr(data, "deployment_env", "DEV"),
        status=getattr(data, "status", "disconnected"),
        org_id=data.org_id,
        dept_id=data.dept_id,
        visibility=getattr(data, "visibility", "private"),
        public_scope=data.public_scope,
        public_dept_ids=data.public_dept_ids,
        shared_user_ids=data.shared_user_ids,
        products=getattr(data, "products", None),
        approval_status=getattr(data, "approval_status", "approved"),
        requested_by=data.requested_by,
        request_to=data.request_to,
        created_by_id=data.created_by_id,
    )

    session.add(row)
    try:
        await session.flush()
    except IntegrityError as exc:
        # THE NAME COLLISION, SAID OUT LOUD.
        #
        # `server_name` is uniquely indexed and a Context Product's name is
        # derived (`helix-{product_name}`), so registering the same product
        # twice always collides. Unhandled, that escaped as a raw 500 whose
        # body is FastAPI's generic {"detail": "Internal Server Error"} -- and
        # the caller faithfully relays that sentence, so the person filling in
        # the form was told to raise a ticket about a name they could fix.
        await session.rollback()
        if "server_name" not in str(exc.orig):
            raise
        raise HTTPException(
            status_code=409,
            detail=(
                f"An MCP server named '{data.server_name}' is already "
                f"registered. Give this one a different name."
            ),
        ) from exc

    if data.env_vars:
        key_vault = key_vault or _require_key_vault_store()
        env_secret_name = mcp_env_vars_secret_name(settings.key_vault_secret_prefix, row.id)
        await asyncio.to_thread(key_vault.set_secret, env_secret_name, _encode_json(data.env_vars))
        row.env_vars_secret_ref = env_secret_name

    if data.headers:
        key_vault = key_vault or _require_key_vault_store()
        headers_secret_name = mcp_headers_secret_name(settings.key_vault_secret_prefix, row.id)
        await asyncio.to_thread(key_vault.set_secret, headers_secret_name, _encode_json(data.headers))
        row.headers_secret_ref = headers_secret_name

    if getattr(data, "auth", None):
        key_vault = key_vault or _require_key_vault_store()
        auth_secret_name = mcp_auth_secret_name(settings.key_vault_secret_prefix, row.id)
        await asyncio.to_thread(key_vault.set_secret, auth_secret_name, _encode_json(data.auth))
        row.auth_secret_ref = auth_secret_name

    await session.commit()
    await session.refresh(row)
    return McpRegistryRead.from_orm_model(row)


async def get_servers(
    session: AsyncSession,
    *,
    active_only: bool = True,
    products: str | None = None,
) -> list[McpRegistryRead]:
    """Return MCP servers, filtered by active status and consuming product.

    **`products` is the sub-product filter.** Both Agent Fabric and Context Helix
    read this one registry now, so an unfiltered list hands each product servers
    the other registered -- with credentials and network reachability that may
    only make sense from one of them. A row with no `products` counts as every
    product: those predate the column and hiding them would take working servers
    off the page that registered them.
    """
    stmt = select(McpRegistry)
    if active_only:
        stmt = stmt.where(McpRegistry.is_active.is_(True))
    if products:
        stmt = stmt.where(
            or_(
                McpRegistry.products.is_(None),
                # JSON `null` IS NOT SQL NULL, and this column collects both.
                #
                # A row written with `products=None` through the ORM stores the
                # JSON literal `null`, so `IS NULL` is false and `contains()` is
                # false, and the row is invisible to EVERY product rather than
                # visible to all of them -- the exact opposite of what "no
                # targeting" is documented to mean. A Context Product
                # registration landed in that state: it saved, reported 14
                # tools, and then appeared on nobody's page.
                cast(McpRegistry.products, JSONB) == literal_column("'null'::jsonb"),
                # Cast: the column is `json`, and PostgreSQL defines containment
                # only on `jsonb`. Uncast this is not slow, it is a hard
                # `operator does not exist`.
                cast(McpRegistry.products, JSONB).contains([products]),
            )
        )
    stmt = stmt.order_by(McpRegistry.server_name)

    result = await session.execute(stmt)
    rows = result.scalars().all()
    return [McpRegistryRead.from_orm_model(r) for r in rows]


async def get_server(session: AsyncSession, server_id: UUID) -> McpRegistryRead | None:
    """Return a single MCP server by ID."""
    row = await session.get(McpRegistry, server_id)
    if row is None:
        return None
    return McpRegistryRead.from_orm_model(row)


async def get_server_by_name(session: AsyncSession, server_name: str) -> McpRegistryRead | None:
    """Return a single MCP server by name."""
    stmt = select(McpRegistry).where(McpRegistry.server_name == server_name)
    result = await session.execute(stmt)
    row = result.scalars().first()
    if row is None:
        return None
    return McpRegistryRead.from_orm_model(row)


async def update_server(
    session: AsyncSession,
    server_id: UUID,
    data: McpRegistryUpdate,
) -> McpRegistryRead | None:
    """Update an existing MCP server."""
    settings = get_settings()
    key_vault = _require_key_vault_store()
    row = await session.get(McpRegistry, server_id)
    if row is None:
        return None

    update_fields = data.model_dump(exclude_unset=True)

    # Handle secrets separately
    plain_env_vars = update_fields.pop("env_vars", None)
    if plain_env_vars is not None:
        if plain_env_vars:
            env_secret_name = row.env_vars_secret_ref or mcp_env_vars_secret_name(
                settings.key_vault_secret_prefix, row.id
            )
            await asyncio.to_thread(key_vault.set_secret, env_secret_name, _encode_json(plain_env_vars))
            row.env_vars_secret_ref = env_secret_name
        else:
            row.env_vars_secret_ref = None

    plain_headers = update_fields.pop("headers", None)
    if plain_headers is not None:
        if plain_headers:
            headers_secret_name = row.headers_secret_ref or mcp_headers_secret_name(
                settings.key_vault_secret_prefix, row.id
            )
            await asyncio.to_thread(key_vault.set_secret, headers_secret_name, _encode_json(plain_headers))
            row.headers_secret_ref = headers_secret_name
        else:
            row.headers_secret_ref = None

    for field, value in update_fields.items():
        setattr(row, field, value)

    row.updated_at = datetime.now(timezone.utc)
    session.add(row)
    await session.commit()
    await session.refresh(row)
    return McpRegistryRead.from_orm_model(row)


async def delete_server(session: AsyncSession, server_id: UUID) -> bool:
    """Hard-delete an MCP server. Returns True if the row existed."""
    key_vault = _require_key_vault_store()
    row = await session.get(McpRegistry, server_id)
    if row is None:
        return False
    # EVERY secret this row owns, in one list. Deleting used to name the env
    # and headers refs individually; auth_secret_ref was added later for OAuth
    # client credentials and never reached this function, so deleting a server
    # orphaned its client_secret in the vault forever -- measured, not guessed.
    # A list is what stops the next secret type repeating that.
    doomed = [
        ("env", row.env_vars_secret_ref),
        ("headers", row.headers_secret_ref),
        ("auth", row.auth_secret_ref),
    ]
    await session.delete(row)
    await session.commit()
    for label, name in doomed:
        if not name:
            continue
        try:
            await asyncio.to_thread(key_vault.delete_secret, name)
        except Exception:
            # The row is already gone; a vault failure must not resurrect it.
            logger.warning(
                "Failed to delete MCP %s secret '%s' for server %s", label, name, server_id)
    return True


#: Modes that carry a URL rather than a command. Named once, because the config
#: builder and every branch that asks "is this an HTTP server" must agree — and
#: when they were written out separately, adding a third transport meant finding
#: all of them.
URL_MODES = ("sse", "streamable_http")


async def _config_for(row: McpRegistry, key_vault) -> dict:
    """The connection config for one registry row, secrets resolved.

    **This was written twice**, in `get_decrypted_config_by_id` and in
    `get_decrypted_config`, branching on `row.mode == "sse"` in both. A row whose
    mode was anything else produced an EMPTY config — no url, no command — and
    the caller then reported "no transport could be chosen" for a server that was
    registered perfectly well. Two copies of a rule is how a third transport gets
    added to one of them.

    **`transport` is carried in the config**, not inferred downstream from the
    presence of a `url`. Inference cannot tell Streamable HTTP from the older
    HTTP+SSE transport — both are a url — so a registration that declares which
    one it speaks must have that declaration survive the trip.
    """
    config: dict = {"transport": row.mode}

    if row.mode in URL_MODES:
        if row.url:
            config["url"] = row.url
        if row.headers_secret_ref:
            payload = await asyncio.to_thread(key_vault.get_secret, row.headers_secret_ref)
            if not payload:
                raise RuntimeError(f"MCP headers secret '{row.headers_secret_ref}' not found.")
            config["headers"] = _decode_json(payload)
        if row.auth_secret_ref:
            payload = await asyncio.to_thread(key_vault.get_secret, row.auth_secret_ref)
            if not payload:
                raise RuntimeError(f"MCP auth secret '{row.auth_secret_ref}' not found.")
            config["auth"] = _decode_json(payload)
    elif row.mode == "stdio":
        if row.command:
            config["command"] = row.command
        if row.args:
            config["args"] = row.args

    # Env vars apply to every mode.
    if row.env_vars_secret_ref:
        payload = await asyncio.to_thread(key_vault.get_secret, row.env_vars_secret_ref)
        if not payload:
            raise RuntimeError(f"MCP env secret '{row.env_vars_secret_ref}' not found.")
        config["env"] = _decode_json(payload)

    return config


async def get_decrypted_config_by_id(
    session: AsyncSession,
    server_id: UUID,
) -> tuple[str, dict] | None:
    """Return (server_name, config_dict) with decrypted secrets, looked up by ID."""
    key_vault = _require_key_vault_store()
    row = await session.get(McpRegistry, server_id)
    if row is None:
        return None

    return row.server_name, await _config_for(row, key_vault)


async def get_decrypted_config(
    session: AsyncSession,
    server_name: str,
) -> dict | None:
    """Return the full MCP server config with decrypted secrets."""
    key_vault = _require_key_vault_store()
    stmt = select(McpRegistry).where(McpRegistry.server_name == server_name)
    result = await session.execute(stmt)
    row = result.scalars().first()
    if row is None:
        return None

    return await _config_for(row, key_vault)
