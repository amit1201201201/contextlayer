"""The LLM gateway for coded apps (plan 5.1): OpenAI-compatible, so an unmodified OpenAI-SDK or LangChain app
works by setting OPENAI_BASE_URL and OPENAI_API_KEY (the platform injects both).

    app --(OpenAI format, app key)--> /api/llm/v1/... --(registry model, service key)--> model-service --> provider

What it adds on the way through, none of which model-service does:
- WHO: the app key (`hxa_...`, hash-only, one active per environment) names the app, its org and department.
- WHICH MODELS: only active, approved registry models of the app's organisation, visible to its department and
  available in its environment (PROD apps get PROD models; everything else UAT models).
- HOW MUCH: a per-app request rate, and the organisation's cost limits set to block (agent spend plus app spend).
- RECORDS: every call lands in `agentcore_coded_app_llm_usage` with tokens, cost and latency (plan 5.4 shows it).

Errors use OpenAI's shape ({"error": {...}}) so SDKs show the message. Off (404) unless CODED_APPS_ENABLED.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
import secrets
import time
from collections import deque
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from uuid import UUID, uuid4

import httpx
from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request
from fastapi.responses import JSONResponse, StreamingResponse
from loguru import logger
from sqlalchemy import func, text
from sqlmodel import select

from agentcore.api.coded_apps import _switched_on
from agentcore.api.utils import DbSession
from agentcore.services.database.models.coded_app.model import CodedApp, CodedAppApiKey, CodedAppLlmUsage
from agentcore.services.database.models.model_registry.model import ModelRegistry

#: Mounted twice (api/router.py): /api/helix/v1 is the Capability Gateway's name, /api/llm/v1 what deployed apps
#: already call.
router = APIRouter(tags=["Coded apps: Capability Gateway"], dependencies=[Depends(_switched_on)])
PREFIXES = ("/llm/v1", "/helix/v1")

KEY_PREFIX = "hxa_"
#: model-service's provider names; anything else goes as "openai_compatible" (the registry row decides anyway).
PROVIDERS = {"azure_openai": "azure", "azure": "azure", "openai": "openai", "anthropic": "anthropic",
             "google": "google", "google_vertex": "google_vertex", "google_genai_vertex": "google_genai_vertex",
             "groq": "groq", "openrouter": "openrouter"}
#: OpenAI parameters model-service takes as provider kwargs rather than fields.
PASS_THROUGH = ("stop", "tool_choice", "presence_penalty", "frequency_penalty", "parallel_tool_calls")


# ----------------------------------------------------------------------------- app keys
def new_key() -> tuple[str, str, str]:
    """(plaintext, sha256, prefix). Same shape as agent API keys, with its own prefix."""
    plaintext = f"{KEY_PREFIX}{secrets.token_urlsafe(32)}"
    return plaintext, hashlib.sha256(plaintext.encode()).hexdigest(), plaintext[:8]


async def issue_key(session, app_id: UUID, env: str, user_id: UUID | None) -> str:
    """A fresh key for one environment; the previous one stops working. The caller commits.
    `local` keys are per developer (G8): one developer's `helix dev` no longer invalidates a colleague's."""
    query = select(CodedAppApiKey).where(
        CodedAppApiKey.app_id == app_id, CodedAppApiKey.environment == env, CodedAppApiKey.is_active)
    if env == "local":
        query = query.where(CodedAppApiKey.created_by == user_id)
    for old in (await session.exec(query)).all():
        old.is_active = False
        session.add(old)
    plaintext, digest, prefix = new_key()
    session.add(CodedAppApiKey(app_id=app_id, environment=env, key_hash=digest, key_prefix=prefix, created_by=user_id))
    return plaintext


def _error(status: int, message: str, code: str, kind: str = "invalid_request_error", headers: dict | None = None):
    return JSONResponse(status_code=status, headers=headers,
                        content={"error": {"message": message, "type": kind, "code": code, "param": None}})


async def _caller(request: Request, session) -> tuple[CodedApp, str] | JSONResponse:
    """The app and environment an `Authorization: Bearer hxa_...` (or `x-api-key`) key belongs to, or a 15-minute app
    token from the managed-identity exchange (`hxt_...`, Phase 4)."""
    from agentcore.services.coded_apps.identity import APP_TOKEN_PREFIX, read_app_token

    raw = request.headers.get("authorization", "").removeprefix("Bearer ").strip() or request.headers.get("x-api-key", "")
    if raw.startswith(APP_TOKEN_PREFIX):
        found = read_app_token(raw)
        app = await session.get(CodedApp, found[0]) if found else None
        if app is None or app.status == "deleted":
            return _error(401, "This app token is not valid or has expired: exchange again.", "invalid_api_key")
        from agentcore.services.auth.org_status import org_is_active

        if not await org_is_active(app.org_id):
            return _error(403, "This app's organisation has been deleted; nothing is served until it is restored.",
                          "org_deleted", "permission_error")
        if refused := _suspended(app):
            return refused
        return app, found[1]
    if not raw.startswith(KEY_PREFIX):
        return _error(401, "Use the app's Agent Helix key (HELIX_API_KEY, starts with hxa_).", "invalid_api_key")
    row = (await session.exec(select(CodedAppApiKey).where(
        CodedAppApiKey.key_hash == hashlib.sha256(raw.encode()).hexdigest(), CodedAppApiKey.is_active))).first()
    app = await session.get(CodedApp, row.app_id) if row else None
    if row is None or app is None or app.status == "deleted":
        return _error(401, "This key is not valid (rotated, or the app was deleted).", "invalid_api_key")
    from agentcore.services.auth.org_status import org_is_active

    if not await org_is_active(app.org_id):     # G8: a deleted organisation's apps are served nothing until restored
        return _error(403, "This app's organisation has been deleted; nothing is served until it is restored.",
                      "org_deleted", "permission_error")
    if refused := _suspended(app):
        return refused
    row.last_used_at = datetime.now(timezone.utc)
    session.add(row)
    return app, row.environment


def _suspended(app: CodedApp) -> JSONResponse | None:
    """The kill switch for one app: an admin suspended it, so nothing is served until they resume it."""
    if app.status == "suspended":
        return _error(403, "This app is suspended by an admin: the platform serves it nothing until it is resumed.",
                      "app_suspended", "permission_error")
    return None


#: (counter, UTC day) -> calls, when there is no Redis. ponytail: per process; Redis makes it hold across replicas.
_day_counts: dict[tuple[str, str], int] = {}


def _until_midnight() -> int:
    now = datetime.now(timezone.utc)
    return int(86400 - (now.hour * 3600 + now.minute * 60 + now.second)) + 1


async def _count_today(counter: str, *, add: bool = True) -> int:
    """Today's (UTC) calls on a counter, after adding this one when `add`."""
    day = datetime.now(timezone.utc).strftime("%Y%m%d")
    try:
        from agentcore.services.cache.redis_client import get_redis_client
        from agentcore.services.deps import get_settings_service

        redis, key = get_redis_client(get_settings_service()), f"coded-app-day:{counter}:{day}"
        if not add:
            return int(await redis.get(key) or 0)
        count = await redis.incr(key)
        if count == 1:
            await redis.expire(key, 2 * 86400)
        return int(count)
    except Exception:  # noqa: BLE001 -- no Redis: count here instead
        pass
    if add:
        _day_counts[(counter, day)] = _day_counts.get((counter, day), 0) + 1
    return _day_counts.get((counter, day), 0)


async def _gate(session, app: CodedApp, env: str, binding=None) -> JSONResponse | None:
    """What every call that does work passes: its resource is not switched off, the minute's rate limit, then the
    day's quota for the binding and for the app (admin-set; unset means no cap)."""
    from agentcore.services.coded_apps import bindings

    if binding is not None and (off := await bindings.switched_off(session, app.org_id, binding)):
        return _error(403, f"The {bindings.LABELS[binding.resource_type]} '{binding.resource_name}' is switched off "
                           f"for every app by an admin" + (f": {off.reason}" if off.reason else "."),
                      "resource_switched_off", "permission_error")
    if wait := await _rate_limited(app, env):
        return _error(429, f"This app is over its {os.getenv('CODED_APPS_LLM_RPM', '120')} requests a minute.",
                      "rate_limit_exceeded", "rate_limit_error", {"Retry-After": str(wait)})
    cap = int((binding.config or {}).get("daily_quota") or 0) if binding is not None else 0
    if cap and await _count_today(f"binding:{binding.id}") > cap:
        return _error(429, f"This app has used its {cap} calls to '{binding.resource_name}' for today. It resets at "
                           "midnight UTC.", "quota_exceeded", "rate_limit_error",
                      {"Retry-After": str(_until_midnight())})
    if app.daily_quota and await _count_today(f"app:{app.id}") > app.daily_quota:
        return _error(429, f"This app has used its {app.daily_quota} calls for today. It resets at midnight UTC.",
                      "quota_exceeded", "rate_limit_error", {"Retry-After": str(_until_midnight())})
    return None


async def obo_refusal(request: Request, session, app: CodedApp, kind: str, row) -> JSONResponse | None:
    """With a front-door user assertion, the call is narrowed to what that person may also use (Phase 4)."""
    from agentcore.services.coded_apps import identity

    assertion = request.headers.get(identity.ASSERTION_HEADER)
    if not assertion:
        return None
    try:
        person = identity.read_assertion(assertion, app.id)
    except identity.IdentityRefused as exc:
        return _error(exc.status, str(exc), exc.code)
    if not await identity.user_may(session, await identity.person_user(session, person), kind, row):
        return _error(403, "The person this call is for may not use that resource.", "not_permitted_for_user",
                      "permission_error")
    return None


@router.post("/token")
async def exchange_token(request: Request, session: DbSession):
    """Managed-identity token -> 15-minute app token (RFC 8693 shape). Inert until configured (identity.py)."""
    from agentcore.services.coded_apps import azure, identity

    try:
        body = dict(await request.form()) if "form" in request.headers.get("content-type", "") else await request.json()
    except ValueError:
        body = {}
    if body.get("grant_type") != "urn:ietf:params:oauth:grant-type:token-exchange" or not body.get("subject_token"):
        return _error(400, "Send grant_type token-exchange with the app's managed-identity token as subject_token.",
                      "invalid_request")
    try:
        app_id, env = identity.app_from_identity_token(body["subject_token"], resource_group=azure.config().resource_group)
    except identity.IdentityRefused as exc:
        return _error(exc.status, str(exc), exc.code)
    app = await session.get(CodedApp, app_id)
    if app is None or app.status == "deleted":
        return _error(401, "No such app.", "invalid_api_key")
    if refused := _suspended(app):
        return refused
    from agentcore.services.auth.org_status import org_is_active

    if not await org_is_active(app.org_id):
        return _error(403, "This app's organisation has been deleted.", "org_deleted", "permission_error")
    token, ttl = identity.mint_app_token(app.id, env)
    return {"access_token": token, "token_type": "Bearer", "expires_in": ttl,
            "issued_token_type": "urn:ietf:params:oauth:token-type:access_token"}


# ----------------------------------------------------------------------------- which models
def _usable(row: ModelRegistry, app: CodedApp, env: str) -> bool:
    if (row.approval_status or "approved") != "approved" or row.org_id != app.org_id:
        return False
    if ("prod" if env == "prod" else "uat") not in (row.environments or [row.environment]):
        return False
    scope = (row.visibility_scope or "private").lower()
    if scope == "organization":
        return True
    if scope == "department":   # a private model belongs to a person, never to an app
        return app.dept_id is not None and (row.dept_id == app.dept_id
                                            or str(app.dept_id) in {str(d) for d in row.public_dept_ids or []})
    return False


async def _models(session, app: CodedApp, env: str, kind: str | None = None) -> list[ModelRegistry]:
    query = select(ModelRegistry).where(ModelRegistry.is_active, ModelRegistry.org_id == app.org_id)
    if kind:
        query = query.where(ModelRegistry.model_type == kind)
    return [r for r in (await session.exec(query.order_by(ModelRegistry.display_name))).all() if _usable(r, app, env)]


async def _model(session, app: CodedApp, env: str, kind: str, wanted: str) -> ModelRegistry | JSONResponse:
    rows = await _models(session, app, env, kind)
    for row in rows:
        if wanted in (row.display_name, row.model_name, str(row.id)):
            return row
    names = ", ".join(r.display_name for r in rows) or "none"
    return _error(404, f"The model '{wanted}' is not available to this app in {env.upper()}. Available: {names}.",
                  "model_not_found")


# ----------------------------------------------------------------------------- limits
_calls: dict[tuple[UUID, str], deque] = {}


async def _rate_limited(app: CodedApp, env: str) -> int:
    """Seconds to wait when the app is over CODED_APPS_LLM_RPM requests a minute (default 120); 0 when fine.
    Counted in Redis (G8), so the limit holds across Agent Fabric replicas: a fixed one-minute window per app and
    environment. Without Redis it falls back to counting in this process."""
    limit = int(os.getenv("CODED_APPS_LLM_RPM", "120"))
    try:
        from agentcore.services.cache.redis_client import get_redis_client
        from agentcore.services.deps import get_settings_service

        redis, now = get_redis_client(get_settings_service()), time.time()
        key = f"coded-app-rpm:{app.id}:{env}:{int(now // 60)}"
        count = await redis.incr(key)
        if count == 1:
            await redis.expire(key, 120)
        return 0 if count <= limit else int(60 - now % 60) + 1
    except Exception:  # noqa: BLE001 -- no Redis: count here instead
        pass
    now = time.monotonic()
    calls = _calls.setdefault((app.id, env), deque())
    while calls and now - calls[0] >= 60:
        calls.popleft()
    if len(calls) >= limit:
        return int(60 - (now - calls[0])) + 1
    calls.append(now)
    return 0


_cost_decisions: dict[tuple[UUID, UUID | None], tuple[str | None, float]] = {}


async def _over_budget(session, app: CodedApp) -> str | None:
    """The organisation's cost limits set to block, counting what its agents spent (the observability figure the
    dashboard shows) plus what its apps spent through this gateway. A breach message, or None. Decisions are kept
    30 s, like the agents' guard; a telemetry failure counts as 0 for the agent part, never as a block."""
    from agentcore.api.cost_limits import _compute_current_period, _fetch_cost_for_scope
    from agentcore.services.database.models.cost_limit.model import CostLimit
    from agentcore.services.database.models.user.model import User

    key = (app.org_id, app.dept_id)
    if (cached := _cost_decisions.get(key)) and time.monotonic() - cached[1] < 30:
        return cached[0]
    verdict = None
    limits = (await session.exec(select(CostLimit).where(
        CostLimit.org_id == app.org_id, CostLimit.is_enabled == True,  # noqa: E712
        CostLimit.action_on_breach == "notify_and_block"))).all()
    for limit in [lim for lim in limits if lim.dept_id is None or lim.dept_id == app.dept_id]:
        start, end = _compute_current_period(str(limit.period_type), limit.period_start_day)
        query = select(func.coalesce(func.sum(CodedAppLlmUsage.cost_usd), 0.0)).where(
            CodedAppLlmUsage.org_id == limit.org_id, CodedAppLlmUsage.created_at >= start,
            CodedAppLlmUsage.created_at < end)
        if limit.dept_id:
            query = query.where(CodedAppLlmUsage.dept_id == limit.dept_id)
        spent = float((await session.exec(query)).one() or 0)
        try:
            owner = await session.get(User, app.created_by) if app.created_by else None
            spent += await _fetch_cost_for_scope(session, owner, limit.org_id, limit.dept_id, start, end) if owner else 0
        except Exception as exc:  # noqa: BLE001
            logger.warning("cost limit: agents' spend unavailable for org {}: {}", limit.org_id, exc)
        cap = float(limit.limit_amount_usd or 0)
        if cap > 0 and spent >= cap:
            verdict = (f"Your {'department' if limit.dept_id else 'organisation'} has spent ${spent:.2f} of a "
                       f"${cap:.2f} limit set to block. Raise the limit or wait for the next period.")
            break
    _cost_decisions[key] = (verdict, time.monotonic())
    return verdict


async def _price(session, row: ModelRegistry, app: CodedApp) -> tuple[float, float] | None:
    """USD per million (input, output) tokens from the shared price list, the org's own price first."""
    try:
        found = (await session.execute(text(
            "select input_per_million, output_per_million from helix_model_prices "
            "where model_name = :m and (org_id = :o or org_id is null) and effective_from <= now() "
            "order by org_id is null, effective_from desc limit 1"), {"m": row.model_name, "o": app.org_id})).first()
    except Exception:  # noqa: BLE001 -- no price list here: record tokens without a cost
        await session.rollback()
        return None
    return (float(found[0] or 0), float(found[1] or 0)) if found else None


async def _record(app: CodedApp, env: str, kind: str, row: ModelRegistry, usage: dict, ok: bool,
                  started: float, status: str | None = None) -> None:
    from agentcore.services.deps import session_scope

    try:
        async with session_scope() as s:
            prompt, completion = int(usage.get("prompt_tokens") or 0), int(usage.get("completion_tokens") or 0)
            price = await _price(s, row, app) if kind in ("chat", "embedding") else None
            s.add(CodedAppLlmUsage(
                app_id=app.id, org_id=app.org_id, dept_id=app.dept_id, environment=env, kind=kind,
                model=row.display_name, model_id=row.id, prompt_tokens=prompt, completion_tokens=completion,
                cost_usd=(prompt * price[0] + completion * price[1]) / 1e6 if price else None,
                status=status or ("ok" if ok else "error"), latency_ms=int((time.monotonic() - started) * 1000)))
    except Exception:  # noqa: BLE001 -- a lost usage row must not fail the app's call
        logger.exception("coded app LLM usage not recorded for {}", app.name)


async def _admit(request: Request, session, kind: str, wanted: str | None):
    """Key, model and limits, in that order: (app, env, registry row) or the OpenAI-shaped refusal."""
    found = await _caller(request, session)
    if isinstance(found, JSONResponse):
        return found
    app, env = found
    if not wanted:
        return _error(400, "Say which model to use (`model`).", "model_required")
    row = await _model(session, app, env, kind, wanted)
    if isinstance(row, JSONResponse):
        return row
    if refused := await obo_refusal(request, session, app, "model", row):
        return refused
    if refused := await _gate(session, app, env):
        return refused
    if breach := await _over_budget(session, app):
        return _error(402, breach, "cost_limit_breached", "insufficient_quota")
    await session.commit()   # the key's last_used_at
    return app, env, row


def _service() -> tuple[str, dict]:
    from agentcore.services.model_service_client import _get_model_service_settings, _headers

    url, key = _get_model_service_settings()
    return url, _headers(key)


def _upstream_error(r: httpx.Response) -> JSONResponse:
    try:
        detail = r.json().get("detail", r.text)
    except ValueError:
        detail = r.text
    message = (detail.get("error") or json.dumps(detail)) if isinstance(detail, dict) else str(detail)
    headers = {k: v for k, v in r.headers.items() if k.lower() == "retry-after"}
    return _error(r.status_code, f"The model refused the call: {message}", "upstream_error",
                  "rate_limit_error" if r.status_code == 429 else "api_error", headers)


# ----------------------------------------------------------------------------- routes
@router.get("/models")
async def list_models(request: Request, session: DbSession):
    found = await _caller(request, session)
    if isinstance(found, JSONResponse):
        return found
    app, env = found
    await session.commit()
    return {"object": "list", "data": [
        {"id": r.display_name, "object": "model", "created": int(r.created_at.timestamp()) if r.created_at else 0,
         "owned_by": r.provider, "type": "embedding" if r.model_type == "embedding" else "chat"}
        for r in await _models(session, app, env)]}


async def _body(request: Request) -> dict | JSONResponse:
    try:
        body = await request.json()
    except ValueError:
        return _error(400, "The request body is not JSON.", "invalid_json")
    return body if isinstance(body, dict) else _error(400, "The request body must be a JSON object.", "invalid_json")


@router.post("/chat/completions")
async def chat_completions(request: Request, session: DbSession):
    body = await _body(request)
    if isinstance(body, JSONResponse):
        return body
    admitted = await _admit(request, session, "llm", body.get("model"))
    if isinstance(admitted, JSONResponse):
        return admitted
    app, env, row = admitted
    payload = {
        "provider": PROVIDERS.get(row.provider, "openai_compatible"), "model": row.model_name,
        "messages": body.get("messages") or [], "provider_config": {"registry_model_id": str(row.id)},
        "stream": bool(body.get("stream")),
        "max_tokens": body.get("max_tokens") or body.get("max_completion_tokens"),
        **{k: body[k] for k in ("temperature", "top_p", "n", "seed", "tools") if body.get(k) is not None},
    }
    if (body.get("response_format") or {}).get("type") in ("json_object", "json_schema"):
        payload["json_mode"] = True
    if extra := {k: body[k] for k in PASS_THROUGH if k in body}:
        payload["model_kwargs"] = extra
    url, headers = _service()
    started = time.monotonic()

    if not payload["stream"]:
        async with httpx.AsyncClient(timeout=300) as client:
            r = await client.post(f"{url}/v1/chat/completions", json=payload, headers=headers)
        if r.status_code >= 400:
            await _record(app, env, "chat", row, {}, False, started)
            return _upstream_error(r)
        result = r.json()
        result["model"] = row.display_name
        await _record(app, env, "chat", row, result.get("usage") or {}, True, started)
        return result

    async def relay():
        # Recorded at the stream's [DONE], before the client can hang up: a client closing the connection
        # cancels this generator, and work awaited after that never runs.
        usage, ok, recorded = {}, True, False
        try:
            async with httpx.AsyncClient(timeout=None) as client, client.stream(
                    "POST", f"{url}/v1/chat/completions", json=payload, headers=headers) as r:
                if r.status_code >= 400:
                    ok = False
                    await r.aread()
                    yield f"data: {json.dumps(json.loads(_upstream_error(r).body))}\n\n"
                    yield "data: [DONE]\n\n"
                    return
                async for line in r.aiter_lines():
                    if line == "data: [DONE]" and not recorded:
                        recorded = True
                        await _record(app, env, "chat", row, usage, ok, started)
                    if line.startswith("data: ") and line != "data: [DONE]":
                        try:
                            chunk = json.loads(line[6:])
                            usage = chunk.get("usage") or usage
                            ok = ok and "error" not in chunk
                            if "model" in chunk:
                                chunk["model"] = row.display_name
                                line = "data: " + json.dumps(chunk)
                        except ValueError:
                            pass
                    yield line + "\n"
        finally:
            if not recorded:   # cut off before [DONE]: a task outlives the cancelled generator
                asyncio.get_running_loop().create_task(_record(app, env, "chat", row, usage, False, started))

    return StreamingResponse(relay(), media_type="text/event-stream")


def _as_texts(value, model_name: str) -> list[str] | None:
    """Embedding input as text. LangChain's OpenAIEmbeddings sends token arrays by default (it pre-splits long
    text), which model-service does not take, so they are decoded with the same tokenizer LangChain used."""
    def tokens(v) -> bool:
        return isinstance(v, list) and bool(v) and all(isinstance(i, int) for i in v)

    if isinstance(value, str):
        return [value]
    if isinstance(value, list) and value and all(isinstance(v, str) for v in value):
        return value
    if tokens(value):
        value = [value]
    if isinstance(value, list) and value and all(tokens(v) for v in value):
        import tiktoken

        try:
            encoding = tiktoken.encoding_for_model(model_name)
        except KeyError:
            encoding = tiktoken.get_encoding("cl100k_base")   # LangChain's own fallback
        return [encoding.decode(v) for v in value]
    return None


@router.post("/embeddings")
async def embeddings(request: Request, session: DbSession):
    body = await _body(request)
    if isinstance(body, JSONResponse):
        return body
    admitted = await _admit(request, session, "embedding", body.get("model"))
    if isinstance(admitted, JSONResponse):
        return admitted
    app, env, row = admitted
    texts = _as_texts(body.get("input"), row.model_name)
    if texts is None:
        return _error(400, "`input` must be a string, a list of strings, or token arrays.", "invalid_input")
    payload = {"provider": PROVIDERS.get(row.provider, "openai_compatible"), "model": row.model_name,
               "input": texts, "provider_config": {"registry_model_id": str(row.id)}}
    if body.get("dimensions"):
        payload["dimensions"] = body["dimensions"]
    url, headers = _service()
    started = time.monotonic()
    async with httpx.AsyncClient(timeout=300) as client:
        r = await client.post(f"{url}/v1/embeddings", json=payload, headers=headers)
    if r.status_code >= 400:
        await _record(app, env, "embedding", row, {}, False, started)
        return _upstream_error(r)
    result = r.json()
    result["model"] = row.display_name
    await _record(app, env, "embedding", row, result.get("usage") or {}, True, started)
    return result


# ----------------------------------------------------------------------------- traces (5.2)
SPAN_KINDS = {"agent", "chain", "tool", "llm", "embedding", "guardrail", "retrieval", "span"}
MAX_SPANS, MAX_TEXT = 200, 4000


def _clip(value, limit: int = MAX_TEXT) -> str | None:
    if value is None:
        return None
    text_ = value if isinstance(value, str) else json.dumps(value, default=str)
    return text_ if len(text_) <= limit else text_[:limit] + f"... [{len(text_) - limit} more characters]"


def _span(app: CodedApp, env: str, raw: dict):
    """One reported span, checked and clipped; None when it is not usable."""
    from agentcore.services.database.models.coded_app.model import CodedAppTraceSpan

    ids = [str(raw.get(k) or "") for k in ("span_id", "trace_id")]
    if not all(i and len(i) <= 32 and i.isalnum() for i in ids):
        return None
    try:
        started = datetime.fromtimestamp(float(raw["start"]), tz=timezone.utc)
        duration = max(0, int(raw.get("duration_ms") or 0))
    except (KeyError, TypeError, ValueError, OSError):
        return None
    parent = str(raw.get("parent_id") or "")[:32] or None
    usage = raw.get("usage") if isinstance(raw.get("usage"), dict) else {}
    attributes = raw.get("attributes") if isinstance(raw.get("attributes"), dict) else None
    return CodedAppTraceSpan(
        span_id=ids[0], trace_id=ids[1], parent_id=parent, app_id=app.id, org_id=app.org_id, environment=env,
        name=str(raw.get("name") or "span")[:200], kind=raw.get("kind") if raw.get("kind") in SPAN_KINDS else "span",
        status="error" if raw.get("status") == "error" else "ok", started_at=started, duration_ms=duration,
        input=_clip(raw.get("input")), output=_clip(raw.get("output")), model=_clip(raw.get("model"), 120),
        prompt_tokens=usage.get("prompt_tokens"), completion_tokens=usage.get("completion_tokens"),
        attributes=attributes if not attributes or len(json.dumps(attributes)) <= 8000
        else {"note": "attributes over 8000 characters were dropped"})


async def _langfuse_binding(session, app: CodedApp):
    """Where the app's traces go in Observability: its department's Langfuse project, else its organisation's -- the
    projects canvas runs of that department and organisation write to."""
    from agentcore.services.database.models.langfuse_binding.model import LangfuseBinding

    active = select(LangfuseBinding).where(LangfuseBinding.is_active.is_(True))
    if app.dept_id is not None:
        found = (await session.exec(active.where(LangfuseBinding.scope_type == "department",
                                                 LangfuseBinding.dept_id == app.dept_id))).first()
        if found:
            return found
    return (await session.exec(active.where(LangfuseBinding.scope_type == "org_admin",
                                            LangfuseBinding.org_id == app.org_id,
                                            LangfuseBinding.dept_id.is_(None)))).first()


def _langfuse_events(app: CodedApp, env: str, spans: list) -> list[dict]:
    """Langfuse ingestion events: a trace upsert per trace (owner, tags, environment), and a span -- or a generation
    for model calls -- per span, nested as reported. The owner is the trace's user, as Observability filters on."""
    now = datetime.now(timezone.utc).isoformat()
    roots = {s.trace_id: s for s in spans if s.parent_id is None}
    events = []
    for trace_id in dict.fromkeys(s.trace_id for s in spans):
        body = {"id": trace_id, "userId": str(app.created_by) if app.created_by else None, "environment": env,
                "tags": ["coded-app", f"app:{app.name}", env],
                "metadata": {"app_id": str(app.id), "app": app.name, "environment": env}}
        if root := roots.get(trace_id):
            body |= {"name": f"{app.name}: {root.name}", "input": root.input, "output": root.output,
                     "timestamp": root.started_at.isoformat()}
        events.append({"id": uuid4().hex, "type": "trace-create", "timestamp": now, "body": body})
    for s in spans:
        model_call = s.kind in ("llm", "embedding")
        body = {"id": s.span_id, "traceId": s.trace_id, "parentObservationId": s.parent_id, "name": s.name,
                "startTime": s.started_at.isoformat(),
                "endTime": (s.started_at + timedelta(milliseconds=s.duration_ms or 0)).isoformat(),
                "input": s.input, "output": s.output, "environment": env,
                "metadata": {"kind": s.kind, **(s.attributes or {})},
                "level": "ERROR" if s.status == "error" else "DEFAULT"}
        if model_call:
            body |= {"model": s.model,
                     "usage": {"input": s.prompt_tokens, "output": s.completion_tokens, "unit": "TOKENS"}}
        events.append({"id": uuid4().hex, "type": "generation-create" if model_call else "span-create",
                       "timestamp": now, "body": body})
    return events


async def _to_langfuse(host: str, public_key: str, secret_key: str, events: list[dict], app_name: str) -> None:
    """Best effort, after the response: the spans are already stored for the app page either way."""
    try:
        async with httpx.AsyncClient(timeout=15) as client:
            r = await client.post(f"{host.rstrip('/')}/api/public/ingestion", json={"batch": events},
                                  auth=(public_key, secret_key))
        failed = (r.json() or {}).get("errors") if r.status_code in (200, 207) else None
        if r.status_code not in (200, 207) or failed:
            logger.warning("Langfuse refused {} trace events of {}: {} {}", len(failed or events), app_name,
                           r.status_code, str(failed or r.text)[:300])
    except Exception as exc:  # noqa: BLE001 -- Observability must never break an app's tracing
        logger.warning("could not forward {}'s traces to Langfuse: {}", app_name, exc)


@router.post("/traces")
async def report_spans(request: Request, session: DbSession, background: BackgroundTasks):
    """Spans from `agenthelix.trace` (batched by the SDK). Bad spans are skipped and counted, never fatal. Stored for
    the app page's Traces tab and forwarded to the app's Langfuse project, so they show in Observability too."""
    found = await _caller(request, session)
    if isinstance(found, JSONResponse):
        return found
    app, env = found
    body = await _body(request)
    if isinstance(body, JSONResponse):
        return body
    raw = body.get("spans")
    if not isinstance(raw, list) or len(raw) > MAX_SPANS:
        return _error(400, f"Send `spans` as a list of at most {MAX_SPANS}.", "invalid_spans")
    spans = [s for s in (_span(app, env, r) for r in raw if isinstance(r, dict)) if s is not None]
    dropped = body.get("dropped")
    if isinstance(dropped, int) and dropped > 0:
        # Spans the SDK could not deliver earlier (the platform was unreachable): one marker on the Traces tab, so a
        # gap in the traces is seen rather than silent.
        marker = _span(app, env, {"span_id": secrets.token_hex(8), "trace_id": secrets.token_hex(16),
                                  "name": f"{dropped} span(s) were not delivered", "kind": "span", "status": "error",
                                  "start": time.time(), "duration_ms": 0,
                                  "output": "The app could not reach the platform; these spans were lost.",
                                  "attributes": {"dropped": dropped}})
        if marker is not None:
            spans.append(marker)
    session.add_all(spans)
    binding = await _langfuse_binding(session, app) if spans else None
    if binding is not None:
        from agentcore.services.observability.provisioning import get_langfuse_provisioning_service

        decrypt = get_langfuse_provisioning_service().decrypt_secret
        background.add_task(_to_langfuse, binding.langfuse_host, decrypt(binding.public_key_encrypted),
                            decrypt(binding.secret_key_encrypted), _langfuse_events(app, env, spans), app.name)
    await session.commit()
    return {"accepted": len(spans), "rejected": len(raw) - len(spans)}


# ----------------------------------------------------------------------------- guardrails (5.2)
def _guardrail_usable(row, app: CodedApp) -> bool:
    """Active, and global or the app's organisation (and department, when the guardrail has one); never private."""
    if (row.status or "") != "active" or (row.visibility or "").lower() == "private":
        return False
    if row.org_id is not None and row.org_id != app.org_id:
        return False
    return row.dept_id is None or row.dept_id == app.dept_id or str(app.dept_id) in set(row.public_dept_ids or [])


@router.post("/guardrails/check")
async def check_guardrail(request: Request, session: DbSession):
    """Run text through one of the organisation's guardrails (the same service canvas agents use).
    Body: {"text": "...", "guardrail": "<name or id>"}; the guardrail may be left out when only one applies."""
    from agentcore.services.database.models.guardrail_catalogue.model import GuardrailCatalogue
    from agentcore.services.guardrail_service_client import apply_nemo_guardrail_via_service

    found = await _caller(request, session)
    if isinstance(found, JSONResponse):
        return found
    app, env = found
    body = await _body(request)
    if isinstance(body, JSONResponse):
        return body
    if not isinstance(body.get("text"), str):
        return _error(400, "Send the `text` to check.", "invalid_input")
    rows = [r for r in (await session.exec(select(GuardrailCatalogue))).all() if _guardrail_usable(r, app)]
    wanted = body.get("guardrail")
    picked = [r for r in rows if wanted in (r.name, str(r.id))] if wanted else rows
    if len(picked) != 1:
        names = ", ".join(r.name for r in rows) or "none"
        return _error(404 if wanted else 400, f"Say which guardrail to use (`guardrail`). Available: {names}.",
                      "guardrail_not_found")
    guard, started = picked[0], time.monotonic()
    pin = None
    if env == "prod":   # the version this app's last PROD promotion pinned; a newer guardrail runs its active one
        from agentcore.services.coded_apps import bindings

        pin = await bindings.find(session, app, env, "guardrail", str(guard.id))
    await session.commit()
    try:
        result = await apply_nemo_guardrail_via_service(
            body["text"], str(guard.id), environment="prod" if env == "prod" else None,
            guardrail_version_id=pin.pinned_version if pin else None)
    except Exception as exc:  # noqa: BLE001 -- the service is down or refused: the app decides (fail open/closed)
        logger.warning("guardrail check for {} failed: {}", app.name, exc)
        return _error(503, f"The guardrail service could not check this: {exc}", "guardrail_unavailable",
                      "api_error")
    usage = {"prompt_tokens": result.get("input_tokens"), "completion_tokens": result.get("output_tokens")}
    await _record(app, env, "guardrail", SimpleNamespace(display_name=guard.name, id=None, model_name=guard.name),
                  usage, True, started, status=str(result.get("action") or "passthrough")[:12])
    return {"guardrail": guard.name, "action": result.get("action"), "blocked": result.get("action") == "blocked",
            "output_text": result.get("output_text")}


# ----------------------------------------------------------------------------- MCP servers (SDK plan, Phase 2)
MCP_PROTOCOL = "2025-03-26"


def _rpc(request_id, result=None, error: tuple[int, str] | None = None) -> dict:
    if error:
        return {"jsonrpc": "2.0", "id": request_id, "error": {"code": error[0], "message": error[1]}}
    return {"jsonrpc": "2.0", "id": request_id, "result": result}


@router.post("/mcp/{server:path}")
async def mcp_proxy(server: str, request: Request, session: DbSession):
    """A bound MCP server as a streamable-HTTP MCP endpoint (JSON responses). Only the binding's tools are listed or
    callable; the server's own credentials stay in the platform. Any MCP client can point here with the app key."""
    from fastapi.responses import Response

    from agentcore.services.coded_apps import bindings
    from agentcore.services.mcp_service_client import (get_mcp_server_via_service, invoke_tool_via_service,
                                                       list_tools_via_service)

    found = await _caller(request, session)
    if isinstance(found, JSONResponse):
        return found
    app, env = found
    stage = bindings.stage_of(env)
    binding = await bindings.find(session, app, env, "mcp", server)
    if binding is None:
        return _error(403, f"This app has no {stage.upper()} binding to the MCP server '{server}' "
                           f"(`helix bind mcp {server}`).", "not_bound")
    row = await get_mcp_server_via_service(binding.resource_id)
    if row is None:
        return _error(404, f"The MCP server '{server}' no longer exists.", "not_found")
    if reason := bindings.mcp_refusal(row, app, stage):
        return _error(403, f"The MCP server '{server}' is not available to this app in {stage.upper()} ({reason}).",
                      reason)
    if refused := await obo_refusal(request, session, app, "mcp", row):
        return refused
    body = await _body(request)
    if isinstance(body, JSONResponse):
        return body
    allowed, rid = set(binding.config.get("tools") or []), body.get("id")
    method, params = body.get("method") or "", body.get("params") or {}
    await session.commit()
    if method.startswith("notifications/"):
        return Response(status_code=202)
    if method == "initialize":
        return _rpc(rid, {"protocolVersion": params.get("protocolVersion") or MCP_PROTOCOL,
                          "capabilities": {"tools": {}}, "serverInfo": {"name": server, "version": "agent-helix"}})
    if method == "ping":
        return _rpc(rid, {})
    if method == "tools/list":
        tools = await list_tools_via_service(binding.resource_id)
        return _rpc(rid, {"tools": [{"name": t["name"], "description": t.get("description") or "",
                                     "inputSchema": t.get("input_schema") or {"type": "object", "properties": {}}}
                                    for t in tools if not allowed or t["name"] in allowed]})
    if method == "tools/call":
        name = params.get("name")
        if allowed and name not in allowed:
            return _rpc(rid, error=(-32602, f"The tool '{name}' is not in this app's binding to '{server}'."))
        if refused := await _gate(session, app, env, binding):
            return refused
        started = time.monotonic()
        result = await invoke_tool_via_service(binding.resource_id, name, params.get("arguments") or {})
        ok = bool(result.get("success", True))
        await _record(app, env, "mcp", SimpleNamespace(display_name=f"{server}/{name}"[:120], id=None,
                                                       model_name=name), {}, ok, started)
        content = result.get("content") or ([{"type": "text", "text": result.get("error") or ""}] if not ok else [])
        return _rpc(rid, {"content": content, "isError": not ok})
    return _rpc(rid, error=(-32601, f"The method '{method}' is not supported here."))


# ----------------------------------------------------------------------------- Context Helix (SDK plan, Phase 2)
@router.post("/context/{product:path}")
async def context_proxy(product: str, request: Request, session: DbSession):
    """A bound Context Helix product's MCP endpoint, reached with the app's key: Agent Fabric presents the credential
    it holds for the app (pinned to the version its stage was bound or promoted with). Helix's own policy -- scopes,
    quota, masking -- still applies to every call."""
    from agentcore.services.coded_apps import bindings, context_broker

    found = await _caller(request, session)
    if isinstance(found, JSONResponse):
        return found
    app, env = found
    stage = bindings.stage_of(env)
    binding = await bindings.find(session, app, env, "context_product", product)
    if binding is None:
        return _error(403, f"This app has no {stage.upper()} binding to the context product '{product}' "
                           f"(`helix bind context-product {product}`).", "not_bound")
    if refused := await obo_refusal(request, session, app, "context_product", binding):
        return refused
    body = await _body(request)
    if isinstance(body, JSONResponse):
        return body
    await session.commit()
    if refused := await _gate(session, app, env, binding):
        return refused
    started = time.monotonic()
    for fresh in (False, True):   # a token revoked or expired early: one fresh one, then give up
        try:
            token = await context_broker.token(binding, fresh=fresh)
        except HTTPException as exc:
            return _error(exc.status_code, str((exc.detail or {}).get("message") if isinstance(exc.detail, dict)
                                               else exc.detail), "context_unavailable")
        async with httpx.AsyncClient(timeout=120) as client:
            r = await client.post(f"{context_broker.helix_url()}/v2/mcp/{binding.resource_id}", json=body,
                                  headers={"Authorization": f"Bearer {token}"})
        if r.status_code != 401:
            break
    if body.get("method") == "tools/call":
        tool = (body.get("params") or {}).get("name") or "?"
        await _record(app, env, "context", SimpleNamespace(display_name=f"{binding.resource_name}/{tool}"[:120],
                                                           id=None, model_name=tool), {}, r.status_code < 400, started)
    try:
        return JSONResponse(r.json(), status_code=r.status_code)
    except ValueError:
        return _error(502, "Context Helix answered with something that is not JSON.", "context_unavailable")


# ----------------------------------------------------------------------------- discovery (plan 4, Phase 1)
CATALOG_KINDS = ("models", "embeddings", "guardrails", "mcp", "context_products", "connectors", "knowledge_bases",
                 "graphs", "agents")
#: Catalog kinds that list the app's bindings, and the binding kind each one is.
BOUND_KINDS = {"mcp": "mcp", "context_products": "context_product", "connectors": "connector",
               "knowledge_bases": "vector_db", "graphs": "graph", "agents": "agent"}


@router.get("/catalog/{kind}")
async def catalog(kind: str, request: Request, session: DbSession):
    """What this app may use in its environment, by the same rules the calls themselves are checked with."""
    from agentcore.services.database.models.guardrail_catalogue.model import GuardrailCatalogue

    found = await _caller(request, session)
    if isinstance(found, JSONResponse):
        return found
    app, env = found
    if kind not in CATALOG_KINDS:
        return _error(404, f"Unknown catalog '{kind}'. Kinds: {', '.join(CATALOG_KINDS)}.", "unknown_catalog")
    if kind in BOUND_KINDS:   # bound resources: what this stage's bindings allow
        from agentcore.services.coded_apps import bindings

        rows = await bindings.live(session, app.id, bindings.stage_of(env), BOUND_KINDS[kind])
        data = [{"id": r.resource_id, "name": r.resource_name, "kind": r.resource_type, **r.config,
                 **({"pinned_version": r.pinned_version} if r.pinned_version else {})} for r in rows]
    elif kind == "guardrails":
        rows = [r for r in (await session.exec(select(GuardrailCatalogue))).all() if _guardrail_usable(r, app)]
        data = [{"id": str(r.id), "name": r.name, "kind": "guardrail", "description": r.description} for r in rows]
    else:
        rows = await _models(session, app, env, "embedding" if kind == "embeddings" else "llm")
        data = [{"id": str(r.id), "name": r.display_name, "kind": "embedding" if kind == "embeddings" else "chat",
                 "provider": r.provider, "model": r.model_name} for r in rows]
    await session.commit()
    return {"object": "list", "kind": kind, "environment": env, "data": sorted(data, key=lambda d: d["name"])}


# ----------------------------------------------------------------------------- human approval (6.6)
#: HITL thread ids of coded apps' requests. Deciding one only records the decision (there is no canvas graph to
#: resume); the app reads it with GET /approvals/{id}.
APPROVAL_THREAD = "coded-"
MAX_ACTIONS = 5


@router.post("/approvals")
async def request_approval(request: Request, session: DbSession):
    """Ask a person to decide, in the same HITL inbox canvas agents' Human Approval uses.
    Body: {"question": str, "context": str?, "actions": [str]? (default Approve/Reject), "session_id": str?}.
    It goes to the app's department admin, else the organisation's super admin, with a notification."""
    from agentcore.api.coded_apps import _approver
    from agentcore.services.approval_notifications import upsert_approval_notification
    from agentcore.services.database.models.hitl_request.model import HITLRequest, HITLStatus

    found = await _caller(request, session)
    if isinstance(found, JSONResponse):
        return found
    app, env = found
    body = await _body(request)
    if isinstance(body, JSONResponse):
        return body
    question, actions = body.get("question"), body.get("actions") or ["Approve", "Reject"]
    if not isinstance(question, str) or not question.strip():
        return _error(400, "Send the `question` the person is asked to decide.", "invalid_approval")
    if (not isinstance(actions, list) or not 0 < len(actions) <= MAX_ACTIONS
            or not all(isinstance(a, str) and 0 < len(a.strip()) <= 40 for a in actions)):
        return _error(400, f"`actions` are 1 to {MAX_ACTIONS} button labels, e.g. [\"Approve\", \"Reject\"].",
                      "invalid_approval")
    try:
        assignee = await _approver(session, app, SimpleNamespace(id=None))
    except HTTPException as exc:
        return _error(409, str(exc.detail), "no_approver")
    thread_id = f"{APPROVAL_THREAD}{uuid4()}"
    row = HITLRequest(thread_id=thread_id, agent_id=app.id, session_id=str(body.get("session_id") or thread_id)[:200],
                      interrupt_data={"question": _clip(question), "context": _clip(body.get("context")) or "",
                                      "actions": [a.strip() for a in actions], "app": app.name, "environment": env},
                      status=HITLStatus.PENDING, assigned_to=assignee, dept_id=app.dept_id, org_id=app.org_id,
                      is_deployed_run=True)
    session.add(row)
    await upsert_approval_notification(session, recipient_user_id=assignee, entity_type="hitl_assignment",
                                       entity_id=str(row.id), link="/hitl-approvals",
                                       title=f"{app.name} ({env.upper()}) is asking for your decision.")
    await session.commit()
    return {"id": thread_id, "status": "pending"}


@router.get("/approvals/{approval_id}")
async def approval_decision(approval_id: str, request: Request, session: DbSession):
    """{"status": "pending" | "approved" | "rejected" | "edited" | "cancelled", "decision": {action, feedback, ...}}."""
    from agentcore.services.database.models.hitl_request.model import HITLRequest

    found = await _caller(request, session)
    if isinstance(found, JSONResponse):
        return found
    app, _env = found
    row = (await session.exec(select(HITLRequest).where(HITLRequest.thread_id == approval_id,
                                                        HITLRequest.agent_id == app.id))).first()
    await session.commit()
    if row is None:
        return _error(404, f"No approval request {approval_id} for this app.", "approval_not_found")
    status = row.status.value if hasattr(row.status, "value") else str(row.status)
    return {"id": approval_id, "status": status, "decision": row.decision,
            "decided_at": row.decided_at.isoformat() if row.decided_at else None}
