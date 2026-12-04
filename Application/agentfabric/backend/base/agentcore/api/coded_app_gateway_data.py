"""The Capability Gateway's data routes (SDK plan, Phase 3): connectors, knowledge bases, graphs and OCR.

Same router, key, limits and usage log as the model routes in coded_app_llm. Every call re-checks what the app may
do:
- the binding for its stage;
- that the resource is still shared with the app and available;
- for writes, the binding's mode.

Apps name a connector, a knowledge base or a graph; they never see a credential, an index, a namespace or a graph
id. The gateway resolves those from the catalogue row its binding points at (decided 2026-10-31).
"""
from __future__ import annotations

import json
import asyncio
import base64
import binascii
import time
from types import SimpleNamespace
from uuid import UUID

import httpx
from fastapi import Request
from fastapi.responses import JSONResponse
from loguru import logger

from agentcore.api.coded_app_llm import (PROVIDERS, _body, _caller, _error, _gate, _model, _record, _service,
                                         obo_refusal, router)
from agentcore.api.utils import DbSession
from agentcore.services.coded_apps import bindings

MAX_OCR_BYTES = 20 * 1024 * 1024
HINT = {"connector": "connector", "vector_db": "knowledge-base", "graph": "graph", "agent": "agent"}


async def _bound(request: Request, session, kind: str, name: str):
    """(app, env, binding) or the refusal."""
    found = await _caller(request, session)
    if isinstance(found, JSONResponse):
        return found
    app, env = found
    binding = await bindings.find(session, app, env, kind, name)
    if binding is None:
        stage = bindings.stage_of(env)
        return _error(403, f"This app has no {stage.upper()} binding to the {bindings.KINDS[kind]} '{name}' "
                           f"(`helix bind {HINT[kind]} {name}`).", "not_bound")
    if refused := await _gate(session, app, env, binding):
        return refused
    return app, env, binding


def _usage(name: str, action: str) -> SimpleNamespace:
    return SimpleNamespace(display_name=f"{name}/{action}"[:120], id=None, model_name=action)


# ----------------------------------------------------------------------------- connectors
async def _connector(request, session, name: str):
    from agentcore.services.database.models.connector_catalogue.model import ConnectorCatalogue

    found = await _bound(request, session, "connector", name)
    if isinstance(found, JSONResponse):
        return found
    app, env, binding = found
    row = await session.get(ConnectorCatalogue, UUID(binding.resource_id))
    if row is None:
        return _error(404, f"The connector '{name}' no longer exists.", "not_found")
    if reason := bindings.connector_refusal(row, app):
        return _error(403, f"The connector '{name}' is not available to this app ({reason}).", reason)
    if refused := await obo_refusal(request, session, app, "connector", row):
        return refused
    return app, env, binding, row


@router.get("/connectors/{name:path}/schema")
async def connector_schema(name: str, request: Request, session: DbSession):
    from agentcore.services.coded_apps import connector_actions

    found = await _connector(request, session, name)
    if isinstance(found, JSONResponse):
        return found
    _app, _env, _binding, row = found
    await session.commit()
    return connector_actions.schema(row)


@router.post("/connectors/{name:path}/{action}")
async def connector_action(name: str, action: str, request: Request, session: DbSession):
    """query (database), list and read (SharePoint), send (Outlook, write bindings only)."""
    from agentcore.services.coded_apps import connector_actions as actions

    found = await _connector(request, session, name)
    if isinstance(found, JSONResponse):
        return found
    app, env, binding, row = found
    body = await _body(request)
    if isinstance(body, JSONResponse):
        return body
    write = binding.config.get("mode") == "write"
    started, ok = time.monotonic(), False
    try:
        if action == "query":
            if not isinstance(body.get("sql"), str):
                return _error(400, "Send the `sql` to run.", "invalid_input")
            await session.commit()
            out = await asyncio.to_thread(actions.run_query, row, body["sql"], int(body.get("max_rows") or 100),
                                          write=write)
        elif action == "list":
            await session.commit()
            out = {"items": await actions.sharepoint_list(row, body.get("library") or "Shared Documents",
                                                          body.get("folder") or "", int(body.get("top") or 50))}
        elif action == "read":
            if not body.get("item_id"):
                return _error(400, "Send the file's `item_id` (from `list`).", "invalid_input")
            await session.commit()
            out = await actions.sharepoint_read(row, body["item_id"], body.get("library") or "Shared Documents")
        elif action == "send":
            if not write:
                return _error(403, f"Sending needs a write binding (`helix bind connector {name} --mode write`).",
                              "read_only_binding")
            to = body.get("to") if isinstance(body.get("to"), list) else [body.get("to")] if body.get("to") else []
            if not to or not body.get("subject"):
                return _error(400, "Send `to` and a `subject`.", "invalid_input")
            out, config = await actions.outlook_send(row, to, body["subject"], body.get("body") or "",
                                                     body.get("cc"), body.get("from"))
            await _save_outlook(session, row, config)
        else:
            return _error(404, f"Unknown action '{action}'. Actions: query, list, read, send.", "unknown_action")
        ok = True
        return out
    except actions.ActionRefused as exc:
        return _error(400, str(exc), "action_refused")
    except Exception as exc:  # noqa: BLE001 -- the source refused (bad SQL, no such file): the app reads why
        logger.info("connector action {} on {} for {} failed: {}", action, name, app.name, exc)
        return _error(400 if action == "query" else 502, f"The connector refused: {exc}", "connector_error")
    finally:
        await _record(app, env, "connector", _usage(name, action), {}, ok, started)


async def _save_outlook(session, row, config: dict) -> None:
    """Sending may have refreshed the mailbox's token: keep it, as the Outlook page does."""
    from sqlalchemy.orm.attributes import flag_modified

    from agentcore.api.connector_catalogue import _prepare_provider_config

    row.provider_config = _prepare_provider_config(row.provider, config, connector_id=row.id,
                                                   existing_config=row.provider_config or {},
                                                   allow_secret_update=False)
    flag_modified(row, "provider_config")
    session.add(row)
    await session.commit()


# ----------------------------------------------------------------------------- knowledge bases and graphs
async def _store(request, session, kind: str, name: str):
    from agentcore.services.database.models.vector_db_catalogue.model import VectorDBCatalogue

    found = await _bound(request, session, kind, name)
    if isinstance(found, JSONResponse):
        return found
    app, env, binding = found
    row = await session.get(VectorDBCatalogue, UUID(binding.resource_id))
    if row is None:
        return _error(404, f"'{name}' no longer exists.", "not_found")
    if reason := bindings.store_refusal(row, app, bindings.stage_of(env)):
        return _error(403, f"'{name}' is not available to this app here ({reason}).", reason)
    if refused := await obo_refusal(request, session, app, kind, row):
        return refused
    return app, env, binding, row


async def _embed(session, app, env: str, model: str, text: str) -> list[float] | JSONResponse:
    """The query's vector, from the model the index was built with (as the gateway's /embeddings does it)."""
    row = await _model(session, app, env, "embedding", model)
    if isinstance(row, JSONResponse):
        return row
    url, headers = _service()
    payload = {"provider": PROVIDERS.get(row.provider, "openai_compatible"), "model": row.model_name,
               "input": [text], "provider_config": {"registry_model_id": str(row.id)}}
    started = time.monotonic()
    async with httpx.AsyncClient(timeout=120) as client:
        r = await client.post(f"{url}/v1/embeddings", json=payload, headers=headers)
    ok = r.status_code < 400
    await _record(app, env, "embedding", row, (r.json().get("usage") or {}) if ok else {}, ok, started)
    if not ok:
        return _error(502, "The embedding model refused the query.", "upstream_error", "api_error")
    return r.json()["data"][0]["embedding"]


@router.post("/retrieval/{kb:path}/search")
async def retrieval_search(kb: str, request: Request, session: DbSession):
    """The bound knowledge base's passages closest to `query` (Pinecone, through pinecone-service)."""
    from agentcore.services.pinecone_service_client import async_search_via_service

    found = await _store(request, session, "vector_db", kb)
    if isinstance(found, JSONResponse):
        return found
    app, env, binding, row = found
    body = await _body(request)
    if isinstance(body, JSONResponse):
        return body
    if not isinstance(body.get("query"), str) or not body["query"].strip():
        return _error(400, "Send the `query`.", "invalid_input")
    vector = await _embed(session, app, env, binding.config.get("embedding"), body["query"])
    if isinstance(vector, JSONResponse):
        return vector
    await session.commit()
    started = time.monotonic()
    try:
        out = await async_search_via_service(index_name=row.index_name, namespace=row.namespace or "",
                                             text_key=body.get("text_key") or "text", query=body["query"],
                                             query_embedding=vector, number_of_results=min(int(body.get("k") or 4), 50),
                                             metadata_filter=body.get("filter"))
    except Exception as exc:  # noqa: BLE001
        await _record(app, env, "retrieval", _usage(kb, "search"), {}, False, started)
        return _error(502, f"The knowledge base could not be searched: {exc}", "retrieval_unavailable", "api_error")
    await _record(app, env, "retrieval", _usage(kb, "search"), {}, True, started)
    return {"knowledge_base": kb, "results": out.get("results") or []}


@router.post("/graph/{kb:path}/search")
async def graph_search(kb: str, request: Request, session: DbSession):
    """The bound knowledge graph's entities for `query`, with their neighbours (graph-rag-service)."""
    from agentcore.services.graph_rag_service_client import search_via_service

    found = await _store(request, session, "graph", kb)
    if isinstance(found, JSONResponse):
        return found
    app, env, binding, row = found
    body = await _body(request)
    if isinstance(body, JSONResponse):
        return body
    if not isinstance(body.get("query"), str) or not body["query"].strip():
        return _error(400, "Send the `query`.", "invalid_input")
    search_type = body.get("search_type") or ("vector_similarity" if binding.config.get("embedding") else "keyword")
    vector = None
    if search_type != "keyword":
        if not binding.config.get("embedding"):
            return _error(400, "This graph was bound without an embedding model: use search_type 'keyword', or "
                               "bind it again with --embedding.", "invalid_input")
        vector = await _embed(session, app, env, binding.config["embedding"], body["query"])
        if isinstance(vector, JSONResponse):
            return vector
    await session.commit()
    started = time.monotonic()
    try:
        out = await asyncio.to_thread(search_via_service, body["query"], vector, row.index_name, search_type,
                                      min(int(body.get("k") or 10), 50), min(int(body.get("hops") or 2), 3),
                                      bool(body.get("include_source_chunks", True)))
    except Exception as exc:  # noqa: BLE001
        await _record(app, env, "retrieval", _usage(kb, "graph"), {}, False, started)
        return _error(502, f"The knowledge graph could not be searched: {exc}", "retrieval_unavailable", "api_error")
    await _record(app, env, "retrieval", _usage(kb, "graph"), {}, True, started)
    return {"graph": kb, "results": out.get("results") or []}


# ----------------------------------------------------------------------------- canvas agents (Phase 4)
async def _agent_run(name: str, request: Request, session) -> tuple | JSONResponse:
    """What invoke and stream share: the binding, the live release, the checks, and the run's arguments."""
    import uuid as _uuid

    found = await _bound(request, session, "agent", name)
    if isinstance(found, JSONResponse):
        return found
    app, env, binding = found
    stage = bindings.stage_of(env)
    release = await bindings.live_release(session, UUID(binding.resource_id), stage)
    if reason := bindings.agent_refusal(release, app):
        return _error(403 if reason == "not_visible" else 409,
                      f"The agent '{name}' has no {stage.upper()} release this app may run ({reason}).", reason)
    if refused := await obo_refusal(request, session, app, "agent", release):
        return refused
    body = await _body(request)
    if isinstance(body, JSONResponse):
        return body
    if not isinstance(body.get("input"), str):
        return _error(400, "Send the `input`.", "invalid_input")
    await session.commit()
    session_id = body.get("session_id") or f"app-{app.id.hex[:12]}-{_uuid.uuid4().hex[:12]}"
    owner = str(app.created_by) if app.created_by else None
    run = dict(agent_id=release.agent_id, env="2" if stage == "prod" else "1", version=f"v{release.version_number}",
               input_value=body["input"], session_id=session_id, orch_deployment_id=str(release.id),
               orch_session_id=session_id, orch_org_id=str(app.org_id),
               orch_dept_id=str(app.dept_id) if app.dept_id else None, orch_user_id=owner, user_id=owner)
    return app, env, release, stage, session_id, run


@router.post("/agents/{name:path}/invoke")
async def agent_invoke(name: str, request: Request, session: DbSession):
    """Run a bound canvas agent's current UAT or PROD release (never its draft) and return its answer. The run is
    the app owner's, as orchestration chat's runs are the chatting person's."""
    from agentcore.api.orchestrator import _orch_call_run_api

    prepared = await _agent_run(name, request, session)
    if isinstance(prepared, JSONResponse):
        return prepared
    app, env, release, stage, session_id, run = prepared
    started = time.monotonic()
    try:
        text, interrupted, _blocks = await _orch_call_run_api(**run)
    except Exception as exc:  # noqa: BLE001
        await _record(app, env, "agent", _usage(name, "invoke"), {}, False, started)
        return _error(502, f"The agent could not run: {exc}", "agent_unavailable", "api_error")
    await _record(app, env, "agent", _usage(name, "invoke"), {}, True, started)
    return {"output": text, "session_id": session_id, "interrupted": interrupted,
            "version": release.version_number, "stage": stage}


class _Relay:
    """The orchestrator's event manager, as a queue the response reads: its tokens become server-sent events."""

    def __init__(self):
        self.queue: asyncio.Queue = asyncio.Queue()

    def on_token(self, data=None, **_):
        piece = (data or {}).get("chunk") or (data or {}).get("text") or ""
        if piece:
            self.queue.put_nowait(("token", piece))

    def on_message(self, *_a, **_k):
        pass

    def __getattr__(self, _name):   # any other event the run sends is not part of this stream
        return lambda *a, **k: None


@router.post("/agents/{name:path}/stream")
async def agent_stream(name: str, request: Request, session: DbSession):
    """The same run as /invoke, streamed as the agent contract streams: `{"type": "token", "text"}` events, then
    `{"type": "end", "output", "session_id"}`, or `{"type": "error", "message"}`. One reader serves coded and canvas
    agents alike."""
    from fastapi.responses import StreamingResponse

    from agentcore.api.orchestrator import _orch_call_run_api

    prepared = await _agent_run(name, request, session)
    if isinstance(prepared, JSONResponse):
        return prepared
    app, env, release, _stage, session_id, run = prepared
    relay = _Relay()

    async def work():
        try:
            text, _interrupted, _blocks = await _orch_call_run_api(**run, stream=True, event_manager=relay)
            await relay.queue.put(("end", text))
        except Exception as exc:  # noqa: BLE001
            await relay.queue.put(("error", str(exc)))

    async def events():
        started = time.monotonic()
        task = asyncio.create_task(work())
        try:
            while True:
                kind, value = await relay.queue.get()
                if kind == "token":
                    yield f"data: {json.dumps({'type': 'token', 'text': value})}\n\n"
                    continue
                await _record(app, env, "agent", _usage(name, "stream"), {}, kind == "end", started)
                event = ({"type": "end", "output": value, "session_id": session_id} if kind == "end"
                         else {"type": "error", "message": f"The agent could not run: {value}"})
                yield f"data: {json.dumps(event)}\n\n"
                return
        finally:
            task.cancel()

    return StreamingResponse(events(), media_type="text/event-stream")


# ----------------------------------------------------------------------------- OCR
@router.post("/ocr/read")
async def ocr_read(request: Request, session: DbSession):
    """The text of a document (PDF, image or Office file), read by the platform's Document Intelligence resource
    (decision 7: one resource, no per-app limit beyond the request rate). The document is not kept."""
    from agentcore.services.documents import ocr

    found = await _caller(request, session)
    if isinstance(found, JSONResponse):
        return found
    app, env = found
    body = await _body(request)
    if isinstance(body, JSONResponse):
        return body
    await session.commit()
    try:
        data = base64.b64decode(body.get("content_base64") or "", validate=True)
    except (binascii.Error, ValueError):
        return _error(400, "Send the document as `content_base64`.", "invalid_input")
    if not data or len(data) > MAX_OCR_BYTES:
        return _error(400, f"Send a document of 1 byte to {MAX_OCR_BYTES // 1024 // 1024} MB.", "invalid_input")
    if not ocr.is_ocr_configured():
        return _error(503, "OCR is not configured on this platform yet.", "ocr_unavailable", "api_error")
    if refused := await _gate(session, app, env):
        return refused
    started = time.monotonic()
    text = await ocr.ocr_office_bytes(data)
    await _record(app, env, "ocr", _usage(body.get("filename") or "document", "read"), {}, bool(text), started)
    if not text:
        return _error(502, "The document could not be read.", "ocr_failed", "api_error")
    return {"text": text, "characters": len(text)}
