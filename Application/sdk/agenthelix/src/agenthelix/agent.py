"""The agent contract (plan 5.3), for a service with `agent: true` in helix.yaml, so orchestration chat can talk to it.

    POST /invoke  {"input": str, "session_id": str, "user": {"id", "email", "name", "person_id"}}  ->  {"output": str}
    POST /stream  same body  ->  text/event-stream of {"type": "token", "text"} ... {"type": "end", "output"}

The platform calls with `Authorization: Bearer <this app's key>`; refuse anything else (these paths skip sign-in).
With FastAPI:

    from agenthelix import agent

    @app.post("/invoke")
    def invoke(body: dict, authorization: str = Header(None)):
        if not agent.authorized(authorization):
            raise HTTPException(401)
        return {"output": answer(body["input"], agent.caller(body))}

    @app.post("/stream")
    def stream(body: dict, authorization: str = Header(None)):
        if not agent.authorized(authorization):
            raise HTTPException(401)
        return StreamingResponse(agent.events(answer_pieces(body["input"])), media_type="text/event-stream")
"""
from __future__ import annotations

import hmac
import json
import os
from collections.abc import Iterable, Iterator

__all__ = ["authorized", "caller", "events"]


def authorized(authorization: str | None) -> bool:
    """True only for `Bearer <HELIX_API_KEY>`; always False when the app has no key."""
    key = os.environ.get("HELIX_API_KEY", "")
    return bool(key) and hmac.compare_digest((authorization or "").encode(), f"Bearer {key}".encode())


def caller(body: dict | None) -> dict | None:
    """Who is asking: {"id", "email", "name", "person_id"} as the platform sent it, or None when nobody is (a trigger,
    a scheduled run). Trust it only after `authorized(...)`: only the platform holds this app's key."""
    user = (body or {}).get("user") or {}
    return user if any(user.values()) else None


def events(pieces: Iterable[str]) -> Iterator[str]:
    """The /stream body: one token event per piece, then the end event with the whole answer."""
    parts = []
    try:
        for piece in pieces:
            parts.append(piece)
            yield f"data: {json.dumps({'type': 'token', 'text': piece})}\n\n"
        yield f"data: {json.dumps({'type': 'end', 'output': ''.join(parts)})}\n\n"
    except Exception as exc:  # noqa: BLE001 -- tell the caller instead of cutting the stream
        yield f"data: {json.dumps({'type': 'error', 'message': str(exc)})}\n\n"
