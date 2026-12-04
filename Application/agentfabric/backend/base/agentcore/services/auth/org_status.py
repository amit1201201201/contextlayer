"""Is this organisation still there? (docs/agent-product-deletion-plan.md, phase U3)

Root deletes an organisation by setting `platform_organizations.status` to `soft_deleted`, and restores it by setting
it back. Nothing else changes, so every path that RUNS an agent from outside -- the run API, triggers, Teams,
agent-to-agent -- asks here and refuses while the organisation is gone; after a restore exactly what was running runs
again. Cached for 30 seconds per organisation: these paths are hot, and a delete taking half a minute to bite is fine.
"""
from __future__ import annotations

import time
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import text

GONE = "This organisation has been deleted."
_TTL = 30.0
_cache: dict[str, tuple[float, bool]] = {}


async def org_is_active(org_id: UUID | str | None) -> bool:
    if not org_id:
        return True
    key = str(org_id)
    hit = _cache.get(key)
    if hit and hit[0] > time.monotonic():
        return hit[1]
    from agentcore.services.deps import session_scope

    async with session_scope() as session:
        status = (await session.execute(text("SELECT status FROM platform_organizations WHERE id = :o"),
                                        {"o": key})).scalar()
    active = status in (None, "active", "provisioning")
    _cache[key] = (time.monotonic() + _TTL, active)
    return active


async def agent_org_active(agent_id: UUID | str) -> bool:
    from agentcore.services.deps import session_scope

    async with session_scope() as session:
        org_id = (await session.execute(text("SELECT org_id FROM agentcore_agent WHERE id = :a"),
                                        {"a": str(agent_id)})).scalar()
    return await org_is_active(org_id)


async def refuse_if_org_deleted(agent_id: UUID | str) -> None:
    if not await agent_org_active(agent_id):
        raise HTTPException(status_code=403, detail=GONE)
