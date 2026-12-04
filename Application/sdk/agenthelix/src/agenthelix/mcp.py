"""The MCP servers bound to this app (`helix bind mcp <name>`), through the platform: only the binding's tools, with
the server's own credentials kept in the platform.

    from agenthelix import mcp

    mcp.tools("jira")                                     # [{"name", "description", "inputSchema"}]
    mcp.call("jira", "search_issues", query="open bugs")  # {"content": [...], "isError": False}

    # any MCP client (e.g. langchain-mcp-adapters' MultiServerMCPClient) can connect directly:
    MultiServerMCPClient({"jira": mcp.connection("jira")})

LangChain tools: `agenthelix.langchain.mcp_tools("jira")`.
"""
from __future__ import annotations

from urllib.parse import quote

from . import _gateway, trace
from ._gateway import HelixError

__all__ = ["HelixError", "call", "connection", "tools"]


def connection(server: str) -> dict:
    """Where an MCP client reaches this bound server: streamable HTTP, authenticated with the app's key."""
    base, key = _gateway._config()
    return {"url": f"{base}/mcp/{quote(server, safe='')}", "transport": "streamable_http",
            "headers": {"Authorization": f"Bearer {key}"}}


def _rpc(server: str, method: str, params: dict | None = None) -> dict:
    out = _gateway.request("POST", f"/mcp/{quote(server, safe='')}",
                           {"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}})
    if "error" in out:
        raise HelixError(400, (out["error"] or {}).get("message") or f"{method} refused", "mcp_error")
    return out.get("result") or {}


def tools(server: str) -> list[dict]:
    """The tools this app may call on the server (the binding's allowlist, or every tool)."""
    return _rpc(server, "tools/list").get("tools") or []


def call(server: str, tool: str, **arguments) -> dict:
    """Call one tool. A tool that reports failure raises HelixError with its message."""
    with trace.span(f"{server}.{tool}", kind="tool", input=arguments) as span:
        result = _rpc(server, "tools/call", {"name": tool, "arguments": arguments})
        text = "".join(i.get("text", "") for i in result.get("content") or [] if isinstance(i, dict))
        span.output = text or result
        if result.get("isError"):
            raise HelixError(502, text or f"{tool} failed", "tool_error")
    return result
