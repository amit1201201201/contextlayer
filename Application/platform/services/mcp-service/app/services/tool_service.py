"""Core business logic for tool discovery and invocation."""

from __future__ import annotations

import logging
from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.mcp_clients import auth
from app.mcp_clients.helpers import extract_tool_result, process_headers, validate_connection_params
from app.schemas import InvokeToolResponse, ToolContentItem, ToolSchema
from app.services.registry_service import URL_MODES, get_decrypted_config_by_id
from app.services.session_service import (
    get_sse_client,
    get_stdio_client,
    get_streamable_http_client,
)

logger = logging.getLogger(__name__)


async def list_tools(
    server_id: str,
    session: AsyncSession,
    session_context: str | None = None,
) -> list[ToolSchema]:
    """Discover tools on a registered MCP server.

    1. Fetch decrypted config from registry
    2. Determine mode (stdio/sse)
    3. Connect via appropriate client
    4. Call session.list_tools()
    5. Return tool schemas with raw inputSchema dicts
    """
    result = await get_decrypted_config_by_id(session, UUID(server_id))
    if result is None:
        msg = f"MCP server {server_id} not found"
        raise ValueError(msg)

    server_name, server_config = result
    return await _discover_tools(server_name, server_config, session_context)


async def list_tools_from_config(
    server_config: dict,
    server_name: str = "ad-hoc",
    session_context: str | None = None,
) -> list[ToolSchema]:
    """Discover tools using an ad-hoc config (for test-connection)."""
    return await _discover_tools(server_name, server_config, session_context)


def resolve_transport(server_config: dict) -> str:
    """`stdio` | `sse` | `streamable_http`, from one place.

    **Why this is a function.** The rule lived in two call sites — `_discover_tools`
    and `invoke_tool` — written out identically. Two readers of one config is the
    shape that produces a server which lists its tools over one transport and
    invokes them over another, and neither call site can be fixed without
    remembering the other exists.

    **Explicit wins.** A registration that names its transport gets it. Only when
    nothing is declared do we infer, and the inference stays `sse` for a bare
    `url` — every server registered before Streamable HTTP existed here has no
    declared transport and speaks the old one, so changing the default would
    silently break each of them to benefit rows that do not exist yet.
    """
    declared = str(server_config.get("transport") or server_config.get("mode") or "").strip().lower()
    if declared in ("stdio", "sse", "streamable_http", "http"):
        return "streamable_http" if declared == "http" else declared
    if "command" in server_config:
        return "stdio"
    if "url" in server_config:
        return "sse"
    return ""


async def _connect(server_config: dict, session_context: str | None):
    """The right client for this config, connected. Returns `(client, tools)`."""
    transport = resolve_transport(server_config)
    command = server_config.get("command", "")
    url = server_config.get("url", "")

    # `validate_connection_params` speaks the old two-value vocabulary. A
    # Streamable HTTP registration is url-shaped exactly as an SSE one is, so it
    # validates identically — passing "SSE" here checks the URL, not the wire
    # protocol, and inventing a third branch would only duplicate that check.
    await validate_connection_params(
        "Stdio" if transport == "stdio" else "SSE", command, url)

    if transport == "stdio":
        client = get_stdio_client()
        if session_context:
            client.set_session_context(session_context)
        args = server_config.get("args", [])
        env = server_config.get("env", {})
        tools = await client.connect_to_server(" ".join([command, *args]), env)
        return client, tools

    if transport in ("sse", "streamable_http"):
        client = (get_streamable_http_client() if transport == "streamable_http"
                  else get_sse_client())
        if session_context:
            client.set_session_context(session_context)
        headers = process_headers(server_config.get("headers", {}))
        # THE BEARER IS MINTED, NOT STORED. A token pasted into `headers` at
        # registration works for an hour and then the server silently 401s with
        # nothing in the registry to explain it -- and revoking the grant behind
        # it does not revoke the row. See `mcp_clients/auth.py`.
        headers = await auth.apply(headers, server_config.get("auth"))
        tools = await client.connect_to_server(url, headers=headers)
        return client, tools

    return None, []


async def _discover_tools(
    server_name: str,
    server_config: dict,
    session_context: str | None = None,
) -> list[ToolSchema]:
    """Internal: connect and discover tools."""
    client, tools = await _connect(server_config, session_context)
    if client is None:
        logger.error(
            "Invalid MCP server config for '%s': no command and no url, so no "
            "transport could be chosen.", server_name)
        return []

    tool_schemas = []
    for tool in tools:
        if not tool or not hasattr(tool, "name"):
            continue
        tool_schemas.append(
            ToolSchema(
                name=tool.name,
                description=tool.description or "",
                input_schema=tool.inputSchema if hasattr(tool, "inputSchema") else {},
            )
        )

    logger.info(f"Discovered {len(tool_schemas)} tools from MCP server '{server_name}'")
    return tool_schemas


async def invoke_tool(
    server_id: str,
    tool_name: str,
    arguments: dict[str, Any],
    session: AsyncSession,
    session_context: str | None = None,
) -> InvokeToolResponse:
    """Invoke a specific tool on a registered MCP server.

    1. Fetch decrypted config
    2. Connect/reuse session (session_context for affinity)
    3. Call client.run_tool(tool_name, arguments)
    4. Extract content items and return
    """
    result = await get_decrypted_config_by_id(session, UUID(server_id))
    if result is None:
        return InvokeToolResponse(success=False, error=f"MCP server {server_id} not found")

    server_name, server_config = result

    try:
        # THE SAME resolution `list_tools` used. A server whose tools were
        # listed over one transport and invoked over another would advertise a
        # tool it then cannot call — which reads to a builder as a broken tool
        # rather than as a broken client choice.
        client, _tools = await _connect(server_config, session_context)
        if client is None:
            return InvokeToolResponse(
                success=False,
                error=f"No transport could be chosen for server '{server_name}': "
                      f"the config carries neither a command nor a url.")

        raw_result = await client.run_tool(tool_name, arguments)
        content_items = _extract_content_items(raw_result)
        return InvokeToolResponse(success=True, content=content_items)

    except Exception as e:
        logger.error(f"Tool '{tool_name}' invocation failed on server '{server_name}': {e}")
        return InvokeToolResponse(success=False, error=str(e))


def _extract_content_items(result: Any) -> list[ToolContentItem]:
    """Convert an MCP CallToolResult into a list of ToolContentItem."""
    if result is None:
        return [ToolContentItem(type="text", text="")]

    if isinstance(result, str):
        return [ToolContentItem(type="text", text=result)]

    items: list[ToolContentItem] = []
    content_list = getattr(result, "content", None)
    if content_list:
        for block in content_list:
            block_type = getattr(block, "type", None)
            if block_type == "text":
                items.append(ToolContentItem(type="text", text=getattr(block, "text", "")))
            elif block_type == "image":
                mime = getattr(block, "mimeType", "image/png")
                data = getattr(block, "data", "")
                items.append(ToolContentItem(type="image", mime_type=mime, data=data))
            elif block_type == "resource_link":
                # A CITATION, rendered as one readable line.
                #
                # `resource_link` is a first-class content type in MCP
                # 2025-11-25 and carries no `.text`, so the fallback below
                # `str()`d the pydantic model and emitted
                # `name='...' title=None uri=AnyUrl('helix://...')` into the
                # model's context. A cited answer arrived as one useful
                # sentence followed by twenty lines of Python repr, and the
                # agent reported that it could not read the result -- of a call
                # that had succeeded.
                name = getattr(block, "name", "") or ""
                uri = str(getattr(block, "uri", "") or "")
                note = getattr(block, "description", "") or ""
                line = f"Source: {name}" if name else "Source"
                if note:
                    line += f" ({note})"
                if uri:
                    line += f" — {uri}"
                items.append(ToolContentItem(type="text", text=line))
            else:
                # Anything genuinely unknown. `str(block)` is still wrong for a
                # model to read, so say what arrived rather than pasting a repr.
                text = getattr(block, "text", None)
                items.append(ToolContentItem(
                    type="text",
                    text=text if text else f"[unsupported content block: {block_type}]"))

    # `structuredContent` only when nothing else carried the answer.
    #
    # It used to be appended unconditionally, so every cited answer was
    # delivered twice: once as prose and again as a full JSON dump of the same
    # payload. For a model that is not redundancy, it is a second, differently
    # shaped answer to reconcile with the first, and it doubled an already
    # noisy result.
    structured = getattr(result, "structuredContent", None)
    if structured and not any(i.type == "text" and i.text for i in items):
        import json
        items.append(ToolContentItem(type="text", text=json.dumps(structured, ensure_ascii=False)))

    if not items:
        items.append(ToolContentItem(type="text", text=str(result)))

    return items


async def test_connection(config: dict, mode: str) -> dict:
    """Test an ad-hoc MCP connection.

    Returns a dict with success, message, tools_count, tools.
    """
    # THE THIRD COPY of the mode branch, and the one a person actually sees.
    #
    # `mode == "sse"` here meant a Streamable HTTP test built an EMPTY config —
    # no url — so the "Test Connection" button in the registration dialog
    # reported failure for a server that was reachable and correct. A test that
    # fails on a working server is worse than no test: it stops the
    # registration that would have succeeded.
    server_config: dict = {"transport": mode}
    if mode in URL_MODES:
        if config.get("url"):
            server_config["url"] = config["url"]
        if config.get("headers"):
            server_config["headers"] = config["headers"]
        if config.get("auth"):
            server_config["auth"] = config["auth"]
    elif mode == "stdio":
        if config.get("command"):
            server_config["command"] = config["command"]
        if config.get("args"):
            server_config["args"] = config["args"]

    if config.get("env_vars"):
        server_config["env"] = config["env_vars"]

    try:
        tool_schemas = await list_tools_from_config(server_config, server_name="test-connection")
        tools_info = [
            {"name": t.name, "description": t.description or ""} for t in tool_schemas
        ]
        return {
            "success": True,
            "message": f"Connected successfully. Found {len(tool_schemas)} tool(s).",
            "tools_count": len(tool_schemas),
            "tools": tools_info,
        }
    except Exception as e:
        return {
            "success": False,
            "message": str(e),
            "tools_count": None,
            "tools": None,
        }
