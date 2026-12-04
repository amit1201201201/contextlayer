"""Streamable HTTP — the transport every 2026 MCP client actually opens.

**The claim that was not true.** `mcp_routes.client_config` handed developers a
LangGraph snippet reading `"transport": "streamable_http"` and an Agent Fabric
registration blob saying the same. The server spoke neither: it answered `POST`
with JSON, returned no `Mcp-Session-Id`, and 404'd the `GET`. A client that
believed the config got a handshake that half-worked and no way to tell whose
fault it was. Documentation describing a transport the server does not speak
moves a failure from "unsupported" to "mysterious", which costs more.

**What Streamable HTTP is.** One URL, three verbs:

* `POST` — a JSON-RPC message. Answered as `application/json`, or as an SSE
  stream when the client said it can take one. A *notification* gets
  `202 Accepted` and no body, because there is nothing to answer.
* `GET` — the server's own channel, for notifications it originates. Helix
  originates none today, so this holds the stream open with heartbeats rather
  than refusing it: a client that opens the channel and gets a 405 logs an error
  on every reconnect for a capability it did not need, and the noise reads as a
  broken server.
* `DELETE` — end the session.

**A session is not a credential.** Every request still carries its bearer token
and still passes the PEP. The session id correlates a client's calls and binds
to the issuing service account, so a borrowed id attaches to nothing. That is
why `GET` and `DELETE` are as authenticated as `POST`.

**The legacy route stays.** `POST /v2/mcp/{product_id}` in `mcp_routes` keeps
answering exactly as it did — the Context Product canvas node calls it today,
and changing its response shape to add session headers would have been a silent
contract change to a client already in the field.
"""

from __future__ import annotations

import json
import time
import uuid
from typing import Any, Iterator

from fastapi import APIRouter, Depends, Request, Response
from fastapi.responses import JSONResponse, StreamingResponse

from ..db.session import TenantSession
from ..mcp import protocol, server
from .deps import get_consumer_scoped
from .gateway_routes import _consumer

router = APIRouter(prefix="/v2/mcp", tags=["mcp"])

#: Seconds between heartbeats on an idle server-notification stream. Under any
#: proxy's idle timeout, and a comment line rather than an event so a client
#: parser never mistakes it for a message.
HEARTBEAT_SECONDS = 15.0

#: How long a `GET` stream is held before the client is asked to reconnect.
STREAM_MAX_SECONDS = 300.0


def _prefers_sse(request: Request) -> bool:
    """Answer with SSE only when the client cannot take JSON.

    The specification lets the server choose either, and almost every client
    sends `Accept: application/json, text/event-stream` — it is saying "I can
    handle a stream if you need one", not "please frame everything as one".

    Streaming by default because SSE appeared in the header cost every call the
    framing, and made the response un-parseable to the several clients that read
    `Accept` as a capability list and then call `.json()` on the body. Helix
    emits nothing incrementally today: there is no partial result to deliver
    early, so a stream buys latency and spends compatibility.

    A client that accepts ONLY `text/event-stream` genuinely cannot read a JSON
    body, and that one gets a stream.
    """
    accept = (request.headers.get("accept") or "").lower()
    if "text/event-stream" not in accept:
        return False
    return "application/json" not in accept and "*/*" not in accept


def _session_headers(session_id: str | None, version: str) -> dict[str, str]:
    headers = {protocol.PROTOCOL_VERSION_HEADER: version}
    if session_id:
        headers[protocol.SESSION_HEADER] = session_id
    return headers


def _sse(payload: dict[str, Any]) -> str:
    return f"event: message\ndata: {json.dumps(payload, default=str)}\n\n"


async def _handle(
    request: Request, scoped: TenantSession, product_id: uuid.UUID | None,
) -> Response:
    """One POST: parse, dispatch, answer as JSON or as a one-shot SSE stream."""
    consumer = _consumer(request, scoped)

    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        return JSONResponse(
            protocol.err(None, protocol.PARSE_ERROR, "Request body is not JSON."),
            status_code=400,
        )

    # A batch is a list. Answered element by element, and notifications inside
    # it contribute nothing — a batch of three where one is a notification is a
    # response array of two.
    messages = body if isinstance(body, list) else [body]
    if not messages or not all(isinstance(m, dict) for m in messages):
        return JSONResponse(
            protocol.err(None, protocol.INVALID_REQUEST,
                         "Expected a JSON-RPC object or an array of them."),
            status_code=400,
        )

    account = str(consumer.service_account_id)
    session = protocol.SESSIONS.get(
        request.headers.get(protocol.SESSION_HEADER), service_account_id=account)

    # `initialize` MINTS the session, here rather than inside the dispatcher.
    # stdio has no session header to return, and a dispatcher that minted one
    # would be inventing state its transport could not deliver.
    init = next((m for m in messages if m.get("method") == "initialize"), None)
    if init is not None:
        params = init.get("params") or {}
        session = protocol.SESSIONS.create(
            service_account_id=account,
            protocol_version=protocol.negotiate(
                str(params.get("protocolVersion") or "")),
            client_capabilities=params.get("capabilities") or {},
            client_info=params.get("clientInfo") or {},
        )

    responses: list[dict[str, Any]] = []
    for message in messages:
        answer = server.handle(
            scoped, consumer, message, product_id=product_id, session=session)
        if answer is not None:
            responses.append(answer)

    version = session.protocol_version if session else protocol.LATEST_PROTOCOL_VERSION
    headers = _session_headers(session.id if session else None, version)

    # Every message was a notification. `202 Accepted`, no body.
    if not responses:
        return Response(status_code=202, headers=headers)

    payload = responses if isinstance(body, list) else responses[0]

    if _prefers_sse(request):
        def stream() -> Iterator[str]:
            for item in responses:
                yield _sse(item)

        return StreamingResponse(
            stream(), media_type="text/event-stream",
            headers={**headers, "Cache-Control": "no-cache",
                     # Nginx buffers SSE by default, which turns a stream into
                     # one delivery at the end — indistinguishable from a hang.
                     "X-Accel-Buffering": "no"},
        )

    return JSONResponse(payload, headers=headers)


# --------------------------------------------------------------------------- #
#  The org-level mount — discovery before you know a product
# --------------------------------------------------------------------------- #
@router.post("")
async def rpc_org(
    request: Request, scoped: TenantSession = Depends(get_consumer_scoped),
) -> Response:
    """`POST /v2/mcp` — the organisation's context, before a product is chosen.

    The per-product endpoint needs a product id, which the developer typing
    *"build me an agent using the context in Helix"* does not have. Without this
    mount, discovery happened outside the protocol: a person read an id off a web
    page and pasted it into a config, and the coding agent's first autonomous act
    was to be told the answer.
    """
    return await _handle(request, scoped, None)


@router.get("")
async def stream_org(
    request: Request, scoped: TenantSession = Depends(get_consumer_scoped),
) -> Response:
    return _server_stream(request, scoped)


@router.delete("")
async def end_org(
    request: Request, scoped: TenantSession = Depends(get_consumer_scoped),
) -> Response:
    return _end(request, scoped)


# --------------------------------------------------------------------------- #
#  The per-product mount
# --------------------------------------------------------------------------- #
@router.post("/{product_id}/rpc")
async def rpc_product(
    product_id: uuid.UUID, request: Request,
    scoped: TenantSession = Depends(get_consumer_scoped),
) -> Response:
    """Streamable HTTP for one product, beside the legacy bare-JSON route."""
    return await _handle(request, scoped, product_id)


@router.get("/{product_id}/rpc")
async def stream_product(
    product_id: uuid.UUID, request: Request,
    scoped: TenantSession = Depends(get_consumer_scoped),
) -> Response:
    return _server_stream(request, scoped)


@router.delete("/{product_id}/rpc")
async def end_product(
    product_id: uuid.UUID, request: Request,
    scoped: TenantSession = Depends(get_consumer_scoped),
) -> Response:
    return _end(request, scoped)


def _server_stream(request: Request, scoped: TenantSession) -> Response:
    consumer = _consumer(request, scoped)

    # THE DATABASE IS DONE WITH BEFORE THE STREAM STARTS.
    #
    # What follows runs for up to five minutes. A FastAPI dependency that
    # yields is not torn down until the response COMPLETES, so without this the
    # request's transaction -- and the pooled connection under it -- stayed
    # open for the whole stream. That held a row lock on the token every other
    # call with the same credential then waited on, and it pinned one
    # connection per open stream, which a handful of agents would exhaust.
    #
    # Nothing below touches the database: the session id comes from a header
    # and the heartbeat is a timer. Committing here ends the transaction and
    # returns the connection, and the dependency's own cleanup is unaffected.
    scoped.session.commit()

    session = protocol.SESSIONS.get(
        request.headers.get(protocol.SESSION_HEADER),
        service_account_id=str(consumer.service_account_id))
    if session is None:
        return JSONResponse(
            protocol.err(None, protocol.INVALID_REQUEST,
                         "No initialised session. Send `initialize` first."),
            status_code=400,
        )

    def heartbeat() -> Iterator[str]:
        started = time.monotonic()
        yield ": connected\n\n"
        while (time.monotonic() - started) < STREAM_MAX_SECONDS:
            time.sleep(HEARTBEAT_SECONDS)
            yield ": heartbeat\n\n"

    return StreamingResponse(
        heartbeat(), media_type="text/event-stream",
        headers={**_session_headers(session.id, session.protocol_version),
                 "Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


def _end(request: Request, scoped: TenantSession) -> Response:
    consumer = _consumer(request, scoped)
    ended = protocol.SESSIONS.end(
        request.headers.get(protocol.SESSION_HEADER),
        service_account_id=str(consumer.service_account_id))
    return Response(status_code=204 if ended else 404)


# --------------------------------------------------------------------------- #
#  Discovery — how a client finds the token endpoint without being told
def _scopes_supported() -> list[str]:
    """The scope vocabulary, read from the one place that defines it.

    Both discovery documents used to carry a hand-copied list, and it had
    already drifted: `traverse:read` is a real scope a grant can hold and
    neither document mentioned it. A client that reads its scopes from
    discovery -- which is the entire point of publishing discovery -- would
    conclude the graph could not be walked over MCP, when it can.

    Derived rather than duplicated, so the next scope added to `identity.SCOPES`
    appears here without anybody remembering to come and add it.
    """
    from ..gateway.identity import SCOPES  # noqa: PLC0415

    return sorted(SCOPES)

# --------------------------------------------------------------------------- #
well_known = APIRouter(tags=["mcp"])


@well_known.get("/.well-known/oauth-protected-resource")
@well_known.get("/.well-known/oauth-protected-resource/v2/mcp")
def protected_resource_metadata(request: Request) -> dict[str, Any]:
    """RFC 9728 — what this resource server is and who issues tokens for it.

    **What this removes.** Without it, mounting Helix means a human finding the
    token endpoint in a document, minting a token by hand, and pasting it into a
    config file — where it expires within the hour and, more often, gets
    committed. Claude Code, Cursor and VS Code all probe this path on a `401`
    and run the OAuth flow themselves when it answers; the credential then lives
    in the client's own keychain and refreshes without anybody's help.

    Served unauthenticated, deliberately and per the specification: a client that
    has not authenticated yet is exactly the client that needs to know where to
    go. It discloses no more than the OpenAPI document already does — an issuer
    URL and a list of scope names.
    """
    base = str(request.base_url).rstrip("/")
    return {
        "resource": f"{base}/v2/mcp",
        "authorization_servers": [base],
        "bearer_methods_supported": ["header"],
        "scopes_supported": _scopes_supported(),
        "resource_name": "Context Helix",
        "resource_documentation": f"{base}/docs",
    }


@well_known.get("/.well-known/oauth-authorization-server")
def authorization_server_metadata(request: Request) -> dict[str, Any]:
    """RFC 8414 — the token endpoint and the one grant Helix issues.

    `client_credentials` only. Advertising `authorization_code` would invite a
    client to start a browser flow against endpoints that do not exist, and a
    redirect to a 404 is a worse failure than an honest "this is the only grant
    I have": the second is actionable, the first looks like an outage.
    """
    base = str(request.base_url).rstrip("/")
    return {
        "issuer": base,
        "token_endpoint": f"{base}/v2/oauth/token",
        "grant_types_supported": ["client_credentials"],
        "token_endpoint_auth_methods_supported": [
            "client_secret_post", "client_secret_basic",
        ],
        "scopes_supported": _scopes_supported(),
        "service_documentation": f"{base}/docs",
    }
