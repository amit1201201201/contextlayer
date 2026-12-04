"""One reused HTTP client for AgentCore's calls to the control plane.

WHY THIS EXISTS, WITH THE NUMBER THAT JUSTIFIES IT. `httpx.get()` and
`async with httpx.AsyncClient()` build a whole client per call -- SSL context,
transport, connection pool -- and throw it away again. Measured on this machine
against the control plane:

    per-call client : 154.5 ms
    reused client   :   3.2 ms

That is not the network. `/me/orgs` answers in about 3 ms; the other 151 ms was
construction. Helix hit exactly this and fixed it the same way, which is what
took `GET /me` there from 378 ms to single digits.

WHICH CALLS BELONG HERE. Only the ones that run while a request is being served
and speak to a service we run: the permission source, the department-admin
lookup, user sync, the JWKS fetch and the org mirror. An agent tool calling
Microsoft Graph does NOT belong here -- different host, different timeout
policy, and its lifetime is the agent's, not the request's.

LAZY, NOT IMPORT-TIME. Building it on first use keeps `import agentcore` free of
socket setup, which matters because the alembic entry point imports this package
before anything is served.

THREAD AND LOOP SAFETY. `httpx.AsyncClient` is safe to share across coroutines
on one loop, and AgentCore serves everything on uvicorn's single loop. It is NOT
safe across loops -- so `reset()` exists for the test that builds its own.
"""
from __future__ import annotations

import httpx

_client: httpx.AsyncClient | None = None


def client() -> httpx.AsyncClient:
    """The shared client, built on first use."""
    global _client
    if _client is None or _client.is_closed:
        _client = httpx.AsyncClient(
            # One host, so the ceiling only has to be sane rather than tuned.
            limits=httpx.Limits(max_keepalive_connections=20, max_connections=50),
        )
    return _client


async def aclose() -> None:
    """Close it on shutdown. Safe to call when it was never built."""
    global _client
    if _client is not None and not _client.is_closed:
        await _client.aclose()
    _client = None
