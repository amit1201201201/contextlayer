"""Streamable HTTP client — the transport MCP standardised on in 2025.

**Why the catalogue was empty.** This service supported `stdio` and `sse`, and
picked between them by config shape: a `command` key meant stdio, a `url` key
meant SSE. So every HTTP MCP server was assumed to speak the 2024 two-endpoint
transport — a long-lived `GET` that streams events, plus a separate `POST` for
messages. Streamable HTTP replaced that with ONE endpoint answering `POST`,
`GET` and `DELETE`, carrying the session in an `Mcp-Session-Id` header.

Helix serves Streamable HTTP. So does almost everything shipped since mid-2025.
No number of retries against an SSE handshake will connect to one, which means
"No MCP servers found" was never an empty catalogue — it was a catalogue that
could not accept the servers people actually have.

**A sibling, not a replacement.** `MCPSseClient` stays: plenty of deployed
servers still speak only the old transport, and removing it to add this one
would break them for nothing.

**The interface is deliberately identical** to `MCPSseClient` —
`connect_to_server`, `run_tool`, `set_session_context`, `disconnect` — so
`tool_service` chooses a client and then stops caring which one it holds. A
transport that needed its own call sites would leak into every caller and the
next transport would too.
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from typing import Any
from urllib.parse import urlparse

import httpx
from mcp import ClientSession

from app.mcp_clients.helpers import process_headers
from app.mcp_clients.session_manager import MCPSessionManager

logger = logging.getLogger(__name__)

#: A Streamable HTTP read can legitimately stay open while a server thinks. The
#: SSE client's 30s was sized for a transport that streams continuously; a
#: governed answer that plans SQL, executes it and synthesises prose takes
#: longer than that on a cold cache, and cutting it off reads as a broken
#: server rather than as an impatient client.
DEFAULT_READ_TIMEOUT_SECONDS = 300


class MCPStreamableHttpClient:
    def __init__(self, session_manager: MCPSessionManager):
        self.session: ClientSession | None = None
        self._connection_params: dict | None = None
        self._connected = False
        self._session_context: str | None = None
        self._session_manager = session_manager

    async def validate_url(
        self, url: str | None, headers: dict[str, str] | None = None
    ) -> tuple[bool, str]:
        """Check the endpoint before opening a session.

        A Streamable HTTP endpoint is probed with a `POST`, not a `GET` — the
        `GET` is the server's optional notification channel and a perfectly
        healthy server may refuse it. Probing with `GET` is how the SSE client
        would have reported a working Streamable HTTP server as unreachable.
        """
        if not url:
            return False, "URL is required for Streamable HTTP mode."
        parsed = urlparse(url)
        if not parsed.scheme or not parsed.netloc:
            return False, "Invalid URL format. Must include scheme (http/https) and host."

        try:
            async with httpx.AsyncClient(follow_redirects=True) as client:
                response = await client.post(
                    url,
                    timeout=10.0,
                    headers={
                        "Content-Type": "application/json",
                        # Both, as the specification requires: the server may
                        # answer either way and a client that accepts only one
                        # forces it into a shape it may not prefer.
                        "Accept": "application/json, text/event-stream",
                        **(headers or {}),
                    },
                    json={
                        "jsonrpc": "2.0", "id": "probe", "method": "initialize",
                        "params": {
                            "protocolVersion": "2025-11-25",
                            "capabilities": {},
                            "clientInfo": {"name": "helix-agentfabric", "version": "1.0"},
                        },
                    },
                )
        except httpx.HTTPError as exc:
            return False, f"Could not reach the server: {exc}"

        if response.status_code in (401, 403):
            # Reachable and refusing us. Reported as a CREDENTIAL problem, not a
            # connectivity one — they need different fixes and an operator told
            # "unreachable" will go and check the network.
            return False, (
                f"The server answered {response.status_code}: the endpoint is "
                f"reachable but rejected these credentials. Check the auth "
                f"header or token."
            )
        if response.status_code >= 400:
            return False, (
                f"The server answered {response.status_code}. If this endpoint "
                f"speaks the older HTTP+SSE transport, register it with "
                f"mode `sse` instead."
            )
        return True, ""

    async def _connect_to_server(
        self,
        url: str | None,
        headers: dict[str, str] | None = None,
        timeout_seconds: int = 30,
        read_timeout_seconds: int = DEFAULT_READ_TIMEOUT_SECONDS,
    ) -> list:
        validated_headers = process_headers(headers)
        is_valid, error = await self.validate_url(url, validated_headers)
        if not is_valid:
            msg = f"Cannot connect to {url}: {error}"
            raise ValueError(msg)

        self._connection_params = {
            "url": url,
            "headers": validated_headers,
            "timeout_seconds": timeout_seconds,
            "sse_read_timeout_seconds": read_timeout_seconds,
        }
        if not self._session_context:
            self._session_context = f"default_http_{uuid.uuid4().hex[:8]}"

        session = await self._get_or_create_session()
        response = await session.list_tools()
        self._connected = True
        return response.tools

    async def connect_to_server(self, url: str, headers: dict[str, str] | None = None) -> list:
        return await asyncio.wait_for(
            self._connect_to_server(url, headers),
            timeout=self._session_manager.server_timeout,
        )

    def set_session_context(self, context_id: str) -> None:
        self._session_context = context_id

    async def _get_or_create_session(self) -> ClientSession:
        if not self._session_context or not self._connection_params:
            msg = "Session context and params must be set"
            raise ValueError(msg)
        self.session = await self._session_manager.get_session(
            self._session_context, self._connection_params, "streamable_http")
        return self.session

    async def run_tool(self, tool_name: str, arguments: dict[str, Any]) -> Any:
        """Call one tool, retrying once on a dropped connection.

        One retry, not three. A dropped pooled session is worth reconnecting
        for; a tool that fails on its own terms is not, and retrying it bills a
        second ledger entry on the server for the same failure.
        """
        if not self._connected or not self._connection_params:
            msg = "Session not initialized. Call connect_to_server first."
            raise ValueError(msg)

        last_error: Exception | None = None
        for attempt in range(2):
            try:
                # SERIALISED PER SERVER, ACROSS ACQUISITION AND THE CALL.
                #
                # The lock has to cover `_get_or_create_session` as well: the
                # manager health-checks a pooled session by calling `list_tools()`
                # on it, so two callers acquiring at once put two exchanges on the
                # one stream and break the session they are both about to use.
                # See `lock_for_server` in the session manager.
                async with self._session_manager.lock_for_server(
                        self._connection_params, "streamable_http"):
                    session = await self._get_or_create_session()
                    return await asyncio.wait_for(
                        session.call_tool(tool_name, arguments=arguments),
                        timeout=float(self._connection_params.get(
                            "sse_read_timeout_seconds", DEFAULT_READ_TIMEOUT_SECONDS)),
                    )
            except Exception as exc:  # noqa: BLE001, PERF203
                last_error = exc
                text = f"{type(exc).__name__}: {exc}"
                transport_failure = any(
                    marker in text for marker in
                    ("ClosedResource", "Connection closed", "Connection lost",
                     "Transport closed", "Stream closed", "Connection failed")
                )
                if not transport_failure or attempt == 1:
                    raise
                logger.info(
                    "Streamable HTTP session dropped for %r; reconnecting once.",
                    tool_name)
                await self._invalidate_session()
        raise last_error  # pragma: no cover - the loop always returns or raises

    async def _invalidate_session(self) -> None:
        if self._session_context:
            with_suppress = getattr(self._session_manager, "release_session", None)
            if callable(with_suppress):
                try:
                    await with_suppress(self._session_context)
                except Exception:  # noqa: BLE001, S110
                    pass
        self.session = None

    async def disconnect(self) -> None:
        """End the session, server-side as well as locally.

        The `DELETE` is the half that matters: without it the server holds the
        session until its idle timer fires, which on a busy tenant is a slow
        leak of state nobody can see from this end.
        """
        await self._terminate_remote_session()
        await self._invalidate_session()
        self._connected = False

    async def _terminate_remote_session(self) -> None:
        if not self._connection_params or "url" not in self._connection_params:
            return
        session_id = None
        if self.session is not None:
            session_id = getattr(self.session, "session_id", None)
        if not session_id:
            return
        headers = dict(self._connection_params.get("headers") or {})
        headers["Mcp-Session-Id"] = str(session_id)
        try:
            async with httpx.AsyncClient(timeout=5.0) as client:
                await client.delete(self._connection_params["url"], headers=headers)
        except Exception as exc:  # noqa: BLE001
            logger.debug("Unable to DELETE the remote session: %s", exc)
