"""Coded agents in orchestration chat (plan 5.3). A service with `agent: true` answers the agent contract, and
orchestration chat lists and calls it next to canvas agents; the canvas path itself is not changed.

Agent contract v1, at the service's route ("/" -> /invoke and /stream):
    POST /invoke  {"input": str, "session_id": str, "user": {"id", "email", "name", "person_id"}}  ->  {"output": str}
                  `user` is the person asking (all null for a trigger); trusted because only the platform holds the key.
    POST /stream  same body  ->  text/event-stream:  {"type": "token", "text": "..."} ... {"type": "end", "output": "..."}
The platform calls with `Authorization: Bearer <the app's key for that environment>` (the app has it as HELIX_API_KEY;
`agenthelix.agent.authorized` compares). These two paths skip the end-user sign-in; the key protects them.

Who may chat with a coded agent: root, the organisation's admins, and anyone on the app's access list for that
environment (the same people its own sign-in lets in). Off (nothing listed, nothing resolved) unless
CODED_APPS_ENABLED.
"""
from __future__ import annotations

import json
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from uuid import UUID

import httpx
from loguru import logger
from fastapi import HTTPException
from sqlmodel import select

from agentcore.services.coded_apps import azure, pipeline
from agentcore.services.database.models.coded_app.model import (
    CodedApp, CodedAppAccess, CodedAppDeployment, CodedAppVersion)

TIMEOUT = 300


@dataclass
class CodedAgentTarget:
    """What orchestration chat needs about one live coded agent; shaped like a canvas deployment where it reads one."""

    id: UUID                    # the deployment
    agent_id: UUID              # the app
    agent_name: str
    agent_description: str | None
    org_id: UUID
    dept_id: UUID | None
    version_number: int
    environment: str            # uat | prod
    url: str                    # the agent service's base URL (entry point + route)
    deployed_by: UUID | None
    kind: str = "coded"


async def _may_chat(session, user, app: CodedApp, env: str) -> bool:
    from agentcore.services.auth.permissions import normalize_role
    from agentcore.services.auth.scope_membership import scope_memberships

    role = normalize_role(getattr(user, "role", None))
    if role == "root":
        return True
    if role in ("super_admin", "department_admin"):
        orgs, _ = await scope_memberships(session, user.id)
        if app.org_id in orgs:
            return True
    email = (getattr(user, "email", None) or getattr(user, "username", "") or "").lower()
    return bool(email) and (await session.exec(select(CodedAppAccess.id).where(
        CodedAppAccess.app_id == app.id, CodedAppAccess.environment == env,
        CodedAppAccess.email == email))).first() is not None


async def _targets(session, user, deployment_id: UUID | None = None, *, app_id: UUID | None = None,
                   environment: str | None = None) -> list[CodedAgentTarget]:
    """Live UAT/PROD deployments whose helix.yaml has an `agent: true` service with a route, that `user` may use
    (user None: the platform itself, for triggers)."""
    from agenthelix.spec import Manifest

    if not azure.enabled():
        return []
    query = (select(CodedAppDeployment, CodedApp, CodedAppVersion)
             .join(CodedApp, CodedApp.id == CodedAppDeployment.app_id)
             .join(CodedAppVersion, CodedAppVersion.id == CodedAppDeployment.version_id)
             .where(CodedAppDeployment.status == "running", CodedAppDeployment.environment.in_(("uat", "prod")),
                    CodedAppDeployment.url.is_not(None), CodedApp.status != "deleted"))
    if deployment_id:
        query = query.where(CodedAppDeployment.id == deployment_id)
    if app_id:
        query = query.where(CodedAppDeployment.app_id == app_id, CodedAppDeployment.environment == environment)
    out = []
    for dep, app, version in (await session.exec(query.order_by(CodedApp.name))).all():
        agents = [s for s in Manifest.model_validate(version.manifest).services.values() if s.agent and s.route]
        if not agents or (user is not None and not await _may_chat(session, user, app, dep.environment)):
            continue
        # ponytail: one agent per app (the first); several would each need their own entry in the list
        route = agents[0].route.rstrip("/")
        out.append(CodedAgentTarget(
            id=dep.id, agent_id=app.id, agent_name=app.name, org_id=app.org_id, dept_id=app.dept_id,
            agent_description=f"Coded agent{' · ' + app.description if app.description else ''}",
            version_number=version.number, environment=dep.environment, url=f"{dep.url}{route}",
            deployed_by=dep.deployed_by))
    return out


async def summaries(session, user) -> list[dict]:
    """Rows for orchestration chat's agent list (OrchAgentSummary fields)."""
    return [{"deploy_id": t.id, "agent_id": t.agent_id, "agent_name": t.agent_name,
             "agent_description": t.agent_description, "version_number": t.version_number,
             "version_label": f"v{t.version_number}", "environment": t.environment}
            for t in await _targets(session, user)]


async def resolve(session, user, deployment_id: UUID) -> CodedAgentTarget | None:
    """The coded agent behind a deployment id; None when it is not a coded app's deployment at all."""
    if not azure.enabled() or await session.get(CodedAppDeployment, deployment_id) is None:
        return None
    found = await _targets(session, user, deployment_id)
    if not found:
        raise HTTPException(status_code=403, detail="This coded agent is not live, has no `agent: true` service, "
                                                    "or you are not on its access list.")
    return found[0]


_keys: dict[tuple[UUID, str], tuple[str, float]] = {}


async def _key(target: CodedAgentTarget) -> str:
    """The app's own key for the environment, from Key Vault (kept 5 minutes)."""
    cached = _keys.get((target.agent_id, target.environment))
    if cached and time.monotonic() - cached[1] < 300:
        return cached[0]
    key = await azure.get_secret(pipeline.vault_secret_name(target.agent_id, target.environment, pipeline.PLATFORM_KEY))
    _keys[(target.agent_id, target.environment)] = (key, time.monotonic())
    return key


def _output(body) -> str:
    if isinstance(body, dict):
        return str(body.get("output") or body.get("text") or body.get("answer") or "")
    return str(body or "")


async def _person(user_id: str | None, email: str | None) -> dict:
    """Who is asking, as the contract carries it: the Agent Fabric user's id, email and name, and their platform
    person id. Callers pass the id (orchestration chat passed nothing else, so agents could not tell whose leave to
    look up); the rest is read here, once, for every path."""
    out = {"id": user_id, "email": email, "name": None, "person_id": None}
    if not user_id:
        return out
    try:
        from sqlalchemy import text

        from agentcore.services.deps import session_scope

        async with session_scope() as s:
            row = (await s.execute(text("""
                SELECT u.id, COALESCE(NULLIF(u.email, ''), CASE WHEN u.username LIKE '%@%' THEN u.username END) AS email,
                       COALESCE(NULLIF(trim(u.display_name), ''), pe.display_name) AS name, u.platform_person_id
                  FROM agentcore_user u LEFT JOIN platform_persons pe ON pe.id = u.platform_person_id
                 WHERE u.id = CAST(:u AS uuid)"""), {"u": str(user_id)})).mappings().first()
    except Exception as exc:  # noqa: BLE001 -- the call still goes; the agent sees what the caller passed
        logger.warning("coded agent: could not look up user {}: {}", user_id, exc)
        return out
    if row is None:
        return out
    return {"id": str(row["id"]), "email": email or row["email"], "name": row["name"],
            "person_id": str(row["platform_person_id"]) if row["platform_person_id"] else None}


async def call(target: CodedAgentTarget, *, input_value: str, session_id: str, stream: bool = False,
               event_manager=None, user_id: str | None = None, user_email: str | None = None,
               **_ignored) -> tuple[str, bool, list]:
    """Ask the coded agent; same return as the canvas path: (text, interrupted, content_blocks).
    Streaming forwards each token to the chat as canvas tokens are forwarded."""
    headers = {"Authorization": f"Bearer {await _key(target)}"}
    body = {"input": input_value, "session_id": session_id, "user": await _person(user_id, user_email)}
    async with httpx.AsyncClient(timeout=TIMEOUT) as client:
        if stream and event_manager is not None:
            async with client.stream("POST", f"{target.url}/stream", json=body, headers=headers) as r:
                if r.status_code == 404:   # no /stream: answer in one piece
                    stream = False
                elif r.status_code >= 400:
                    await r.aread()
                    raise RuntimeError(f"{target.agent_name} refused the message ({r.status_code}): {r.text[:300]}")
                else:
                    parts, final, message_id = [], None, f"coded-{session_id}-{int(time.time() * 1000)}"
                    async for line in r.aiter_lines():
                        if not line.startswith("data:"):
                            continue
                        try:
                            event = json.loads(line[5:].strip())
                        except ValueError:
                            continue
                        if event.get("type") == "token" and event.get("text"):
                            parts.append(event["text"])
                            event_manager.on_token(data={"chunk": event["text"], "id": message_id})
                        elif event.get("type") == "end":
                            final = _output(event)
                        elif event.get("type") == "error":
                            raise RuntimeError(f"{target.agent_name}: {event.get('message') or 'failed'}")
                    return (final or "".join(parts)), False, []
        r = await client.post(f"{target.url}/invoke", json=body, headers=headers)
        if r.status_code >= 400:
            raise RuntimeError(f"{target.agent_name} refused the message ({r.status_code}): {r.text[:300]}")
        try:
            return _output(r.json()), False, []
        except ValueError:
            return r.text, False, []


# ----------------------------------------------------------------------------- triggers (plan 6.6)
#: helix.yaml's settings, in the names the platform's email and folder monitors read.
FOLDER_STORAGE = {"azure_blob": "Azure Blob Storage", "sharepoint": "SharePoint"}
TRIGGER_ON = {"new": "New Files", "modified": "Modified Files", "both": "Both"}


async def trigger_connectors(session, app: CodedApp, manifest) -> dict:
    """The connector each trigger names, from the app's organisation; refuses unknown names or the wrong kind."""
    from agentcore.services.database.models.connector_catalogue.model import ConnectorCatalogue

    out = {}
    for name, trigger in manifest.triggers.items():
        wanted = ("outlook",) if trigger.email else tuple(FOLDER_STORAGE)
        connector = (trigger.email or trigger.folder).connector
        row = (await session.exec(select(ConnectorCatalogue).where(
            ConnectorCatalogue.org_id == app.org_id, ConnectorCatalogue.name == connector))).first()
        if row is None or row.provider not in wanted:
            kind = "an Outlook" if trigger.email else "an Azure Blob Storage or SharePoint"
            raise pipeline.Failed(f"trigger '{name}': there is no {kind} connector named '{connector}' in this "
                                  "organisation (Agent Helix > Connectors)")
        out[name] = row
    return out


async def _delete_trigger(session, row) -> None:
    """The trigger and its run log (the log's foreign key has no cascade; the canvas delete removes it the same way)."""
    from sqlalchemy import delete

    from agentcore.services.database.models.trigger_config.model import TriggerExecutionLogTable

    await session.exec(delete(TriggerExecutionLogTable).where(TriggerExecutionLogTable.trigger_config_id == row.id))
    await session.delete(row)


def _monitor(trigger, connector) -> tuple[str, dict]:
    if trigger.email:
        e = trigger.email
        return "email_monitor", {
            "connector_id": str(connector.id), "account_email": e.account or "", "mail_folder": e.folder,
            "filter_sender": e.from_ or "", "filter_subject": e.subject or "", "unread_only": e.unread_only,
            "mark_as_read": e.mark_as_read, "fetch_attachments": e.attachments, "poll_interval_seconds": trigger.every}
    f = trigger.folder
    return "folder_monitor", {
        "connector_id": str(connector.id), "storage_type": FOLDER_STORAGE[connector.provider],
        "file_types": f.types, "trigger_on": TRIGGER_ON[f.trigger_on], "move_processed": False,
        "poll_interval_seconds": trigger.every}


async def sync_triggers(app: CodedApp, env: str, manifest, connectors: dict, user_id: UUID | None) -> list[str]:
    """Make the app's triggers in `env` match helix.yaml. A trigger kept by name keeps its memory of the emails and
    files it has already handed over, so a redeploy does not hand them over again."""
    from agentcore.api.triggers import _register_trigger, _unregister_trigger
    from agentcore.services.database.models.trigger_config.model import TriggerConfigTable, TriggerTypeEnum
    from agentcore.services.deps import session_scope

    async with session_scope() as s:
        rows = {r.trigger_config.get("name"): r for r in (await s.exec(select(TriggerConfigTable).where(
            TriggerConfigTable.coded_app_id == app.id, TriggerConfigTable.environment == env))).all()}
        gone = [(r.id, r.trigger_type) for n, r in rows.items() if n not in manifest.triggers]
        for name in [n for n in rows if n not in manifest.triggers]:
            await _delete_trigger(s, rows.pop(name))
        for name, trigger in manifest.triggers.items():
            kind, settings = _monitor(trigger, connectors[name])
            row = rows.get(name) or TriggerConfigTable(coded_app_id=app.id, environment=env, created_by=user_id,
                                                       trigger_type=TriggerTypeEnum(kind), trigger_config={})
            seen = row.trigger_config.get("_seen_keys")
            row.trigger_type, row.is_active = TriggerTypeEnum(kind), True
            row.trigger_config = {**settings, "name": name, **({"_seen_keys": seen} if seen else {})}
            row.updated_at = datetime.now(timezone.utc)
            s.add(row)
            rows[name] = row
        await s.flush()
        live = list(rows.values())
        for row in live:
            s.expunge(row)
    for trigger_id, kind in gone:
        await _unregister_trigger(trigger_id, kind)
    for row in live:
        await _register_trigger(row)
    return ([f"{r.trigger_config['name']}: {r.trigger_type.value.split('_')[0]} every "
             f"{r.trigger_config['poll_interval_seconds']}s" for r in live]
            + [f"removed {len(gone)} trigger(s) no longer in helix.yaml"] * bool(gone))


async def stop_triggers(app_id: UUID, env: str | None = None, *, delete: bool = False) -> None:
    """Stop the app's monitors (every environment when env is None): paused with the app, or removed with it."""
    from agentcore.api.triggers import _unregister_trigger
    from agentcore.services.database.models.trigger_config.model import TriggerConfigTable
    from agentcore.services.deps import session_scope

    async with session_scope() as s:
        query = select(TriggerConfigTable).where(TriggerConfigTable.coded_app_id == app_id)
        rows = (await s.exec(query if env is None else query.where(TriggerConfigTable.environment == env))).all()
        for row in rows:
            await _unregister_trigger(row.id, row.trigger_type)
            if delete:
                await _delete_trigger(s, row)
            else:
                row.is_active = False
                s.add(row)


async def start_triggers(app_id: UUID, env: str) -> None:
    from agentcore.api.triggers import _register_trigger
    from agentcore.services.database.models.trigger_config.model import TriggerConfigTable
    from agentcore.services.deps import session_scope

    async with session_scope() as s:
        rows = (await s.exec(select(TriggerConfigTable).where(
            TriggerConfigTable.coded_app_id == app_id, TriggerConfigTable.environment == env))).all()
        for row in rows:
            row.is_active = True
            s.add(row)
        await s.flush()
        for row in rows:
            s.expunge(row)
    for row in rows:
        await _register_trigger(row)


async def run_for_trigger(app_id: UUID, environment: str, payload: dict) -> bool:
    """A trigger firing for a coded app: its agent gets the event as `input` (JSON). False when `app_id` is not a
    coded app; raises (so the trigger's log says why) when the agent is not live or refuses."""
    from uuid import uuid4

    from agentcore.services.deps import session_scope

    async with session_scope() as s:
        app = await s.get(CodedApp, app_id)
        if app is None:
            return False
        if not azure.enabled():
            raise RuntimeError("Coded apps are switched off (CODED_APPS_ENABLED), so this trigger cannot run")
        found = await _targets(s, None, app_id=app_id, environment=environment)
    if not found:
        raise RuntimeError(f"{app.name} has no live agent in {environment.upper()} (stopped, or not deployed)")
    await call(found[0], input_value=json.dumps(payload, default=str), session_id=f"trigger-{uuid4()}")
    return True
