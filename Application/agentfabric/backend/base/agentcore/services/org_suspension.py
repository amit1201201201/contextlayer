"""Stopping and restarting a deleted organisation's running work (docs/agent-product-deletion-plan.md, phase U3).

Root deletes an organisation in the control plane (`status = 'soft_deleted'`); the control plane cannot reach this
product, so this sweep looks every minute. For a deleted organisation it stops each UAT/PROD deployment and trigger
still running -- the Control Panel's Stop (`is_active = false`, the agents.yaml entry removed, so the pod goes) -- and
records it in `agentcore_org_suspension`. When the organisation is active again it starts exactly the recorded ones
and forgets them. Meanwhile every run path already refuses the organisation (`services/auth/org_status.py`), so this
is about freeing what the deployments hold, not about stopping requests.

One backend acts per sweep (an advisory lock); agent pods do not run it.
"""
from __future__ import annotations

import asyncio
import os

from loguru import logger
from sqlalchemy import text

TABLES = {"uat": "agentcore_agent_deployment_uat", "prod": "agentcore_agent_deployment_prod"}
EVERY_SECONDS = 60


async def sweep() -> dict:
    from agentcore.services.deps import session_scope

    stopped, started = [], []           # (kind, id, agent_id, agent_name, version, trigger_type)
    async with session_scope() as s:
        if not (await s.execute(text("SELECT pg_try_advisory_xact_lock(hashtext('agentcore_org_suspension'))"))).scalar():
            return {}
        deleted = list((await s.execute(text(
            "SELECT id FROM platform_organizations WHERE status = 'soft_deleted'"))).scalars().all())
        if deleted:
            for env, table in TABLES.items():
                for r in (await s.execute(text(f"""
                        SELECT d.id, d.agent_id, d.agent_name, d.version_number, d.org_id FROM {table} d
                         WHERE d.org_id = ANY(:o) AND d.is_active AND d.status::text = 'PUBLISHED'"""),
                        {"o": deleted})).all():
                    await s.execute(text(f"UPDATE {table} SET is_active = false WHERE id = :i"), {"i": r.id})
                    await s.execute(text("""INSERT INTO agentcore_org_suspension (id, org_id, kind, item_id, created_at)
                                            VALUES (gen_random_uuid(), :o, :k, :i, now())"""),
                                    {"o": r.org_id, "k": env, "i": r.id})
                    stopped.append((env, r.id, r.agent_id, r.agent_name, r.version_number, None))
            for r in (await s.execute(text("""
                    SELECT t.id, t.trigger_type, COALESCE(a.org_id, c.org_id) AS org_id
                      FROM agentcore_trigger_config t
                      LEFT JOIN agentcore_agent a ON a.id = t.agent_id
                      LEFT JOIN agentcore_coded_app c ON c.id = t.coded_app_id    -- a coded app's triggers stop too
                     WHERE COALESCE(a.org_id, c.org_id) = ANY(:o) AND t.is_active"""), {"o": deleted})).all():
                await s.execute(text("UPDATE agentcore_trigger_config SET is_active = false WHERE id = :i"), {"i": r.id})
                await s.execute(text("""INSERT INTO agentcore_org_suspension (id, org_id, kind, item_id, created_at)
                                        VALUES (gen_random_uuid(), :o, 'trigger', :i, now())"""),
                                {"o": r.org_id, "i": r.id})
                stopped.append(("trigger", r.id, None, None, None, r.trigger_type))
        back = (await s.execute(text("""
            SELECT x.id, x.kind, x.item_id FROM agentcore_org_suspension x
              JOIN platform_organizations o ON o.id = x.org_id
             WHERE o.status IN ('active', 'provisioning')"""))).all()
        for r in back:
            if r.kind in TABLES:
                d = (await s.execute(text(f"""
                    UPDATE {TABLES[r.kind]} SET is_active = true WHERE id = :i
                    RETURNING id, agent_id, agent_name, version_number"""), {"i": r.item_id})).first()
                if d:
                    started.append((r.kind, d.id, d.agent_id, d.agent_name, d.version_number, None))
            else:
                t = (await s.execute(text("""
                    UPDATE agentcore_trigger_config SET is_active = true WHERE id = :i
                    RETURNING id, trigger_type"""), {"i": r.item_id})).first()
                if t:
                    started.append(("trigger", t.id, None, None, None, t.trigger_type))
            await s.execute(text("DELETE FROM agentcore_org_suspension WHERE id = :i"), {"i": r.id})
        await s.commit()
    await _apply(stopped, started)
    if stopped or started:
        logger.info("org suspension sweep: stopped {}, restarted {}", len(stopped), len(started))
    return {"stopped": len(stopped), "started": len(started)}


async def _apply(stopped, started) -> None:
    """Outside the transaction, like the Control Panel's toggle: the GitOps manifest, and this process's triggers."""
    from agentcore.api.triggers import _register_trigger, _unregister_trigger
    from agentcore.services.database.models.trigger_config.model import TriggerConfigTable, TriggerTypeEnum
    from agentcore.services.deps import session_scope
    from agentcore.services.manifest import add_manifest_entry, remove_manifest_entry

    for kind, item, agent_id, name, version, trigger_type in stopped:
        try:
            if kind == "trigger":
                await _unregister_trigger(item, TriggerTypeEnum(trigger_type))
            else:
                await asyncio.to_thread(remove_manifest_entry, deployment_id=str(item))
        except Exception as exc:  # noqa: BLE001 -- the row is already stopped; runs are refused regardless
            logger.warning("org suspension: could not stop {} {}: {}", kind, item, exc)
    for kind, item, agent_id, name, version, trigger_type in started:
        try:
            if kind == "trigger":
                async with session_scope() as s:
                    record = await s.get(TriggerConfigTable, item)
                if record:
                    await _register_trigger(record)
            else:
                await asyncio.to_thread(add_manifest_entry, agent_id=str(agent_id), agent_name=name,
                                        version_number=f"v{version}", environment=kind, deployment_id=str(item))
        except Exception as exc:  # noqa: BLE001
            logger.warning("org suspension: could not restart {} {}: {}", kind, item, exc)


async def run_forever() -> None:
    if os.environ.get("AGENTCORE_IS_POD"):
        return
    while True:
        try:
            await sweep()
        except Exception as exc:  # noqa: BLE001 -- the next minute tries again
            logger.warning("org suspension sweep failed: {}", exc)
        await asyncio.sleep(EVERY_SECONDS)
