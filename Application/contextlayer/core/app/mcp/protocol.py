"""The MCP wire: version negotiation, envelopes, sessions, and what we claim.

**The drift this closes.** `api/mcp_routes.py` declared `protocolVersion
"2024-11-05"` and answered exactly three methods — `initialize`, `tools/list`,
`tools/call`. Meanwhile its own `client-config` endpoint handed developers a
LangGraph snippet saying `"transport": "streamable_http"` and an Agent Fabric
registration blob saying the same. Neither was true. A client that believed the
config and opened a Streamable HTTP session got a 404 on the `GET`, no
`Mcp-Session-Id` back from the `POST`, and no way to tell whether the fault was
its own. Documentation that describes a transport the server does not speak is
worse than no documentation: it moves the failure from "unsupported" to
"mysterious".

**What the protocol actually is now.** `2025-11-25`, negotiated rather than
asserted — a client that asks for an older revision gets that older revision
back and keeps working, because the whole point of negotiation is that an
upgrade here does not break the agent somebody shipped last quarter.

**Streamable HTTP, and why it is one endpoint.** The 2024 transport was two: a
`GET` that held an SSE stream open and a separate `POST` for messages, which
meant every deployment needed sticky sessions and every proxy in the path had to
be told not to buffer. Streamable HTTP is one URL that answers `POST` (a request,
returning either JSON or an SSE stream), `GET` (the server's own channel, for
notifications), and `DELETE` (end the session). Helix already answered `POST`
with JSON — most of the work here is saying so correctly in the headers and
holding a session id that survives between calls.

**Sessions are identity-bound and in-process.** A session id is a convenience
for correlating a client's calls, never a credential: every request still
carries its bearer token and still passes the PEP. Binding the session to the
issuing service account means a leaked session id buys nothing — the token is
still required, and a token from a different consumer presenting a borrowed
session id is refused rather than silently adopted. They live in memory and
expire, because a session that outlives the process it belongs to is a
distributed-state problem this does not need: a client whose session is unknown
simply initialises again.
"""

from __future__ import annotations

import threading
import time
import uuid
from dataclasses import dataclass, field
from typing import Any

#: Newest revision this server implements.
LATEST_PROTOCOL_VERSION = "2025-11-25"

#: Every revision we will negotiate DOWN to, newest first. A client asking for
#: something not on this list is answered with our latest and decides for
#: itself — which is what the specification says to do, and is friendlier than
#: refusing a client that is merely newer than us.
SUPPORTED_PROTOCOL_VERSIONS = (
    "2025-11-25",
    "2025-06-18",
    "2025-03-26",
    "2024-11-05",
)

#: The header a Streamable HTTP client sends on every request after `initialize`.
PROTOCOL_VERSION_HEADER = "MCP-Protocol-Version"
SESSION_HEADER = "Mcp-Session-Id"

#: Sessions idle longer than this are collected. Generous: an agent that thinks
#: for ten minutes between tool calls is doing its job, not leaking.
SESSION_TTL_SECONDS = 30 * 60

# ---- JSON-RPC 2.0 error codes --------------------------------------------- #
PARSE_ERROR = -32700
INVALID_REQUEST = -32600
METHOD_NOT_FOUND = -32601
INVALID_PARAMS = -32602
INTERNAL_ERROR = -32603

#: MCP's own reserved range. `RESOURCE_NOT_FOUND` is the one clients branch on.
RESOURCE_NOT_FOUND = -32002


def negotiate(requested: str | None) -> str:
    """The version both sides will speak.

    Honour what the client asked for when we implement it; otherwise answer with
    our latest and let the client decide whether to continue. Never echo an
    unknown version back — that is a promise to speak something we cannot.
    """
    if requested in SUPPORTED_PROTOCOL_VERSIONS:
        return requested
    return LATEST_PROTOCOL_VERSION


def ok(request_id: Any, payload: Any) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": request_id, "result": payload}


def err(request_id: Any, code: int, message: str, data: Any = None) -> dict[str, Any]:
    body: dict[str, Any] = {"code": code, "message": message}
    if data is not None:
        body["data"] = data
    return {"jsonrpc": "2.0", "id": request_id, "error": body}


def is_notification(body: dict[str, Any]) -> bool:
    """A JSON-RPC message with no `id` expects no reply — and must not get one.

    `notifications/initialized` is the common case, and a server that answers it
    with a result puts an unmatched response on a client's wire. Several
    frameworks treat that as a protocol violation and close the connection,
    which presents as "the MCP server disconnects after handshake".
    """
    return "id" not in body or body.get("id") is None


# --------------------------------------------------------------------------- #
#  Sessions
# --------------------------------------------------------------------------- #
@dataclass
class Session:
    """One client's conversation with this server."""

    id: str
    service_account_id: str
    protocol_version: str
    created_at: float
    last_seen: float
    #: What the CLIENT told us it can do at `initialize`. Consulted before we
    #: ask anything of it — offering elicitation to a client that never
    #: declared it produces a request that hangs until it times out.
    client_capabilities: dict[str, Any] = field(default_factory=dict)
    client_info: dict[str, Any] = field(default_factory=dict)
    log_level: str = "info"

    @property
    def expired(self) -> bool:
        return (time.time() - self.last_seen) > SESSION_TTL_SECONDS


class SessionStore:
    """In-memory, lock-guarded, self-collecting.

    Deliberately not in the database. A session carries no authority — the
    bearer token does — so persisting it would add a write per tool call to
    protect nothing. A client whose session has gone simply initialises again,
    which every MCP client already handles because servers restart.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._sessions: dict[str, Session] = {}

    def create(
        self, *, service_account_id: str, protocol_version: str,
        client_capabilities: dict[str, Any] | None = None,
        client_info: dict[str, Any] | None = None,
    ) -> Session:
        now = time.time()
        session = Session(
            id=uuid.uuid4().hex,
            service_account_id=service_account_id,
            protocol_version=protocol_version,
            created_at=now, last_seen=now,
            client_capabilities=dict(client_capabilities or {}),
            client_info=dict(client_info or {}),
        )
        with self._lock:
            self._collect()
            self._sessions[session.id] = session
        return session

    def get(self, session_id: str | None, *, service_account_id: str) -> Session | None:
        """The session, IF it belongs to this caller.

        The ownership check is the whole security property. A session id travels
        in a header and is not secret; without this, presenting somebody else's
        id would attach this request to their conversation. It buys no data
        either way — the token still decides that — but a server that lets one
        consumer's calls land in another's session has lost the thread of who
        did what, and the ledger is the product.
        """
        if not session_id:
            return None
        with self._lock:
            session = self._sessions.get(session_id)
            if session is None or session.expired:
                self._sessions.pop(session_id, None)
                return None
            if session.service_account_id != service_account_id:
                return None
            session.last_seen = time.time()
            return session

    def end(self, session_id: str | None, *, service_account_id: str) -> bool:
        session = self.get(session_id, service_account_id=service_account_id)
        if session is None:
            return False
        with self._lock:
            self._sessions.pop(session.id, None)
        return True

    def _collect(self) -> None:
        """Called under the lock, on create. Cheap, and bounded by traffic."""
        dead = [sid for sid, s in self._sessions.items() if s.expired]
        for sid in dead:
            self._sessions.pop(sid, None)


#: One store per process. Sessions are per-connection state, not shared state.
SESSIONS = SessionStore()


# --------------------------------------------------------------------------- #
#  What this server advertises
# --------------------------------------------------------------------------- #
def capabilities(*, has_resources: bool = True, has_prompts: bool = True) -> dict[str, Any]:
    """Declared capabilities — and NOTHING we do not implement.

    A client reads this to decide which methods it may call. Declaring
    `subscribe` without honouring `resources/subscribe` produces a client that
    waits for updates that never arrive and reports the server as broken; the
    dishonesty costs more than the missing feature.

    `listChanged` is false for tools because a consumer's tool set changes only
    when their GRANT changes, and a grant change invalidates the token — so the
    client re-authenticates and re-initialises anyway. Announcing a change we
    would never send is the same lie one level down.
    """
    out: dict[str, Any] = {
        "tools": {"listChanged": False},
        "logging": {},
        "completions": {},
    }
    if has_resources:
        out["resources"] = {"subscribe": False, "listChanged": False}
    if has_prompts:
        out["prompts"] = {"listChanged": False}
    return out
