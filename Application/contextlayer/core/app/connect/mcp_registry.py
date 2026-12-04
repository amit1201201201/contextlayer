"""The INBOUND MCP registry — external servers this organisation consumes.

**The page Helix never had.** Helix's Catalogue already has a page called "MCP
Servers", and it lists the endpoints Helix *exposes* — one per context product,
with the grants behind each. That is the outbound direction. Agent Fabric's page
of the same name is the opposite: a registry of external MCP servers the
organisation *consumes*, with a URL, a transport, credentials and an approval
state. Two different pages that were given one name, and only one of them
existed here.

So a Helix steward could not answer "which MCP servers are our context pipelines
allowed to talk to" — the question Doc 08 §3.2 specifies an answer for.

**This does not build a second registry.** `agentcore_mcp_registry` behind
`platform/services/mcp-service` is already the organisation's shelf, already
carries the manifest pinning and approval state, and is already what Agent
Fabric's page writes. Helix reads the same shelf through the same service, scoped
by the `products` column — exactly the shape the model registry took. A parallel
Helix table would have meant two answers to "which servers are approved", and the
one nobody was looking at would be the one that was wrong.

**Read-only from here, deliberately.** Registration, approval and credential
storage stay in mcp-service, which owns the Key Vault references and the
manifest-pinning logic. Helix lists what it may consume and invokes tools through
it; anything that changes the shelf goes through the service that owns it. A
second writer with different validation is how two products come to disagree
about what a valid registration is.

**Nothing here raises for an unreachable service.** The MCP catalogue is a
supporting surface: a Helix page that 500s because a sibling service is restarting
is worse than one that says the catalogue is unavailable and renders the rest.
"""

from __future__ import annotations

import logging
from typing import Any

import httpx

from ..config import get_settings

log = logging.getLogger(__name__)

#: Which product is asking. Every call carries it, so a server registered for
#: Agent Fabric alone never appears on a Helix page.
PRODUCT = "helix"

#: Short. This sits behind an interactive page, and a catalogue that takes
#: fifteen seconds to say "unavailable" has already lost the reader.
TIMEOUT = 8.0


class RegistryUnavailable(Exception):
    """mcp-service could not be reached. A degraded page, never a 500."""


def _endpoint() -> tuple[str, dict[str, str]]:
    settings = get_settings()
    url = str(getattr(settings, "mcp_service_url", "") or "").rstrip("/")
    if not url:
        raise RegistryUnavailable(
            "No MCP service is configured. Set HELIX_MCP_SERVICE_URL to the "
            "platform mcp-service, or leave the MCP catalogue unused."
        )
    headers = {"Accept": "application/json"}
    key = str(getattr(settings, "mcp_service_api_key", "") or "")
    if key:
        headers["X-API-Key"] = key
    return url, headers


def list_servers(*, active_only: bool = False) -> list[dict[str, Any]]:
    """Every MCP server this product may consume.

    `active_only=False` by default: a steward looking at the catalogue needs to
    see the server that is registered and switched off, because "it is not in
    the list" and "it is in the list and disabled" call for different actions.
    """
    url, headers = _endpoint()
    try:
        response = httpx.get(
            f"{url}/v1/mcp/servers",
            params={"products": PRODUCT, "active_only": str(active_only).lower()},
            headers=headers, timeout=TIMEOUT,
        )
        response.raise_for_status()
    except httpx.HTTPError as exc:
        log.warning("MCP registry unreachable at %s: %s", url, exc)
        raise RegistryUnavailable(
            f"The MCP catalogue service did not answer ({type(exc).__name__}). "
            f"Servers already registered are unaffected; this page cannot list "
            f"them until the service is reachable."
        ) from exc

    rows = response.json()
    return rows if isinstance(rows, list) else []


def list_tools(server_id: str) -> list[dict[str, Any]]:
    """The tools one registered server advertises, live.

    Live rather than from a stored snapshot: a tool list that changed since
    registration is exactly what a steward needs to see, and it is what the
    manifest-pinning check in mcp-service exists to catch. A cached list would
    hide the change this page is for.
    """
    url, headers = _endpoint()
    try:
        response = httpx.get(
            f"{url}/v1/mcp/servers/{server_id}/tools",
            headers=headers, timeout=TIMEOUT * 3,
        )
        response.raise_for_status()
    except httpx.HTTPError as exc:
        raise RegistryUnavailable(
            f"Could not list tools for this server ({type(exc).__name__}). It "
            f"may be unreachable, or its credentials may have been rotated."
        ) from exc

    payload = response.json()
    if isinstance(payload, dict):
        return list(payload.get("tools") or [])
    return payload if isinstance(payload, list) else []


def invoke(server_id: str, tool: str, arguments: dict[str, Any]) -> dict[str, Any]:
    """Call one tool on a registered server, through the owning service.

    Helix does not open MCP connections itself. mcp-service holds the transport
    clients, the session pool and the credential resolution; duplicating any of
    that here would mean two implementations of the same handshake, and the
    codebase has already been bitten by two readers of one thing disagreeing.
    """
    url, headers = _endpoint()
    try:
        response = httpx.post(
            f"{url}/v1/mcp/servers/{server_id}/tools/{tool}/invoke",
            json={"arguments": arguments},
            headers={**headers, "Content-Type": "application/json"},
            timeout=TIMEOUT * 8,
        )
        response.raise_for_status()
    except httpx.HTTPError as exc:
        raise RegistryUnavailable(
            f"The tool call did not complete ({type(exc).__name__})."
        ) from exc
    return response.json()


def register(
    *,
    server_name: str,
    url: str,
    transport: str = "streamable_http",
    description: str | None = None,
    headers: dict[str, str] | None = None,
    auth: dict[str, Any] | None = None,
    also_agentfabric: bool = False,
) -> dict[str, Any]:
    """Register an external MCP server onto the shared shelf, from Helix.

    **A write, and the one exception to this module being read-only.** The
    docstring above says registration stays with the service that owns the
    shelf, and it still does: this posts to mcp-service and that service writes
    the row, mints nothing itself, and puts the credentials in the same vault
    every other registration uses. What Helix gains is the ability to START the
    registration without leaving the product — not a second writer.

    **`products` is set here and not left to the service.** A server registered
    from Helix defaults to Helix alone; offering it to Agent Fabric is a
    deliberate tick, because a server reachable from one product's network is
    not automatically reachable from the other's, and a row that claims
    otherwise fails at somebody else's first tool call.
    """
    url_base, headers_out = _endpoint()
    products = ["helix", "agentfabric"] if also_agentfabric else ["helix"]
    payload: dict[str, Any] = {
        "server_name": server_name,
        "description": description,
        "mode": transport,
        "url": url,
        "products": products,
        # Helix has no UAT/PROD lifecycle for catalogue entries yet, so this is
        # stated once here rather than guessed at per call site. When Helix grows
        # environments this is the single line that changes.
        "deployment_env": "UAT",
    }
    if headers:
        payload["headers"] = headers
    if auth:
        payload["auth"] = auth

    try:
        response = httpx.post(
            f"{url_base}/v1/mcp/servers",
            json=payload,
            headers={**headers_out, "Content-Type": "application/json"},
            timeout=TIMEOUT * 8,
        )
    except httpx.HTTPError as exc:
        raise RegistryUnavailable(
            f"The MCP catalogue service did not answer ({type(exc).__name__}). "
            f"Nothing was registered."
        ) from exc

    if response.status_code >= 400:
        # The service verifies before it saves and answers with a sentence
        # naming what to fix -- a wrong secret, an endpoint that speaks the older
        # transport. Replacing that with a status code sends somebody to raise a
        # ticket for something they could have corrected.
        detail = ""
        try:
            detail = str((response.json() or {}).get("detail") or "")
        except Exception:  # noqa: BLE001
            detail = response.text[:300]
        # A 500 from the service carries FastAPI's stock "Internal Server Error"
        # in `detail`, which tells the reader nothing they can act on and reads
        # as though Helix broke. Say where it came from and what to look at --
        # the cause is in that service's log, not this one's.
        if response.status_code >= 500 and detail.strip().lower() in (
            "", "internal server error"
        ):
            detail = (
                f"The MCP catalogue service failed while registering this server "
                f"(HTTP {response.status_code}). Nothing was written. Its own log "
                f"has the cause — a missing secret store is the usual one."
            )
        raise RegistryUnavailable(detail or f"Registration failed ({response.status_code}).")

    return response.json()
