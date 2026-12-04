"""Ask a governed Context Helix product (plan 6.6), as the canvas Context Product node does: the product's MCP endpoint
on the Helix gateway (same tools, same arguments), with a service account whose grant decides what the app may read
(scopes, masking, release binding).

    from agenthelix import context

    found = context.ask("What is the probation period for grade G5?")
    found["answer"], found["citations"], found["product_version"]
    clause = context.concept(found["citations"][0]["path"])        # the cited text itself

**Bound through the platform** (`helix bind context-product "<name>"`): nothing to configure. The gateway holds
the credential, pinned to the version your stage was bound or promoted with; pass `product=` (its name) or set
HELIX_CONTEXT_PRODUCT. Any MCP client can connect with `context.mcp_client("<name>")`.

**Or with your own service account** (a Share from Helix), in helix.yaml (`env:`), the secret stored by
`helix secrets set context-client-secret`:

    HELIX_CONTEXT_URL: https://helix.example.com
    HELIX_CONTEXT_CLIENT_ID: <the service account's client id>
    HELIX_CONTEXT_CLIENT_SECRET: ${secret:context-client-secret}
    HELIX_CONTEXT_PRODUCT: <product id>          # or pass product= to each call
"""
from __future__ import annotations

import os
import threading
import time
from urllib.parse import quote

from agenthelix import _gateway
from agenthelix._gateway import HelixError

__all__ = ["ask", "ask_live", "concept", "mcp_client", "query", "search"]

_token: dict = {}
_lock = threading.Lock()


def _settings(product: str | None) -> tuple[str, str]:
    base, product = os.environ.get("HELIX_CONTEXT_URL", ""), product or os.environ.get("HELIX_CONTEXT_PRODUCT", "")
    missing = [n for n, v in (("HELIX_CONTEXT_URL", base), ("HELIX_CONTEXT_CLIENT_ID", os.environ.get(
        "HELIX_CONTEXT_CLIENT_ID")), ("HELIX_CONTEXT_CLIENT_SECRET", os.environ.get("HELIX_CONTEXT_CLIENT_SECRET")),
        ("HELIX_CONTEXT_PRODUCT (or product=)", product)) if not v]
    if missing:
        raise HelixError(0, f"Context Helix is not configured: set {', '.join(missing)}")
    return base.rstrip("/"), product


def _access_token(base: str) -> str:
    """Client-credentials token, reused until a minute before it expires."""
    with _lock:
        if _token.get("base") == base and _token.get("until", 0) > time.monotonic():
            return _token["value"]
        got = _gateway.request("POST", "/v2/oauth/token", {
            "grant_type": "client_credentials", "client_id": os.environ["HELIX_CONTEXT_CLIENT_ID"],
            "client_secret": os.environ["HELIX_CONTEXT_CLIENT_SECRET"]}, base=base)
        _token.update(base=base, value=got["access_token"],
                      until=time.monotonic() + max(60, int(got.get("expires_in", 3600)) - 60))
        return _token["value"]


def _bound() -> bool:
    """Through the platform's gateway: the app runs on the platform and has no credentials of its own."""
    return not os.environ.get("HELIX_CONTEXT_URL") and _gateway.configured()


def mcp_client(product: str | None = None) -> dict:
    """Where an MCP client reaches a bound product: streamable HTTP through the gateway, with the app's key."""
    product = product or os.environ.get("HELIX_CONTEXT_PRODUCT", "")
    if not product:
        raise HelixError(0, "say which product: context.mcp_client(\"<name>\") or set HELIX_CONTEXT_PRODUCT")
    base, key = _gateway._config()
    return {"url": f"{base}/context/{quote(product, safe='')}", "transport": "streamable_http",
            "headers": {"Authorization": f"Bearer {key}"}}


def _tool(name: str, arguments: dict, product: str | None) -> dict:
    """One MCP tools/call. A refusal (no grant, wrong scope, nothing to answer from) raises HelixError with the
    gateway's own sentence."""
    body = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": arguments}}
    if _bound():
        product = product or os.environ.get("HELIX_CONTEXT_PRODUCT", "")
        if not product:
            raise HelixError(0, "say which product: product=\"<name>\" or set HELIX_CONTEXT_PRODUCT")
        return _result(_gateway.request("POST", f"/context/{quote(product, safe='')}", body))
    base, product = _settings(product)
    try:
        out = _gateway.request("POST", f"/v2/mcp/{product}", body, base=base, key=_access_token(base))
    except HelixError as exc:
        if exc.status != 401:
            raise
        _token.clear()   # revoked or expired early: one fresh token, then give up
        out = _gateway.request("POST", f"/v2/mcp/{product}", body, base=base, key=_access_token(base))
    return _result(out)


def _result(out: dict) -> dict:
    if "error" in out:
        raise HelixError(400, (out["error"] or {}).get("message") or "Context Helix refused the call")
    result = out.get("result") or {}
    text = "".join(i.get("text", "") for i in result.get("content") or [])
    if result.get("isError"):
        raise HelixError(403, text or "Context Helix refused the call")
    payload = result.get("structuredContent")
    return payload if isinstance(payload, dict) else {"text": text}


def ask(question: str, *, product: str | None = None) -> dict:
    """A grounded answer: {"answer", "citations": [{"path", "title", ...}], "product_version", ...}."""
    return _tool("ask_question", {"question": question}, product)


def search(query: str, *, product: str | None = None, limit: int = 10) -> dict:
    """The product's concepts matching `query` (the server caps `limit` at 50)."""
    return _tool("search_concepts", {"query": query, "limit": limit}, product)


def concept(path: str, *, product: str | None = None) -> dict:
    """One concept by its path (e.g. a citation's `path`): its text and metadata."""
    return _tool("get_concept", {"path": path}, product)


# Data, under the grant's row filters and field masking. Both need the `data:query` scope on the binding:
#   helix bind context-product "HR Policy" --scopes answer:read,search:read,concept:read,index:read,data:query
def query(table: str, *, columns: list[str] | None = None, limit: int = 100, product: str | None = None) -> dict:
    """Rows of a table in the product (`table` is its concept path, e.g. "hr_db/tables/public--employees", from
    `search`). There is no SQL, deliberately: the platform builds the query, so what comes back is only what the
    app may see -- a short result can be a policy outcome, not an empty table. The server caps `limit` at 500."""
    return _tool("query_table", {"concept_path": table, "limit": limit} | ({"columns": columns} if columns else {}),
                 product)


def ask_live(question: str, *, product: str | None = None) -> dict:
    """A question answered from live data AND the product's definitions ("how many notice days does Priya have
    left, and what happens if she leaves now?"): Helix writes and checks the SQL itself, then cites both."""
    return _tool("ask_with_live_data", {"question": question}, product)
