"""Which platform resources a coded app may use (SDK plan, Phase 2): bound, visible to the app, and offered at its stage.

An app's authority is the intersection of three things:
- **bound:** a live `agentcore_coded_app_binding` row for its stage;
- **visible:** the resource is shared with the app's organisation or department, and approved. A person's private
  resource never serves an app;
- **offered:** the resource is available at the app's stage.

It never grows with the binding developer's own rights. The same rules answer the gateway at run time and
`helix bind` at bind time (where the developer must also see the resource, as the UI shows it).
Refusals carry a reason: `not_bound`, `not_visible`, `wrong_stage`.
"""
from __future__ import annotations

import time
from datetime import datetime, timezone
from types import SimpleNamespace

from sqlmodel import select

from agentcore.services.database.models.coded_app.model import CodedApp, CodedAppBinding

#: What can be bound now. Models and guardrails are not bound: an app uses any its department may see.
KINDS = {"mcp": "MCP server", "context_product": "Context Helix product", "connector": "connector",
         "vector_db": "knowledge base", "graph": "knowledge graph", "agent": "canvas agent"}
#: Graph knowledge bases are tracked in the vector-DB catalogue under this provider (they have no table of their own).
GRAPH_PROVIDER = "Neo4j Graph"
#: Every kind of row, bindable or not: `guardrail` rows are PROD version pins written at a promotion (no binding).
LABELS = KINDS | {"guardrail": "guardrail version pin"}


def stage_of(environment: str) -> str:
    """local, dev and uat runs use the UAT stage; prod uses PROD."""
    return "prod" if environment == "prod" else "uat"


def _shared_with(row: dict, app: CodedApp) -> bool:
    """Shared with the app's organisation, or with its department; never a person's private resource."""
    if str(row.get("org_id") or "") != str(app.org_id):
        return False
    visibility = str(row.get("visibility") or "private").lower()
    if visibility == "private":
        return False
    if row.get("public_scope") == "organization":
        return True
    departments = {str(d) for d in row.get("public_dept_ids") or []} | ({str(row["dept_id"])} if row.get("dept_id") else set())
    return app.dept_id is not None and str(app.dept_id) in departments


def mcp_refusal(server: dict, app: CodedApp, stage: str) -> str | None:
    """Why the app may not use this MCP server at this stage, or None when it may."""
    if (server.get("approval_status") or "approved") != "approved" or not _shared_with(server, app):
        return "not_visible"
    if stage not in [str(e).lower() for e in server.get("environments") or [server.get("deployment_env") or "uat"]]:
        return "wrong_stage"
    return None


def connector_refusal(row, app: CodedApp) -> str | None:
    """Why the app may not use this connector, or None. Connectors serve every stage (decision 4, rule 3)."""
    shared = _shared_with({"org_id": row.org_id, "dept_id": row.dept_id, "visibility": row.visibility,
                           "public_scope": row.public_scope, "public_dept_ids": row.public_dept_ids}, app)
    if not shared:
        return "not_visible"
    return None if row.status == "connected" else "not_connected"


def store_refusal(row, app: CodedApp, stage: str) -> str | None:
    """Why the app may not search this vector index or graph (a vector-DB catalogue row), or None. The catalogue
    scopes rows to an organisation or one of its departments; an app sees its organisation's and its department's."""
    if row.org_id is None or row.org_id != app.org_id or (row.dept_id is not None and row.dept_id != app.dept_id):
        return "not_visible"
    return None if (row.environment or "uat") == stage else "wrong_stage"


async def live_release(session, agent_id, stage: str):
    """The agent's current UAT or PROD release: published, active and enabled (what orchestration chat runs)."""
    from agentcore.services.database.models.agent_deployment_prod.model import (AgentDeploymentProd,
                                                                                 DeploymentPRODStatusEnum)
    from agentcore.services.database.models.agent_deployment_uat.model import (AgentDeploymentUAT,
                                                                                DeploymentUATStatusEnum)

    model, published = ((AgentDeploymentProd, DeploymentPRODStatusEnum.PUBLISHED) if stage == "prod"
                         else (AgentDeploymentUAT, DeploymentUATStatusEnum.PUBLISHED))
    return (await session.exec(select(model).where(
        model.agent_id == agent_id, model.status == published, model.is_active.is_(True), model.is_enabled.is_(True))
        .order_by(model.version_number.desc()))).first()


def agent_refusal(release, app: CodedApp) -> str | None:
    """Why the app may not run this release, or None. Same organisation; the app's department, a department it is
    shared with, or published to the whole organisation (PUBLIC)."""
    if release is None:
        return "not_released"
    if release.org_id != app.org_id:
        return "not_visible"
    public = str(getattr(release.visibility, "value", release.visibility)).upper() == "PUBLIC"
    shared = {str(d) for d in (getattr(release, "dept_ids", None) or [])}
    # Same scope (an organisation-level app may use an organisation-level agent), or shared with the app's department.
    if public or release.dept_id == app.dept_id or (app.dept_id is not None and str(app.dept_id) in shared):
        return None
    return "not_visible"


def org_wide(row: dict) -> bool:
    """Shared with the whole organisation: a PROD binding to it needs the super admin (decision P2-4)."""
    return str(row.get("visibility") or "").lower() != "private" and row.get("public_scope") == "organization"


async def live(session, app_id, stage: str, kind: str | None = None) -> list[CodedAppBinding]:
    query = select(CodedAppBinding).where(CodedAppBinding.app_id == app_id, CodedAppBinding.stage == stage,
                                          CodedAppBinding.revoked_at.is_(None))
    if kind:
        query = query.where(CodedAppBinding.resource_type == kind)
    return list((await session.exec(query.order_by(CodedAppBinding.resource_name))).all())


#: The gateway's binding decisions, kept briefly as read-only snapshots: key -> (snapshot or None, when). Every change
#: bumps a generation number in Redis after its commit (`forget`); each Agent Fabric process drops what it holds when
#: it sees the number move, so a revoked binding, a quota or a switch-off applies at once on every worker and replica.
#: Without Redis no process could hear of another's change, so nothing is cached.
CACHE_SECONDS = 30
GENERATION_KEY = "coded-app-policy-generation"
_found: dict[tuple, tuple] = {}
_off: dict[tuple, tuple] = {}
_seen: int | None = None   # the generation the caches were filled under


def _redis():
    from agentcore.services.cache.redis_client import get_redis_client
    from agentcore.services.deps import get_settings_service

    return get_redis_client(get_settings_service())


async def _generation() -> int | None:
    try:
        return int(await _redis().get(GENERATION_KEY) or 0)
    except Exception:  # noqa: BLE001 -- no Redis: no cache
        return None


async def forget() -> None:
    """Drop the cached decisions here and in every other process. Call it AFTER committing a bind, unbind,
    promotion, quota change or switch-off: a process that reads before the commit must see the number move after."""
    _found.clear()
    _off.clear()
    try:
        await _redis().incr(GENERATION_KEY)
    except Exception:  # noqa: BLE001 -- no Redis: nothing is cached anywhere
        pass


def _snapshot(row):
    return SimpleNamespace(**row.model_dump()) if row is not None else None


async def _cached(cache: dict, key: tuple, read):
    """`read()`'s row as a snapshot, from the cache while the generation holds and it is under CACHE_SECONDS old."""
    global _seen
    generation = await _generation()
    if generation is not None and generation != _seen:
        _found.clear()
        _off.clear()
        _seen = generation
    hit = cache.get(key)
    if generation is not None and hit and time.monotonic() - hit[1] < CACHE_SECONDS:
        return hit[0]
    value = _snapshot(await read())
    if generation is not None:
        cache[key] = (value, time.monotonic())
    return value


async def find(session, app: CodedApp, environment: str, kind: str, wanted: str):
    """The app's live binding at its stage for a resource named by name or id, as a read-only snapshot (the gateway
    reads it on every call, so it is cached up to CACHE_SECONDS). Admin paths that change bindings use `live`."""
    async def read():
        return next((r for r in await live(session, app.id, stage_of(environment), kind)
                     if wanted in (r.resource_name, r.resource_id)), None)

    return await _cached(_found, (app.id, stage_of(environment), kind, wanted), read)


async def switched_off(session, org_id, binding):
    """The organisation-wide switch-off covering this binding's resource, or None (cached like `find`)."""
    from agentcore.services.database.models.coded_app.model import CodedAppSwitchedOff

    async def read():
        return (await session.exec(select(CodedAppSwitchedOff).where(
            CodedAppSwitchedOff.org_id == org_id, CodedAppSwitchedOff.resource_type == binding.resource_type,
            CodedAppSwitchedOff.resource_id == binding.resource_id))).first()

    return await _cached(_off, (org_id, binding.resource_type, binding.resource_id), read)


def revoke(row: CodedAppBinding, user_id) -> None:
    row.revoked_at, row.revoked_by = datetime.now(timezone.utc), user_id   # the caller commits, then forget()s
