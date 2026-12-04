"""Deleting an agent, or some of its deployed versions (docs/agent-product-deletion-plan.md, phase D1).

WHO: the agent's owner, the admin of the agent's own department, or the super admin of its organisation, each with
the `delete_agent` permission. Never root. The owner deletes dev/UAT versions directly; the PROD versions they ask
to delete wait for the department admin (else the org's super admin) in Review & Approval. Those admins delete PROD
directly. Anything touching PROD needs the agent's name typed in.

WHAT: removing a version removes only that version -- its agents.yaml entry (so its pod stops), its deployment row
and everything tied to it (API keys, triggers, registry entry, recipients, bundles, approval request, conversations).
Nothing is re-activated in its place: callers that name no version get the newest version still running there, or
nothing. "Delete completely" removes every version, then the agent.
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import datetime, timezone
from uuid import UUID

from fastapi import APIRouter, HTTPException
from loguru import logger
from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlmodel import select

from agentcore.api.utils import CurrentActiveUser, DbSession, cascade_delete_agent
from agentcore.services.auth.permissions import get_permissions_for_role, normalize_role
from agentcore.services.database.models.agent.model import Agent
from agentcore.services.database.models.agent_deletion.model import (
    APPROVED, PENDING, REJECTED, AgentAuditLog, AgentDeletionRequest)
from agentcore.services.database.models.agent_deployment_prod.model import AgentDeploymentProd
from agentcore.services.database.models.agent_deployment_uat.model import AgentDeploymentUAT
from agentcore.services.database.models.user.model import User

router = APIRouter(prefix="/agents", tags=["agents"])

PERMISSION = "delete_agent"
TABLES = {"uat": AgentDeploymentUAT, "prod": AgentDeploymentProd}

# Everything tied to ONE deployed version, removed in one statement (Postgres checks the plain foreign keys at the
# end of the statement, so children and parent go together). Rows that predate deployment_id are matched by
# agent + environment + version.
_TIED = """
  d_tel AS (DELETE FROM agentcore_trigger_execution_log WHERE trigger_config_id IN (SELECT id FROM agentcore_trigger_config
              WHERE deployment_id = :d OR (agent_id = :a AND lower(environment) = :env AND version IN (:v, :vn)))),
  d_tc  AS (DELETE FROM agentcore_trigger_config WHERE deployment_id = :d
              OR (agent_id = :a AND lower(environment) = :env AND version IN (:v, :vn))),
  d_arr AS (DELETE FROM agentcore_agent_registry_rating WHERE registry_id IN
              (SELECT id FROM agentcore_agent_registry WHERE agent_deployment_id = :d)),
  d_are AS (DELETE FROM agentcore_agent_registry WHERE agent_deployment_id = :d),
  d_apr AS (DELETE FROM agentcore_agent_publish_recipient WHERE deploy_id = :d),
  d_ab  AS (DELETE FROM agentcore_agent_bundle WHERE deployment_id = :d),
  d_aak AS (DELETE FROM agentcore_agent_api_key WHERE deployment_id = :d
              OR (agent_id = :a AND lower(environment) = :env AND version IN (:v, :vn))),"""
_REMOVE_VERSION = {
    "uat": "WITH" + _TIED + """
  d_cv  AS (DELETE FROM agentcore_conversation_uat WHERE deployment_id = :d),
  d_tx  AS (DELETE FROM agentcore_transaction_uat WHERE deployment_id = :d),
  d_pp  AS (UPDATE agentcore_agent_deployment_prod SET promoted_from_uat_id = NULL WHERE promoted_from_uat_id = :d)
DELETE FROM agentcore_agent_deployment_uat WHERE id = :d""",
    "prod": "WITH" + _TIED + """
  d_cv  AS (DELETE FROM agentcore_conversation_prod WHERE deployment_id = :d),
  d_tx  AS (DELETE FROM agentcore_transaction_prod WHERE deployment_id = :d),
  d_apq AS (DELETE FROM agentcore_approval_request WHERE deployment_id = :d)
DELETE FROM agentcore_agent_deployment_prod WHERE id = :d""",
}
# What is tied to the agent itself, once every version is gone (cascade_delete_agent then takes the agent's own
# conversations, transactions and builds, and the agent).
_REMOVE_AGENT_TIES = """
WITH
  d_tel AS (DELETE FROM agentcore_trigger_execution_log WHERE trigger_config_id IN
              (SELECT id FROM agentcore_trigger_config WHERE agent_id = :a)),
  d_tc  AS (DELETE FROM agentcore_trigger_config WHERE agent_id = :a),
  d_apq AS (DELETE FROM agentcore_approval_request WHERE agent_id = :a),
  d_arr AS (DELETE FROM agentcore_agent_registry_rating WHERE registry_id IN
              (SELECT id FROM agentcore_agent_registry WHERE agent_id = :a)),
  d_are AS (DELETE FROM agentcore_agent_registry WHERE agent_id = :a),
  d_apr AS (DELETE FROM agentcore_agent_publish_recipient WHERE agent_id = :a),
  d_ab  AS (DELETE FROM agentcore_agent_bundle WHERE agent_id = :a),
  d_aak AS (DELETE FROM agentcore_agent_api_key WHERE agent_id = :a),
  d_ael AS (DELETE FROM agentcore_agent_edit_lock WHERE agent_id = :a),
  d_tms AS (DELETE FROM agentcore_teams_app WHERE agent_id = :a),
  d_gel AS (UPDATE agentcore_guardrail_execution_log SET agent_id = NULL WHERE agent_id = :a)
UPDATE agentcore_hitl_request SET status = 'cancelled' WHERE agent_id = :a AND status = 'pending'"""


# ----------------------------------------------------------------------------- who may delete
@dataclass
class Rights:
    can_delete: bool          # dev/UAT versions, and the agent itself when nothing is in PROD
    prod_direct: bool         # PROD versions without approval
    acting_as: str | None     # department_admin | super_admin | owner
    reason: str | None = None


async def administers(session, user, agent: Agent) -> str | None:
    """"department_admin" when the person is bound as admin of the agent's own department, "super_admin" when they
    are a super admin of its organisation, else None."""
    from agentcore.services.auth.dept_admin import scopes_administered_by
    from agentcore.services.auth.scope_membership import scope_memberships

    if agent.dept_id and agent.dept_id in set(await scopes_administered_by(session, user.id)):
        return "department_admin"
    if (normalize_role(getattr(user, "role", None)) == "super_admin" and agent.org_id
            and agent.org_id in set((await scope_memberships(session, user.id))[0])):
        return "super_admin"
    return None


async def rights(session, user, agent: Agent) -> Rights:
    if normalize_role(getattr(user, "role", None)) == "root":
        return Rights(False, False, None, "Root does not delete agents; the organisation's admins do.")
    if PERMISSION not in await get_permissions_for_role(user.role):
        return Rights(False, False, None, "Your role does not have the delete_agent permission.")
    if admin := await administers(session, user, agent):
        return Rights(True, True, admin)
    if agent.user_id == user.id:
        return Rights(True, False, "owner")
    return Rights(False, False, None, "Only the agent's owner, its department admin or its organisation's super admin "
                                      "can delete it.")


# ----------------------------------------------------------------------------- what is deployed
def _value(x) -> str:
    return str(getattr(x, "value", x) or "")


async def versions(session, agent_id: UUID) -> list[dict]:
    """Every UAT/PROD deployment of the agent, newest first, with what it serves and what is tied to it."""
    out = []
    for env, table in TABLES.items():
        for row in (await session.exec(select(table).where(table.agent_id == agent_id))).all():
            serving = _value(row.status) == "PUBLISHED" and bool(row.is_active)
            out.append({"deployment_id": str(row.id), "environment": env, "version": row.version_number,
                        "status": _value(row.status), "serving": serving, "enabled": bool(row.is_enabled),
                        "moved_to_prod": bool(getattr(row, "moved_to_prod", False)),
                        "promoted_from_uat_id": str(getattr(row, "promoted_from_uat_id", None) or "") or None,
                        "deployed_at": row.deployed_at.isoformat() if getattr(row, "deployed_at", None) else None})
    for env in TABLES:   # the default: what a caller naming no version gets (newest running), as the run API decides
        running = [v for v in out if v["environment"] == env and v["serving"]]
        if running:
            max(running, key=lambda v: v["version"])["default"] = True
    if out:
        ids = [UUID(v["deployment_id"]) for v in out]
        counts = {}
        for name, sql in (
                ("api_keys", "SELECT deployment_id, count(*) FROM agentcore_agent_api_key WHERE deployment_id = ANY(:ids) GROUP BY 1"),
                ("triggers", "SELECT deployment_id, count(*) FROM agentcore_trigger_config WHERE deployment_id = ANY(:ids) GROUP BY 1"),
                ("shared_with", "SELECT deploy_id, count(*) FROM agentcore_agent_publish_recipient WHERE deploy_id = ANY(:ids) GROUP BY 1"),
                ("in_registry", "SELECT agent_deployment_id, count(*) FROM agentcore_agent_registry WHERE agent_deployment_id = ANY(:ids) GROUP BY 1")):
            counts[name] = {str(k): n for k, n in (await session.execute(text(sql), {"ids": ids})).all()}
        for v in out:
            v.setdefault("default", False)
            for name, per in counts.items():
                v[name] = per.get(v["deployment_id"], 0)
            v["in_registry"] = bool(v["in_registry"])
    return sorted(out, key=lambda v: (v["environment"] != "prod", -v["version"]))


def after(rows: list[dict], removed: set[str]) -> dict[str, int | None]:
    """{env: the version callers naming no version get afterwards, or None for nothing}, only for environments
    whose default is being removed. Only versions already running take over; nothing is re-activated."""
    out = {}
    for env in TABLES:
        default = next((v for v in rows if v["environment"] == env and v.get("default")), None)
        if default and default["deployment_id"] in removed:
            left = [v for v in rows if v["environment"] == env and v["serving"] and v["deployment_id"] not in removed]
            out[env] = max(left, key=lambda v: v["version"])["version"] if left else None
    return out


async def _approver(session, agent: Agent, requester_id: UUID) -> UUID | None:
    """Who an owner's PROD deletion goes to: the department's admin, else the organisation's super admin."""
    from agentcore.services.auth import dept_admin
    from agentcore.services.auth.super_admin import resolve_super_admin_user_id
    from agentcore.services.database.models.department.model import Department

    department = await session.get(Department, agent.dept_id) if agent.dept_id else None
    admin = await dept_admin.resolve(department) if department else None
    if admin and admin != requester_id:
        return admin
    return await resolve_super_admin_user_id(session, agent.org_id, exclude_user_id=requester_id)


def _name(user: User | None) -> str:
    return (user.display_name or user.username) if user else "someone"


# ----------------------------------------------------------------------------- doing it
async def _remove_version(session, agent: Agent, v: dict, actor: User, how: str) -> None:
    from agentcore.api.triggers import _unregister_trigger
    from agentcore.services.database.models.trigger_config.model import TriggerConfigTable

    d, env, num = UUID(v["deployment_id"]), v["environment"], v["version"]
    params = {"d": d, "a": agent.id, "env": env, "v": f"v{num}", "vn": str(num)}
    for trig in (await session.exec(select(TriggerConfigTable).where(
            (TriggerConfigTable.deployment_id == d) | ((TriggerConfigTable.agent_id == agent.id)
                                                       & (TriggerConfigTable.environment == env)
                                                       & TriggerConfigTable.version.in_([params["v"], params["vn"]]))))).all():
        try:
            await _unregister_trigger(trig.id, trig.trigger_type)
        except Exception as exc:  # noqa: BLE001 -- the row goes anyway; a monitor left running finds no trigger
            logger.warning("could not stop trigger {} of {}: {}", trig.id, agent.name, exc)
    await session.execute(text(_REMOVE_VERSION[env]), params)
    session.add(AgentAuditLog(agent_id=agent.id, agent_name=agent.name, action="version_removed", actor_id=actor.id,
                              org_id=agent.org_id, dept_id=agent.dept_id, environment=env, version=num,
                              details={"deployment_id": v["deployment_id"], "how": how, "was_default": v.get("default"),
                                       "status": v["status"]}))


async def _delete_agent(session, agent: Agent, actor: User, how: str) -> None:
    """Every version must already be gone (the caller removes them first)."""
    from agentcore.api.triggers import _unregister_trigger
    from agentcore.services.database.models.trigger_config.model import TriggerConfigTable

    for trig in (await session.exec(select(TriggerConfigTable).where(TriggerConfigTable.agent_id == agent.id))).all():
        try:
            await _unregister_trigger(trig.id, trig.trigger_type)
        except Exception as exc:  # noqa: BLE001
            logger.warning("could not stop trigger {} of {}: {}", trig.id, agent.name, exc)
    await session.execute(text(_REMOVE_AGENT_TIES), {"a": agent.id})
    session.add(AgentAuditLog(agent_id=agent.id, agent_name=agent.name, action="agent_deleted", actor_id=actor.id,
                              org_id=agent.org_id, dept_id=agent.dept_id, details={"how": how, "owner_id": str(agent.user_id)}))
    await cascade_delete_agent(session, agent.id)


async def _after_commit(agent: Agent, removed: list[dict], agent_deleted: bool) -> None:
    """Outside the transaction: the GitOps manifest (so the pods stop) and the search index."""
    from agentcore.services.manifest import remove_manifest_entry

    for v in removed:
        await asyncio.to_thread(remove_manifest_entry, deployment_id=v["deployment_id"])
    if agent_deleted:
        from agentcore.services.semantic_search import delete_entity_embedding

        asyncio.create_task(delete_entity_embedding("agents", str(agent.id)))


async def _notify(session, recipient: UUID | None, entity_type: str, entity_id: str, title: str, link: str) -> None:
    from agentcore.services.approval_notifications import upsert_approval_notification

    if recipient and await session.get(User, recipient):   # the person may have been deleted since
        await upsert_approval_notification(session, recipient_user_id=recipient, entity_type=entity_type,
                                           entity_id=entity_id, title=title[:250], link=link)


def _label(rows: list[dict]) -> str:
    return ", ".join(f"{v['environment'].upper()} v{v['version']}" for v in rows)


# ----------------------------------------------------------------------------- API
async def _agent(session, agent_id: UUID) -> Agent:
    agent = await session.get(Agent, agent_id)
    if agent is None:
        raise HTTPException(status_code=404, detail="Agent not found.")
    return agent


@router.get("/{agent_id}/deletion")
async def deletion_preview(agent_id: UUID, session: DbSession, current_user: CurrentActiveUser):
    """What deleting this agent involves, for the delete dialog: may the caller, which versions run where, what each
    has tied to it, who an owner's PROD request goes to, and any request already waiting."""
    agent = await _agent(session, agent_id)
    may = await rights(session, current_user, agent)
    if not may.can_delete and agent.user_id != current_user.id:
        raise HTTPException(status_code=403, detail=may.reason)
    rows = await versions(session, agent.id)
    pending = (await session.exec(select(AgentDeletionRequest).where(
        AgentDeletionRequest.agent_id == agent.id, AgentDeletionRequest.status == PENDING))).first()
    approver = None
    if may.can_delete and not may.prod_direct and any(v["environment"] == "prod" for v in rows):
        approver_id = await _approver(session, agent, current_user.id)
        approver = {"id": str(approver_id), "name": _name(await session.get(User, approver_id))} if approver_id else None
    owner = await session.get(User, agent.user_id) if agent.user_id else None
    teams = (await session.execute(text("SELECT count(*) FROM agentcore_teams_app WHERE agent_id = :a"),
                                   {"a": agent.id})).scalar()
    return {"agent": {"id": str(agent.id), "name": agent.name, "owner_id": str(agent.user_id) if agent.user_id else None,
                      "owner_name": _name(owner) if owner else None},
            "rights": {"can_delete": may.can_delete, "prod_direct": may.prod_direct, "acting_as": may.acting_as,
                       "reason": may.reason},
            "versions": rows, "teams_app": bool(teams), "approver": approver,
            "pending_request": {"id": str(pending.id), "versions": pending.versions, "delete_agent": pending.delete_agent,
                                "created_at": pending.created_at.isoformat()} if pending else None}


class DeletionIn(BaseModel):
    deployment_ids: list[UUID] = Field(default_factory=list)
    delete_agent: bool = False          # every version, then the agent
    confirm_name: str | None = None     # required when PROD is involved
    reason: str | None = Field(default=None, max_length=2000)   # goes with an owner's PROD request


@router.post("/{agent_id}/deletion")
async def delete_versions(agent_id: UUID, body: DeletionIn, session: DbSession, current_user: CurrentActiveUser):
    """Delete the chosen versions (or the whole agent). The owner's PROD part is sent for approval; everything else
    happens now."""
    agent = await _agent(session, agent_id)
    may = await rights(session, current_user, agent)
    if not may.can_delete:
        raise HTTPException(status_code=403, detail=may.reason)
    rows = await versions(session, agent.id)
    by_id = {v["deployment_id"]: v for v in rows}
    unknown = [str(d) for d in body.deployment_ids if str(d) not in by_id]
    if unknown:
        raise HTTPException(status_code=400, detail=f"These are not deployments of {agent.name}: {', '.join(unknown)}")
    chosen = rows if body.delete_agent else [by_id[str(d)] for d in dict.fromkeys(body.deployment_ids)]
    if not chosen and not body.delete_agent:
        raise HTTPException(status_code=400, detail="Choose the versions to delete, or delete the agent completely.")
    prod = [v for v in chosen if v["environment"] == "prod"]
    if prod and (body.confirm_name or "").strip() != agent.name:
        raise HTTPException(status_code=400, detail=f"PROD is involved: type the agent's name ({agent.name}) to confirm.")
    pending = (await session.exec(select(AgentDeletionRequest).where(
        AgentDeletionRequest.agent_id == agent.id, AgentDeletionRequest.status == PENDING))).first()
    to_request = prod if prod and not may.prod_direct else []
    if to_request and pending:
        raise HTTPException(status_code=409, detail="A deletion request for this agent's PROD versions is already "
                                                    "waiting for approval.")
    now_rows = [v for v in chosen if v not in to_request]
    how = "direct" if may.prod_direct or not prod else "owner"
    request = None
    if to_request:
        approver = await _approver(session, agent, current_user.id)
        if approver is None:
            raise HTTPException(status_code=409, detail="Nobody can approve deleting PROD versions: the agent's "
                                                        "department has no admin and its organisation no super admin.")
        request = AgentDeletionRequest(
            agent_id=agent.id, agent_name=agent.name, org_id=agent.org_id, dept_id=agent.dept_id,
            requested_by=current_user.id, request_to=approver, delete_agent=body.delete_agent, reason=body.reason,
            versions=[{"deployment_id": v["deployment_id"], "version": v["version"]} for v in to_request])
        session.add(request)
        await session.flush()
        session.add(AgentAuditLog(agent_id=agent.id, agent_name=agent.name, action="deletion_requested",
                                  actor_id=current_user.id, org_id=agent.org_id, dept_id=agent.dept_id,
                                  environment="prod", details={"request_id": str(request.id), "versions": request.versions,
                                                               "delete_agent": body.delete_agent}))
        await _notify(session, approver, "agent_delete_request", str(request.id),
                      f"{_name(current_user)} asks to delete {_label(to_request)} of {agent.name}"
                      + (" and the agent itself" if body.delete_agent else ""), "/approval")
    for v in now_rows:
        await _remove_version(session, agent, v, current_user, how)
    deleted = body.delete_agent and not to_request
    if deleted:
        await _delete_agent(session, agent, current_user, how)
    if agent.user_id and agent.user_id != current_user.id and (now_rows or deleted):
        await _notify(session, agent.user_id, "agent_deleted", f"{agent.id}:{datetime.now(timezone.utc).timestamp()}",
                      f"{_name(current_user)} deleted " + ("your agent " + agent.name if deleted
                                                          else f"{_label(now_rows)} of your agent {agent.name}"), "/")
    await session.commit()
    await _after_commit(agent, now_rows, deleted)
    return {"removed": [{"environment": v["environment"], "version": v["version"]} for v in now_rows],
            "agent_deleted": deleted, "after": after(rows, {v["deployment_id"] for v in now_rows}),
            "requested": {"id": str(request.id), "versions": [{"environment": "prod", "version": v["version"]}
                                                              for v in to_request],
                          "delete_agent": body.delete_agent, "approver_id": str(request.request_to)} if request else None}


async def undeletable(session, agent: Agent, actor: User) -> tuple[str, str] | None:
    """Why the plain delete routes (bulk, single, project) may not delete this agent: ("not_allowed", why) or
    ("deployed", why) -- deployed agents go through the Delete dialog, where versions are chosen. None: they may."""
    may = await rights(session, actor, agent)
    if not may.can_delete:
        return "not_allowed", f"{agent.name}: {may.reason}"
    deployed = await versions(session, agent.id)
    if deployed:
        return "deployed", (f"{agent.name} has deployed versions ({_label(deployed)}): use Delete on the agent to "
                            "choose what to remove.")
    return None


async def movable(session, user, agent_ids) -> list[str]:
    """Names of the agents this person may NOT move into a project: only their own, or ones in the department or
    organisation they administer (root: any)."""
    if normalize_role(getattr(user, "role", None)) == "root" or not agent_ids:
        return []
    agents = (await session.exec(select(Agent).where(Agent.id.in_(list(agent_ids))))).all()
    return [a.name for a in agents if a.user_id != user.id and not await administers(session, user, a)]


async def delete_undeployed(session, agent: Agent, actor: User) -> tuple[str, str] | None:
    """For the plain delete routes: delete the agent unless `undeletable` says why not (then nothing happens).
    The caller commits."""
    if refused := await undeletable(session, agent, actor):
        return refused
    await _delete_agent(session, agent, actor, "plain")
    if agent.user_id and agent.user_id != actor.id:
        await _notify(session, agent.user_id, "agent_deleted", f"{agent.id}:{datetime.now(timezone.utc).timestamp()}",
                      f"{_name(actor)} deleted your agent {agent.name}", "/")
    return None


# ----------------------------------------------------------------------------- Review & Approval
async def _reviewable(session, user, model=AgentDeletionRequest) -> list:
    """The requests of this kind addressed to this person, or in a department / organisation they administer."""
    from agentcore.services.auth.dept_admin import scopes_administered_by
    from agentcore.services.auth.scope_membership import scope_memberships

    rows = list((await session.exec(select(model).where(model.request_to == user.id))).all())
    depts = set(await scopes_administered_by(session, user.id))
    orgs = set((await scope_memberships(session, user.id))[0]) if normalize_role(user.role) == "super_admin" else set()
    if depts or orgs:
        seen = {r.id for r in rows}
        rows += [r for r in (await session.exec(select(model).where(
            (model.dept_id.in_(depts or [None])) | (model.org_id.in_(orgs or [None]))))).all()
            if r.id not in seen]
    return rows


async def approval_items(session, user) -> list:
    """Deletion requests as Review & Approval rows (entityType "agent_deletion")."""
    from agentcore.api.approvals import ApprovalAgent, SubmittedBy, _build_approver_info

    items = []
    for req in await _reviewable(session, user):
        requester, approver = await session.get(User, req.requested_by), await session.get(User, req.request_to) if req.request_to else None
        what = _label([{"environment": "prod", "version": v["version"]} for v in req.versions])
        items.append(ApprovalAgent(
            id=str(req.id), entityType="agent_deletion", title=f"Delete {what} of {req.agent_name}",
            status=req.status, submitted=req.created_at.isoformat(), version=what, environment="PROD",
            description=(f"Remove {what}" + (" and then delete the agent completely" if req.delete_agent else "")
                         + ". Each version's pod, API keys, triggers and conversations go with it."),
            submittedBy=SubmittedBy(name=_name(requester), email=getattr(requester, "email", None)),
            approver=_build_approver_info(approver), recentChanges=req.reason or "",
            adminComments=req.decision_comment))
    return items


async def decide(session, user, item_id: str, *, approve: bool, comment: str):
    """Approve/reject from Review & Approval. None when `item_id` is not a deletion request."""
    from agentcore.api.approvals import ApprovalResponse

    try:
        req = await session.get(AgentDeletionRequest, UUID(item_id))
    except ValueError:
        return None
    if req is None:
        return None
    if req.status != PENDING:
        raise HTTPException(status_code=409, detail=f"This request was already {req.status}.")
    agent = await _agent(session, req.agent_id)
    may = await rights(session, user, agent)
    if not may.prod_direct:
        raise HTTPException(status_code=403, detail="Only the agent's department admin or its organisation's super "
                                                    "admin can decide this request.")
    now = datetime.now(timezone.utc)
    req.status, req.decided_by, req.decided_at, req.decision_comment = (APPROVED if approve else REJECTED), user.id, now, comment or None
    session.add(req)
    removed, deleted = [], False
    if approve:
        current = {v["deployment_id"]: v for v in await versions(session, agent.id)}
        removed = [current[v["deployment_id"]] for v in req.versions if v["deployment_id"] in current]
        for v in removed:
            await _remove_version(session, agent, v, user, "approved")
        if req.delete_agent:
            for v in [v for v in current.values() if v not in removed]:   # anything deployed since the request
                await _remove_version(session, agent, v, user, "approved")
                removed.append(v)
            await _delete_agent(session, agent, user, "approved")
            deleted = True
    session.add(AgentAuditLog(agent_id=agent.id, agent_name=agent.name, actor_id=user.id, org_id=agent.org_id,
                              dept_id=agent.dept_id, environment="prod",
                              action="deletion_approved" if approve else "deletion_rejected",
                              details={"request_id": str(req.id), "comment": comment or None}))
    await _notify(session, req.requested_by, "agent_delete_result", str(req.id),
                  f"{_name(user)} {'approved' if approve else 'rejected'} deleting "
                  f"{_label([{'environment': 'prod', 'version': v['version']} for v in req.versions])} of {agent.name}",
                  "/approval")
    await session.commit()
    if approve:
        await _after_commit(agent, removed, deleted)
    return ApprovalResponse(success=True, agentId=str(agent.id), newStatus=req.status, timestamp=now.isoformat(),
                            approvedBy=_name(user),
                            message=f"Deletion {'approved: ' + _label(removed) + ' removed' if approve else 'rejected'}.")
