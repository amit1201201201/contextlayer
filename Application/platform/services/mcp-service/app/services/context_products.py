"""Registering a Helix Context Product as an MCP server, in one call.

**The gap between "possible" and "used".** With Streamable HTTP and token minting
in place, a Context Product *can* be registered by hand: pick the transport, type
the `/v2/mcp/{id}/rpc` URL, work out that the token endpoint is `/v2/oauth/token`,
paste a client id and secret into the right shape. Every one of those is a step
where a person gets it wrong once and concludes the integration is broken.

Helix already publishes the answers. `GET /v2/mcp/{product_id}/client-config`
returns the transport, the URL, the token endpoint and the binding — it exists
precisely so nobody has to derive them. Nothing consumed it. So this does:
credentials in, a registered, connected, tool-listed server out.

**It verifies before it saves.** The product is fetched, a token is minted, the
tools are listed — and only then is the row written. A registration that saves
first and discovers the credentials are wrong later leaves a broken entry in a
catalogue whose whole job is to say what is available.

**The binding is recorded in the description, not just in the row.** A product
grant that is unpinned follows whatever is released to its stage, so the same
registered server answers differently after a release. Somebody reading the
catalogue is entitled to see that without opening Helix.

**The secret is never returned and never logged.** It goes to Key Vault through
the same path every other secret here takes, and the response says which product
and which tools, not which credential.
"""

from __future__ import annotations

import logging
from typing import Any
from uuid import UUID

import httpx
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.registry import McpRegistryCreate, McpRegistryRead
from app.services import registry_service
from app.services.tool_service import list_tools_from_config

logger = logging.getLogger(__name__)

#: Long enough for a governed product to answer a `tools/list` on a cold start,
#: short enough that a wrong URL fails while somebody is still looking at the
#: screen rather than after they have moved on.
PROBE_TIMEOUT = 30.0


class RegistrationError(Exception):
    """A registration that cannot honestly be saved, with the reason a person
    can act on rather than a stack trace."""


async def _client_config(gateway_url: str, product_id: UUID, token: str) -> dict[str, Any]:
    async with httpx.AsyncClient(timeout=PROBE_TIMEOUT) as client:
        response = await client.get(
            f"{gateway_url}/v2/mcp/{product_id}/client-config",
            headers={"Authorization": f"Bearer {token}"},
        )
    if response.status_code == 401:
        raise RegistrationError(
            "Helix accepted the credentials but refused this product. The "
            "service account has no grant on it — ask the product owner for "
            "access, then register again.")
    if response.status_code >= 400:
        raise RegistrationError(
            f"Helix answered {response.status_code} for this product. Check the "
            f"product id.")
    return response.json()


async def _mint(gateway_url: str, client_id: str, client_secret: str) -> str:
    payload = {"grant_type": "client_credentials",
               "client_id": client_id, "client_secret": client_secret}
    async with httpx.AsyncClient(timeout=PROBE_TIMEOUT) as client:
        try:
            response = await client.post(f"{gateway_url}/v2/oauth/token", json=payload)
            if response.status_code >= 400:
                response = await client.post(f"{gateway_url}/v2/oauth/token", data=payload)
        except httpx.HTTPError as exc:
            raise RegistrationError(
                f"Could not reach {gateway_url}: {exc}. Check the Gateway URL "
                f"and that this service can route to it.") from exc
    if response.status_code >= 400:
        # A credential problem and a connectivity problem need different fixes,
        # and an operator told "unreachable" will go and check the network.
        raise RegistrationError(
            "The Gateway rejected these credentials. Check the client id and "
            "secret; a secret is shown once when the service account is created "
            "and cannot be read back afterwards.")
    token = str((response.json() or {}).get("access_token") or "")
    if not token:
        raise RegistrationError("The Gateway returned no access token.")
    return token


async def list_context_products(
    *, gateway_url: str, client_id: str, client_secret: str
) -> list[dict[str, Any]]:
    """Every product these credentials may read, with its name.

    So the registration form can offer a NAME. It asked for a product UUID
    typed by hand, which nobody has memorised and nobody can check -- a
    mistyped one is indistinguishable from a missing grant, and both come back
    as "Helix answered 404 for this product".

    Asked with the consumer's own token, so the list is exactly what this
    credential can reach: `/v2/consume/products` returns the granted products
    and nothing else. A picker built from an admin's view of the catalogue
    would offer products the credential has no grant on, which is the same
    dead end wearing a dropdown.
    """
    gateway = gateway_url.rstrip("/")
    token = await _mint(gateway, client_id, client_secret)

    async with httpx.AsyncClient(timeout=PROBE_TIMEOUT) as client:
        try:
            response = await client.get(
                f"{gateway}/v2/consume/products",
                headers={"Authorization": f"Bearer {token}"},
            )
        except httpx.HTTPError as exc:
            raise RegistrationError(
                f"Authenticated, but could not list products at {gateway}: "
                f"{exc}") from exc

    if response.status_code >= 400:
        raise RegistrationError(
            f"Helix answered {response.status_code} when listing this "
            f"credential's products.")

    payload = response.json() or {}
    products = payload.get("products") or []
    if not products:
        # Not an error. The credential is valid and reaches nothing, which is a
        # grant problem with a specific fix, and saying so here saves a round
        # trip through a failed registration.
        raise RegistrationError(
            "These credentials are valid but carry no grants, so there is no "
            "product to register. Issue a grant to this consumer in Context "
            "Helix — Catalogue, Consumers — and try again.")

    return [
        {"id": str(p.get("product_id") or p.get("id") or ""),
         "name": str(p.get("name") or "(unnamed)"),
         # THE GRANT'S OWN STAGE, not the token's. `payload["stage"]` is one
         # value for the whole token -- minted as the FIRST grant's stage -- so
         # a credential holding a UAT grant and a Prod grant reported the same
         # stage for both. Each product carries its own, and it is the accurate
         # one.
         "stage": p.get("stage") or payload.get("stage"),
         "version": p.get("version"),
         "pinned": bool(p.get("pinned")),
         "scopes": p.get("scopes") or []}
        for p in products
    ]


async def verify_context_product(
    *, gateway_url: str, product_id: UUID, client_id: str, client_secret: str
) -> dict[str, Any]:
    """Everything registration does EXCEPT writing the row.

    Extracted so Test Connection and Register cannot disagree. A test that runs
    a lighter check than the save it precedes is worse than no test: it passes,
    and then the save fails on the step the test skipped.

    Returns the resolved endpoint, the auth block and the tools, so the caller
    either reports them or saves them.
    """
    gateway = gateway_url.rstrip("/")

    token = await _mint(gateway, client_id, client_secret)
    config = await _client_config(gateway, product_id, token)

    binding = config.get("binding") or {}
    registration = (config.get("agent_builder") or {}).get("registration") or {}

    # Helix's own answer for its own URL, rather than one assembled here. Two
    # places building the same URL is how a path change ships broken to one of
    # them; `client-config` exists to be the single answer.
    url = str(registration.get("url") or f"{gateway}/v2/mcp/{product_id}")
    if not url.endswith("/rpc"):
        # The Streamable HTTP mount. The bare path is the legacy JSON-RPC route
        # and returns no session header, which a spec-conformant client treats
        # as a failed handshake.
        url = f"{url.rstrip('/')}/rpc"

    auth = {
        "type": "oauth_client_credentials",
        "token_url": f"{gateway}/v2/oauth/token",
        "client_id": client_id,
        "client_secret": client_secret,
    }

    # PROBE BEFORE SAVING. A row written first and found broken afterwards sits
    # in a catalogue whose entire job is to say what is available.
    probe_config = {"transport": "streamable_http", "url": url, "auth": auth}
    try:
        tools = await list_tools_from_config(probe_config, server_name="context-product-probe")
    except Exception as exc:  # noqa: BLE001
        raise RegistrationError(
            f"Reached Helix and authenticated, but could not list tools at {url}: "
            f"{exc}") from exc
    if not tools:
        raise RegistrationError(
            f"Connected to {url} and it advertised no tools. The grant may carry "
            f"no scopes — a consumer with no scopes sees an empty tool list "
            f"rather than an error.")

    return {"url": url, "auth": auth, "tools": tools,
            "config": config, "binding": binding}


async def register_context_product(
    session: AsyncSession,
    *,
    gateway_url: str,
    product_id: UUID,
    client_id: str,
    client_secret: str,
    server_name: str | None = None,
    deployment_env: str = "UAT",
    created_by: str | None = None,
    org_id: UUID | None = None,
    dept_id: UUID | None = None,
    visibility: str = "private",
    public_scope: str | None = None,
    public_dept_ids: list | None = None,
    is_active: bool = True,
    status: str = "connected",
    approval_status: str = "approved",
    requested_by=None,
    request_to=None,
    created_by_id=None,
    products: list[str] | None = None,
) -> tuple[McpRegistryRead, list[dict[str, str]]]:
    """Verify, then register. Returns `(row, tools)`."""
    verified = await verify_context_product(
        gateway_url=gateway_url, product_id=product_id,
        client_id=client_id, client_secret=client_secret)
    url, auth = verified["url"], verified["auth"]
    tools, config, binding = (
        verified["tools"], verified["config"], verified["binding"])

    name = server_name or f"helix-{config.get('product_name') or product_id}"
    pinned = bool(binding.get("pinned"))
    # THE TWO FACTS A READER NEEDS, and nothing else. This was a sentence
    # carrying two UUIDs -- the product id and the version id -- neither of
    # which anybody can read, in a column that truncates after a few words. The
    # product is already the server's name; what is missing from the row is
    # which Helix stage the credential reads and which version answers.
    stage_label = str(binding.get("stage") or "prod").upper()
    version_label = binding.get("product_version") or (
        # No number published: name the pin by its id rather than claim there
        # is none, because "follows latest" would be a different guarantee.
        f"version {str(binding.get('product_version_id'))[:8]}" if pinned else None
    )
    description = (
        f"{stage_label} · {version_label}" if version_label
        else f"{stage_label} · follows latest release"
    )

    row = await registry_service.create_server(session, McpRegistryCreate(
        server_name=name,
        description=description,
        mode="streamable_http",
        url=url,
        auth=auth,
        created_by=created_by,
        created_by_id=created_by_id,
        deployment_env=deployment_env,
        # NOT ALWAYS "connected". A request-only role's server is created
        # pending and inactive; hardcoding these published it immediately.
        status=status,
        is_active=is_active,
        approval_status=approval_status,
        requested_by=requested_by,
        request_to=request_to,
        org_id=org_id,
        dept_id=dept_id,
        visibility=visibility,
        # AND SO IS THE SCOPE. "public" without one of these is not a broader
        # visibility, it is a row no access branch matches -- narrower than
        # private, which is at least visible to its author.
        public_scope=public_scope,
        public_dept_ids=[str(d) for d in public_dept_ids] if public_dept_ids else None,
        # PASSED THROUGH. The dialog has always had an "Available in" choice and
        # this path dropped it, so a Context Product registered for Agent Fabric
        # alone was stored with no targeting at all.
        products=products,
    ))
    logger.info(
        "Registered Helix Context Product %s as MCP server '%s' with %d tool(s).",
        product_id, name, len(tools))
    return row, [{"name": t.name, "description": t.description or ""} for t in tools]
