"""MCP Server Registry CRUD, test-connection, and probe endpoints."""

import logging
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import verify_api_key
from app.config import get_settings
from app.database import get_session
from app.models.registry import (
    McpProbeResponse,
    McpRegistryCreate,
    McpRegistryRead,
    McpRegistryUpdate,
    McpTestConnectionRequest,
    McpTestConnectionResponse,
    McpToolInfo,
)
from app.services import registry_service
from app.services.context_products import (
    RegistrationError,
    list_context_products,
    register_context_product,
    verify_context_product,
)
from app.services.tool_service import list_tools, test_connection

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/v1/mcp", tags=["MCP Registry"])


# ---------------------------------------------------------------------------
# CRUD
# ---------------------------------------------------------------------------


class ContextProductRegistration(BaseModel):
    """One Helix Context Product, registered as an MCP server."""

    gateway_url: str | None = None
    product_id: UUID
    client_id: str
    #: Written straight to Key Vault and never returned. A service account's
    #: secret is shown once at creation and cannot be read back, so a UI that
    #: echoed it here would be the only place it existed in plain text.
    client_secret: str
    server_name: str | None = None
    deployment_env: str = "UAT"
    created_by: str | None = None
    org_id: UUID | None = None
    dept_id: UUID | None = None
    visibility: str = "private"
    #: The half of "public" that says WHO. Dropped here as well as upstream, so
    #: even a caller that sent it correctly stored a NULL scope, and
    #: `_can_access_server` matches a NULL scope on no branch at all.
    public_scope: str | None = None
    public_dept_ids: list[UUID] | None = None
    #: Which sub-products may consume this server. `None` means every product;
    #: it must reach the row as SQL NULL or a real list, never JSON `null`.
    products: list[str] | None = None
    #: APPROVAL STATE, DECIDED BY THE CALLER'S PERMISSIONS, not by this service.
    #: A role that may only REQUEST a server needs the row to arrive pending and
    #: inactive. Creating it live and flipping it afterwards would publish a
    #: server, however briefly, that nobody approved.
    is_active: bool = True
    status: str = "connected"
    approval_status: str = "approved"
    requested_by: UUID | None = None
    request_to: UUID | None = None
    created_by_id: UUID | None = None


class ContextProductRegistrationResponse(BaseModel):
    server: McpRegistryRead
    tools: list[McpToolInfo]
    message: str


class ContextProductLookup(BaseModel):
    """Credentials only. The products follow from them."""

    gateway_url: str | None = None
    client_id: str
    client_secret: str


class ContextProductOption(BaseModel):
    id: str
    name: str
    stage: str | None = None
    #: The release that answers for this grant, and whether it is fixed.
    version: str | None = None
    pinned: bool = False
    scopes: list[str] = []


class ContextProductTest(BaseModel):
    gateway_url: str | None = None
    product_id: UUID
    client_id: str
    client_secret: str


class ContextProductTestResponse(BaseModel):
    success: bool
    message: str
    tools: list[McpToolInfo] = []


def _gateway(supplied: str | None) -> str:
    """Where Helix is: the request's answer, else the deployment's.

    THE URL IS CONFIGURATION, NOT INPUT. There is one Helix per deployment, and
    asking an operator to type its address made them responsible for the one
    field they cannot check -- a wrong host comes back as "those credentials
    are invalid", which sends them to re-read a secret that was fine.

    An explicit value still wins, so a second Helix stays reachable during a
    migration without a redeploy.
    """
    url = (supplied or get_settings().helix_gateway_url or "").strip().rstrip("/")
    if not url:
        raise HTTPException(
            status_code=400,
            detail=(
                "No Helix gateway is configured. Set MCP_SERVICE_HELIX_GATEWAY_URL "
                "on this service, or pass gateway_url with the request."
            ),
        )
    return url


@router.post("/context-products/test", response_model=ContextProductTestResponse)
async def test_context_product(
    body: ContextProductTest,
    _api_key: str = Depends(verify_api_key),
):
    """Test Connection for a Context Product: everything Register does, minus
    the row.

    It runs `verify_context_product`, which is literally the first half of the
    registration -- the same mint, the same client-config read, the same
    `tools/list`. A test that ran a lighter check than the save behind it would
    be worse than no test at all: it would pass, and the save would then fail on
    the step the test skipped.

    Always 200. A failed test is a RESULT, not a transport error, and returning
    400 here makes every client render it as a broken request rather than as
    the answer to the question the button asked.
    """
    try:
        verified = await verify_context_product(
            gateway_url=_gateway(body.gateway_url),
            product_id=body.product_id,
            client_id=body.client_id,
            client_secret=body.client_secret,
        )
    except RegistrationError as exc:
        return ContextProductTestResponse(success=False, message=str(exc))

    tools = verified["tools"]
    return ContextProductTestResponse(
        success=True,
        message=(f"Connected to {verified['url']} and listed {len(tools)} tool"
                 f"{'' if len(tools) == 1 else 's'}."),
        tools=[McpToolInfo(name=t.name, description=t.description or "")
               for t in tools],
    )


@router.post("/context-products", response_model=list[ContextProductOption])
async def lookup_context_products(
    body: ContextProductLookup,
    _api_key: str = Depends(verify_api_key),
):
    """The products these credentials may read, so the form can offer names.

    A POST rather than a GET because it carries a client secret, and a secret
    in a query string ends up in every access log between here and Helix.

    Nothing is written. This is the same verification the registration does --
    mint a token, ask Helix -- run early enough to be useful, so a wrong secret
    is reported while the person is still looking at the field that holds it
    rather than after they have filled in the rest of the form.
    """
    try:
        return await list_context_products(
            gateway_url=_gateway(body.gateway_url),
            client_id=body.client_id,
            client_secret=body.client_secret,
        )
    except RegistrationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post(
    "/servers/from-context-product",
    response_model=ContextProductRegistrationResponse,
    status_code=201,
)
async def register_from_context_product(
    body: ContextProductRegistration,
    session: AsyncSession = Depends(get_session),
    _api_key: str = Depends(verify_api_key),
):
    """Register a Helix Context Product without deriving anything by hand.

    Registering one manually means choosing the transport, typing the
    `/v2/mcp/{id}/rpc` path, knowing the token endpoint is `/v2/oauth/token`, and
    shaping the auth block correctly. Each is a step somebody gets wrong once and
    then concludes the integration is broken. Helix publishes all of it at
    `client-config`; this consumes that rather than asking a person to re-derive
    it.

    The credentials are verified and the tools listed BEFORE the row is written,
    so a failed registration leaves no entry in a catalogue whose job is to say
    what is available.
    """
    try:
        row, tools = await register_context_product(
            session,
            gateway_url=_gateway(body.gateway_url),
            product_id=body.product_id,
            client_id=body.client_id,
            client_secret=body.client_secret,
            server_name=body.server_name,
            deployment_env=body.deployment_env,
            created_by=body.created_by,
            org_id=body.org_id,
            dept_id=body.dept_id,
            visibility=body.visibility,
            public_scope=body.public_scope,
            public_dept_ids=body.public_dept_ids,
            products=body.products,
            is_active=body.is_active,
            status=body.status,
            approval_status=body.approval_status,
            requested_by=body.requested_by,
            request_to=body.request_to,
            created_by_id=body.created_by_id,
        )
    except RegistrationError as exc:
        # 400, not 500: every one of these is something the caller can fix, and
        # a 500 tells them to raise a ticket instead.
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    return ContextProductRegistrationResponse(
        server=row,
        tools=[McpToolInfo(**t) for t in tools],
        message=(
            f"Registered '{row.server_name}' with {len(tools)} tool(s). "
            f"It is now selectable in the Agent Fabric MCP component."
        ),
    )


@router.get("/servers", response_model=list[McpRegistryRead])
async def list_servers(
    active_only: bool = True,
    #: Which product is asking -- `agentfabric` or `helix`. Omit for every server.
    products: str | None = None,
    session: AsyncSession = Depends(get_session),
    _api_key: str = Depends(verify_api_key),
):
    """List registered MCP servers, optionally scoped to one sub-product."""
    return await registry_service.get_servers(
        session, active_only=active_only, products=products)


@router.post("/servers", response_model=McpRegistryRead, status_code=201)
async def create_server(
    body: McpRegistryCreate,
    session: AsyncSession = Depends(get_session),
    _api_key: str = Depends(verify_api_key),
):
    """Register a new MCP server."""
    return await registry_service.create_server(session, body)


@router.get("/servers/{server_id}", response_model=McpRegistryRead)
async def get_server(
    server_id: UUID,
    session: AsyncSession = Depends(get_session),
    _api_key: str = Depends(verify_api_key),
):
    """Get a single MCP server by ID."""
    result = await registry_service.get_server(session, server_id)
    if result is None:
        raise HTTPException(status_code=404, detail="MCP server not found")
    return result


@router.put("/servers/{server_id}", response_model=McpRegistryRead)
async def update_server(
    server_id: UUID,
    body: McpRegistryUpdate,
    session: AsyncSession = Depends(get_session),
    _api_key: str = Depends(verify_api_key),
):
    """Update an existing MCP server."""
    result = await registry_service.update_server(session, server_id, body)
    if result is None:
        raise HTTPException(status_code=404, detail="MCP server not found")
    return result


@router.delete("/servers/{server_id}", status_code=204)
async def delete_server(
    server_id: UUID,
    session: AsyncSession = Depends(get_session),
    _api_key: str = Depends(verify_api_key),
):
    """Delete a registered MCP server."""
    deleted = await registry_service.delete_server(session, server_id)
    if not deleted:
        raise HTTPException(status_code=404, detail="MCP server not found")


# ---------------------------------------------------------------------------
# Test connection (ad-hoc)
# ---------------------------------------------------------------------------


@router.post("/test-connection", response_model=McpTestConnectionResponse)
async def test_mcp_connection(
    body: McpTestConnectionRequest,
    _api_key: str = Depends(verify_api_key),
):
    """Test connectivity to an MCP server (ad-hoc, not from registry)."""
    try:
        result = await test_connection(body.model_dump(), body.mode)
        return McpTestConnectionResponse(**result)
    except Exception as e:
        logger.warning("MCP test connection failed: %s", e)
        return McpTestConnectionResponse(success=False, message=str(e))


# ---------------------------------------------------------------------------
# Probe registered server
# ---------------------------------------------------------------------------


@router.post("/servers/{server_id}/probe", response_model=McpProbeResponse)
async def probe_server(
    server_id: UUID,
    session: AsyncSession = Depends(get_session),
    _api_key: str = Depends(verify_api_key),
):
    """Probe a registered MCP server: test connectivity and discover tools."""
    try:
        tool_schemas = await list_tools(
            server_id=str(server_id),
            session=session,
        )

        tools_info = [
            McpToolInfo(name=t.name, description=t.description)
            for t in tool_schemas
        ]

        return McpProbeResponse(
            success=True,
            message=f"Connected successfully. Found {len(tool_schemas)} tool(s).",
            tools_count=len(tool_schemas),
            tools=tools_info,
        )
    except HTTPException:
        raise
    except Exception as e:
        logger.warning("MCP probe failed for server %s: %s", server_id, e)
        return McpProbeResponse(success=False, message=str(e))
