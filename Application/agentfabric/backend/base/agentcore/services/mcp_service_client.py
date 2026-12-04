"""HTTP client for the MCP microservice.

Bridges agentcore backend to the standalone MCP microservice by
proxying registry CRUD, tool discovery, and tool invocation requests.
"""

from __future__ import annotations

import logging
from typing import Any

import httpx

logger = logging.getLogger(__name__)

#: How long to wait for ONE tool invocation, in seconds.
#:
#: MUST NOT BE SHORTER THAN THE HOP IT WRAPS. The MCP microservice bounds a
#: `call_tool` at `DEFAULT_READ_TIMEOUT_SECONDS` (300s) and retries once on a
#: transport failure; this client sat at 60s, so the OUTER hop cut the call off
#: while the inner one still considered it healthy. What the agent saw was a
#: bare `httpx.ReadTimeout` with no detail -- the tool had not failed and was
#: still running, and the run was already over.
#:
#: A governed answer is not a fast call: `ask_with_live_data` plans SQL with a
#: model, validates it, executes it and then synthesises a cited answer, which
#: is two model round trips plus a query. A question that needs two such tools
#: exceeds a minute routinely.
#:
#: Above 300 on purpose, so the INNER timeout is the one that fires and the
#: agent gets the microservice's own error rather than a truncated socket.
TOOL_INVOKE_TIMEOUT_SECONDS = 330.0


# ---------------------------------------------------------------------------
# Settings helpers
# ---------------------------------------------------------------------------


def _get_mcp_service_settings() -> tuple[str, str]:
    """Get MCP service URL and API key from agentcore settings."""
    from agentcore.services.deps import get_settings_service

    settings = get_settings_service().settings
    url = getattr(settings, "mcp_service_url", "")
    api_key = getattr(settings, "mcp_service_api_key", "")

    if not url:
        msg = "MCP_SERVICE_URL is not configured. Set it in your environment or .env file."
        raise ValueError(msg)

    return url.rstrip("/"), api_key or ""


def _headers(api_key: str) -> dict[str, str]:
    """Build standard headers for MCP service requests."""
    h = {"Content-Type": "application/json"}
    if api_key:
        h["x-api-key"] = api_key
    return h


def is_service_configured() -> bool:
    """Check whether the MCP service URL is configured (non-empty)."""
    try:
        _get_mcp_service_settings()
        return True
    except (ValueError, Exception):
        return False


# ---------------------------------------------------------------------------
# Registry proxy functions
# ---------------------------------------------------------------------------


async def fetch_mcp_servers_async(
    active_only: bool = True,
) -> list[dict]:
    """Fetch MCP servers from the microservice (async)."""
    try:
        url, api_key = _get_mcp_service_settings()
    except ValueError:
        return []

    params: dict = {}
    if not active_only:
        params["active_only"] = "false"

    try:
        async with httpx.AsyncClient(timeout=30.0) as client:
            resp = await client.get(
                f"{url}/v1/mcp/servers",
                headers=_headers(api_key),
                params=params,
            )
            resp.raise_for_status()
            return resp.json()
    except Exception as e:
        logger.warning("Failed to fetch MCP servers from MCP service: %s", e)
        return []


async def create_mcp_server_via_service(body: dict) -> dict:
    """Create a MCP server via the microservice."""
    url, api_key = _get_mcp_service_settings()
    async with httpx.AsyncClient(timeout=30.0) as client:
        resp = await client.post(
            f"{url}/v1/mcp/servers",
            headers=_headers(api_key),
            json=body,
        )
        resp.raise_for_status()
        return resp.json()


async def test_context_product_via_service(body: dict) -> dict:
    """Test Connection for a Context Product.

    The same 120-second budget as the registration, because it does the same
    work: a cold governed product answers `tools/list` in seconds rather than
    milliseconds, and a shorter cap here would report a timeout for a product
    that registers perfectly well.
    """
    url, api_key = _get_mcp_service_settings()
    async with httpx.AsyncClient(timeout=120.0) as client:
        resp = await client.post(
            f"{url}/v1/mcp/context-products/test",
            headers=_headers(api_key),
            json=body,
        )
        if resp.status_code >= 400:
            detail = ""
            try:
                detail = str((resp.json() or {}).get("detail") or "")
            except Exception:  # noqa: BLE001
                detail = resp.text[:300]
            return {"success": False,
                    "message": detail or f"Test failed ({resp.status_code})."}
        return resp.json()


async def list_context_products_via_service(body: dict) -> list[dict]:
    """The products a set of Helix credentials may read.

    Same passthrough reasoning as the registration below: the token mint and
    the call to Helix live in the service that opens connections, not here.

    Shorter timeout than the registration, because this is typed against: it
    runs while somebody is filling in a form and a slow answer is worse than a
    quick failure they can retry.
    """
    url, api_key = _get_mcp_service_settings()
    async with httpx.AsyncClient(timeout=45.0) as client:
        resp = await client.post(
            f"{url}/v1/mcp/context-products",
            headers=_headers(api_key),
            json=body,
        )
        if resp.status_code >= 400:
            detail = ""
            try:
                detail = str((resp.json() or {}).get("detail") or "")
            except Exception:  # noqa: BLE001
                detail = resp.text[:300]
            raise ValueError(detail or f"Could not list products ({resp.status_code}).")
        return resp.json()


async def register_context_product_via_service(body: dict) -> dict:
    """Register a Helix Context Product as an MCP server, in one call.

    A passthrough, deliberately: the derivation — which transport, which URL,
    where the token endpoint is, what shape the auth block takes — belongs in
    one place, and that place is the MCP service, which is what actually opens
    the connection. Re-deriving any of it here would give the platform two
    answers to "how do I reach a Context Product", and the one that is wrong
    would be whichever was changed last.

    **The timeout is longer than the other calls here for a reason.** This route
    verifies before it saves: it mints a token, fetches the product's published
    client configuration, and lists its tools. A cold governed product answers
    `tools/list` in seconds rather than milliseconds, and a 30-second cap would
    fail the registration of exactly the products worth registering.
    """
    url, api_key = _get_mcp_service_settings()
    async with httpx.AsyncClient(timeout=120.0) as client:
        resp = await client.post(
            f"{url}/v1/mcp/servers/from-context-product",
            headers=_headers(api_key),
            json=body,
        )
        # NOT `raise_for_status`. Every failure this route reports is something
        # the person filling in the form can fix — a wrong secret, a product
        # they have no grant on — and each carries a sentence saying which. A
        # bare HTTPStatusError discards that sentence and shows a status code.
        if resp.status_code >= 400:
            detail = ""
            try:
                detail = str((resp.json() or {}).get("detail") or "")
            except Exception:  # noqa: BLE001
                detail = resp.text[:300]
            err = ValueError(detail or f"Registration failed ({resp.status_code}).")
            # CARRY THE CONFLICT STATUS. Everything here becomes a 400 by
            # default because it is caller-fixable, and 409 is too -- but the
            # dialog can only put the message on the name field if it can tell
            # a name clash apart from a bad secret, and the sentence is the
            # wrong thing to pattern-match on.
            if resp.status_code == 409:
                err.status_code = 409
            raise err
        return resp.json()


async def get_mcp_server_via_service(server_id: str) -> dict | None:
    """Get an MCP server by ID via the microservice."""
    url, api_key = _get_mcp_service_settings()
    async with httpx.AsyncClient(timeout=30.0) as client:
        resp = await client.get(
            f"{url}/v1/mcp/servers/{server_id}",
            headers=_headers(api_key),
        )
        if resp.status_code == 404:
            return None
        resp.raise_for_status()
        return resp.json()


async def update_mcp_server_via_service(server_id: str, body: dict) -> dict | None:
    """Update an MCP server via the microservice."""
    url, api_key = _get_mcp_service_settings()
    async with httpx.AsyncClient(timeout=30.0) as client:
        resp = await client.put(
            f"{url}/v1/mcp/servers/{server_id}",
            headers=_headers(api_key),
            json=body,
        )
        if resp.status_code == 404:
            return None
        resp.raise_for_status()
        return resp.json()


async def delete_mcp_server_via_service(server_id: str) -> bool:
    """Delete an MCP server via the microservice."""
    url, api_key = _get_mcp_service_settings()
    async with httpx.AsyncClient(timeout=30.0) as client:
        resp = await client.delete(
            f"{url}/v1/mcp/servers/{server_id}",
            headers=_headers(api_key),
        )
        if resp.status_code == 404:
            return False
        resp.raise_for_status()
        return True


# ---------------------------------------------------------------------------
# Test connection / Probe
# ---------------------------------------------------------------------------


async def test_mcp_connection_via_service(body: dict) -> dict:
    """Test an MCP connection via the microservice."""
    url, api_key = _get_mcp_service_settings()
    async with httpx.AsyncClient(timeout=60.0) as client:
        resp = await client.post(
            f"{url}/v1/mcp/test-connection",
            headers=_headers(api_key),
            json=body,
        )
        resp.raise_for_status()
        return resp.json()


async def probe_mcp_server_via_service(server_id: str) -> dict:
    """Probe a registered MCP server via the microservice."""
    url, api_key = _get_mcp_service_settings()
    async with httpx.AsyncClient(timeout=60.0) as client:
        resp = await client.post(
            f"{url}/v1/mcp/servers/{server_id}/probe",
            headers=_headers(api_key),
        )
        resp.raise_for_status()
        return resp.json()


# ---------------------------------------------------------------------------
# Tool discovery and invocation
# ---------------------------------------------------------------------------


async def list_tools_via_service(
    server_id: str,
    session_context: str | None = None,
) -> list[dict]:
    """Discover tools on an MCP server via the microservice.

    Returns a list of dicts with keys: name, description, input_schema.
    """
    url, api_key = _get_mcp_service_settings()
    body: dict = {}
    if session_context:
        body["session_context"] = session_context

    async with httpx.AsyncClient(timeout=60.0) as client:
        resp = await client.post(
            f"{url}/v1/mcp/servers/{server_id}/tools",
            headers=_headers(api_key),
            json=body,
        )
        resp.raise_for_status()
        data = resp.json()
        return data.get("tools", [])


async def invoke_tool_via_service(
    server_id: str,
    tool_name: str,
    arguments: dict[str, Any] | None = None,
    session_context: str | None = None,
) -> dict:
    """Invoke a tool on an MCP server via the microservice.

    Returns a dict with keys: success, content (list of items), error.
    """
    url, api_key = _get_mcp_service_settings()
    body = {
        "server_id": server_id,
        "tool_name": tool_name,
        "arguments": arguments or {},
    }
    if session_context:
        body["session_context"] = session_context

    async with httpx.AsyncClient(timeout=TOOL_INVOKE_TIMEOUT_SECONDS) as client:
        resp = await client.post(
            f"{url}/v1/mcp/tools/invoke",
            headers=_headers(api_key),
            json=body,
        )
        resp.raise_for_status()
        return resp.json()
