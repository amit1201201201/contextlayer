"""Coded agents over A2A and MCP (SDK plan, Phase 4).

A coded app with an `agent: true` service is already in orchestration chat. These routes let other agents reach it
the standard ways:
- **A2A:** `GET /api/a2a/coded/{app_id}/.well-known/agent.json` and `POST /api/a2a/coded/{app_id}/rpc` (`message/send`).
  A canvas A2A client node can call it like any agent.
- **MCP:** `POST /api/mcp/coded/{app_id}`, a streamable-HTTP MCP server with one tool, `ask`.

`?env=uat|prod` picks the live deployment (default prod). Who may call is who may chat with the app in that
environment (its access list, or the org's admins), or Agent Fabric itself with its internal secret. The app
receives the call through its agent contract (`/invoke`), with the caller named.
"""
from __future__ import annotations

from datetime import datetime, timezone
from uuid import UUID, uuid4

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import Response

from agentcore.api import coded_agents
from agentcore.api.utils import DbSession
from agentcore.schema.a2a_jsonrpc import A2AAgentCardResponse

router = APIRouter(tags=["Coded agents: A2A and MCP"])


async def _caller(request: Request, session):
    """(person or None, internal): Agent Fabric itself (internal secret; X-User-Id names the person) or a signed-in
    person (Bearer token or the session cookie)."""
    from agentcore.services.auth.utils import get_current_user_by_jwt, is_internal_call
    from agentcore.services.database.models.user.model import User

    if is_internal_call(request):
        uid = request.headers.get("X-User-Id")
        return (await session.get(User, UUID(uid)) if uid else None), True
    token = request.headers.get("authorization", "").removeprefix("Bearer ").strip() or request.cookies.get(
        "access_token_ag", "")
    if not token:
        raise HTTPException(status_code=401, detail="Sign in, or call from Agent Fabric with its internal secret.")
    try:
        return await get_current_user_by_jwt(token, session), False
    except Exception:  # noqa: BLE001
        raise HTTPException(status_code=401, detail="Your sign-in is not valid.") from None


async def _target(request: Request, session, app_id: UUID, env: str):
    if env not in ("uat", "prod"):
        raise HTTPException(status_code=400, detail="env must be uat or prod")
    user, internal = await _caller(request, session)
    found = await coded_agents._targets(session, None if internal and user is None else user, app_id=app_id,
                                        environment=env)
    if not found:
        raise HTTPException(status_code=404, detail=f"No live {env.upper()} coded agent here that you may use.")
    return found[0], user


async def _ask(target, user, text: str, session_id: str | None) -> str:
    output, _interrupted, _blocks = await coded_agents.call(
        target, input_value=text, session_id=session_id or f"a2a-{uuid4().hex[:16]}",
        user_id=str(user.id) if user else None, user_email=getattr(user, "email", None))
    return output


@router.get("/a2a/coded/{app_id}/.well-known/agent.json", response_model=A2AAgentCardResponse)
async def coded_agent_card(app_id: UUID, request: Request, session: DbSession, env: str = "prod"):
    target, _user = await _target(request, session, app_id, env)
    return A2AAgentCardResponse(
        name=target.agent_name, description=target.agent_description or f"Coded agent {target.agent_name}",
        url=f"/api/a2a/coded/{app_id}/rpc?env={env}", version=f"{target.version_number}",
        capabilities=["text-processing"], supported_methods=["message/send"],
        input_schema={"type": "object", "properties": {"input": {"type": "string"}}, "required": ["input"]},
        authentication={"type": "bearer", "header": "Authorization"},
        metadata={"app_id": str(app_id), "environment": env, "kind": "coded"})


@router.post("/a2a/coded/{app_id}/rpc")
async def coded_agent_rpc(app_id: UUID, request: Request, session: DbSession, env: str = "prod"):
    target, user = await _target(request, session, app_id, env)
    body = await request.json()
    rid, params = body.get("id"), body.get("params") or {}
    if body.get("method") != "message/send":
        return {"jsonrpc": "2.0", "id": rid, "error": {"code": -32601, "message": "Only message/send is supported."}}
    message = params.get("message") or {}
    text = message.get("text") if message.get("type", "text") == "text" else str(message.get("data") or "")
    started = datetime.now(timezone.utc)
    try:
        output = await _ask(target, user, text or "", params.get("session_id"))
    except Exception as exc:  # noqa: BLE001 -- the app refused or is down: a JSON-RPC error, not a 500
        return {"jsonrpc": "2.0", "id": rid, "error": {"code": -32603, "message": f"The coded agent failed: {exc}"}}
    task = {"id": uuid4().hex, "status": "completed", "created_at": started.isoformat(),
            "completed_at": datetime.now(timezone.utc).isoformat()}
    return {"jsonrpc": "2.0", "id": rid, "result": {"task": task, "content": {"type": "text", "text": output},
                                                    "artifacts": []}}


@router.post("/mcp/coded/{app_id}")
async def coded_agent_mcp(app_id: UUID, request: Request, session: DbSession, env: str = "prod"):
    target, user = await _target(request, session, app_id, env)
    body = await request.json()
    rid, method, params = body.get("id"), body.get("method") or "", body.get("params") or {}
    if method.startswith("notifications/"):
        return Response(status_code=202)
    if method == "initialize":
        return {"jsonrpc": "2.0", "id": rid, "result": {
            "protocolVersion": params.get("protocolVersion") or "2025-03-26", "capabilities": {"tools": {}},
            "serverInfo": {"name": target.agent_name, "version": f"{target.version_number}"}}}
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": rid, "result": {"tools": [{
            "name": "ask", "description": target.agent_description or f"Ask {target.agent_name}.",
            "inputSchema": {"type": "object", "properties": {"input": {"type": "string"},
                                                             "session_id": {"type": "string"}},
                            "required": ["input"]}}]}}
    if method == "tools/call":
        if params.get("name") != "ask":
            return {"jsonrpc": "2.0", "id": rid, "error": {"code": -32602, "message": "The only tool is 'ask'."}}
        args = params.get("arguments") or {}
        try:
            output = await _ask(target, user, str(args.get("input") or ""), args.get("session_id"))
        except Exception as exc:  # noqa: BLE001
            return {"jsonrpc": "2.0", "id": rid, "result": {"content": [{"type": "text", "text": str(exc)}],
                                                            "isError": True}}
        return {"jsonrpc": "2.0", "id": rid, "result": {"content": [{"type": "text", "text": output}],
                                                        "isError": False}}
    if method == "ping":
        return {"jsonrpc": "2.0", "id": rid, "result": {}}
    return {"jsonrpc": "2.0", "id": rid, "error": {"code": -32601, "message": f"'{method}' is not supported."}}
