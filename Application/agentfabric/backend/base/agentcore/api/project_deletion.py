"""Deleting a project with every agent in it (docs/agent-product-deletion-plan.md, phase D3).

ALL OR NOTHING: the project goes with all its agents and all their deployed versions, or nothing happens. Deleting a
single agent or a single version stays in the agent's own dialog (D1).

WHO: the project's owner, the admin of its department, or the super admin of its organisation, with `delete_project`.
The same person must also be allowed to delete every agent in it under D1's rules, so nobody deletes a colleague's
agent by deleting the project around it. Never root. The Starter Project is never deleted.

PROD: anything in PROD needs the project's name typed in. If the caller may not delete some agent's PROD versions
directly (an owner), the whole deletion becomes one request in Review & Approval and nothing is deleted until a
department admin (else the organisation's super admin) approves it -- a project is never left half deleted.
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from uuid import UUID

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import update
from sqlmodel import select

from agentcore.api.agent_deletion import (Rights, _after_commit, _approver, _delete_agent, _label, _name, _notify,
                                          _remove_version, _reviewable, administers, rights, versions)
from agentcore.api.utils import CurrentActiveUser, DbSession
from agentcore.initial_setup.constants import STARTER_FOLDER_NAME
from agentcore.services.auth.permissions import get_permissions_for_role, normalize_role
from agentcore.services.database.models.agent.model import Agent
from agentcore.services.database.models.agent_deletion.model import (
    APPROVED, CANCELLED, PENDING, REJECTED, AgentAuditLog, ProjectDeletionRequest)
from agentcore.services.database.models.project.constants import DEFAULT_FOLDER_NAME
from agentcore.services.database.models.project.model import Project
from agentcore.services.database.models.user.model import User

router = APIRouter(prefix="/projects", tags=["Projects"])

PERMISSION = "delete_project"
PROTECTED = {DEFAULT_FOLDER_NAME, STARTER_FOLDER_NAME}


# ----------------------------------------------------------------------------- who may delete
async def project_rights(session, user, project: Project) -> Rights:
    if normalize_role(getattr(user, "role", None)) == "root":
        return Rights(False, False, None, "Root does not delete projects; the organisation's admins do.")
    if PERMISSION not in await get_permissions_for_role(user.role):
        return Rights(False, False, None, "Your role does not have the delete_project permission.")
    if admin := await administers(session, user, project):    # a project carries dept_id / org_id like an agent
        return Rights(True, True, admin)
    if user.id in (project.owner_user_id, project.user_id):
        return Rights(True, False, "owner")
    return Rights(False, False, None, "Only the project's owner, its department admin or its organisation's super "
                                      "admin can delete it.")


# ----------------------------------------------------------------------------- what is in it
async def _contents(session, user, project: Project) -> list[dict]:
    """Every agent in the project, with its deployed versions and whether this person may delete it."""
    out = []
    for agent in (await session.exec(select(Agent).where(Agent.project_id == project.id))).all():
        may = await rights(session, user, agent)
        owner = await session.get(User, agent.user_id) if agent.user_id else None
        out.append({"agent": agent, "id": str(agent.id), "name": agent.name,
                    "owner_name": _name(owner) if owner else None, "versions": await versions(session, agent.id),
                    "may_delete": may.can_delete, "prod_direct": may.prod_direct, "reason": may.reason})
    return out


def _blocked(items: list[dict]) -> list[str]:
    return [f"{i['name']}: {i['reason']}" for i in items if not i["may_delete"]]


def _prod(items: list[dict]) -> list[dict]:
    """The agents with something in PROD, as [{"id", "name", "versions": [{"deployment_id", "version"}]}]."""
    return [{"id": i["id"], "name": i["name"],
             "versions": [{"deployment_id": v["deployment_id"], "version": v["version"]}
                          for v in i["versions"] if v["environment"] == "prod"]}
            for i in items if any(v["environment"] == "prod" for v in i["versions"])]


def _needs_approval(items: list[dict]) -> bool:
    return any(not i["prod_direct"] for i in items if any(v["environment"] == "prod" for v in i["versions"]))


def _prod_label(prod: list[dict]) -> str:
    return "; ".join(f"{a['name']} " + _label([{"environment": "prod", "version": v["version"]} for v in a["versions"]])
                     for a in prod)


async def _project(session, project_id: UUID) -> Project:
    project = await session.get(Project, project_id)
    if project is None:
        raise HTTPException(status_code=404, detail="Project not found.")
    return project


async def _pending(session, project_id: UUID) -> ProjectDeletionRequest | None:
    return (await session.exec(select(ProjectDeletionRequest).where(
        ProjectDeletionRequest.project_id == project_id, ProjectDeletionRequest.status == PENDING))).first()


# ----------------------------------------------------------------------------- doing it
async def _delete_everything(session, project: Project, items: list[dict], actor: User, how: str,
                             keep_request: UUID | None = None) -> list[tuple[Agent, list[dict]]]:
    """Every version of every agent, every agent, then the project. The caller commits, then calls `_finish`."""
    done = []
    for i in items:
        for v in i["versions"]:
            await _remove_version(session, i["agent"], v, actor, how)
        await _delete_agent(session, i["agent"], actor, how)
        done.append((i["agent"], i["versions"]))
    # A request still waiting on this project has nothing left to decide.
    await session.execute(update(ProjectDeletionRequest).where(
        ProjectDeletionRequest.project_id == project.id, ProjectDeletionRequest.status == PENDING,
        ProjectDeletionRequest.id != keep_request).values(status=CANCELLED))
    session.add(AgentAuditLog(agent_id=None, agent_name=project.name, action="project_deleted", actor_id=actor.id,
                              org_id=project.org_id, dept_id=project.dept_id,
                              details={"project_id": str(project.id), "how": how, "agents": [i["name"] for i in items],
                                       "versions": sum(len(i["versions"]) for i in items)}))
    await session.delete(project)
    return done


async def _finish(project_id: UUID, done: list[tuple[Agent, list[dict]]]) -> None:
    """Outside the transaction: each removed version's GitOps entry (so its pod stops) and the search index."""
    from agentcore.services.semantic_search import delete_entity_embedding

    for agent, rows in done:
        await _after_commit(agent, rows, True)
    asyncio.create_task(delete_entity_embedding("projects", str(project_id)))


async def _coded_apps_in(session, project_id: UUID) -> list[str]:
    """Coded apps run in Azure and every app belongs to a project (coded apps plan 3.4): never deleted with it."""
    from agentcore.services.database.models.coded_app.model import CodedApp

    apps = (await session.exec(select(CodedApp.name).where(CodedApp.project_id == project_id))).all()
    return [f"This project has coded apps ({', '.join(sorted(apps))}). Move them to another project first."] if apps else []


# ----------------------------------------------------------------------------- API
def _view(project: Project, may: Rights, items: list[dict]) -> dict:
    return {"project": {"id": str(project.id), "name": project.name},
            "rights": {"can_delete": may.can_delete, "prod_direct": may.prod_direct, "acting_as": may.acting_as,
                       "reason": may.reason},
            "protected": project.name in PROTECTED,
            "agents": [{k: v for k, v in i.items() if k != "agent"} for i in items],
            "blocked": _blocked(items), "prod": _prod(items), "needs_approval": _needs_approval(items)}


@router.get("/{project_id}/deletion")
async def project_deletion_preview(project_id: UUID, session: DbSession, current_user: CurrentActiveUser):
    """What deleting this project involves, for the delete dialog."""
    project = await _project(session, project_id)
    may = await project_rights(session, current_user, project)
    if not may.can_delete:
        raise HTTPException(status_code=403, detail=may.reason)
    items = await _contents(session, current_user, project)
    out = _view(project, may, items)
    out["blocked"] += await _coded_apps_in(session, project.id)
    out["approver"] = None
    if out["needs_approval"]:
        approver_id = await _approver(session, project, current_user.id)
        out["approver"] = {"id": str(approver_id), "name": _name(await session.get(User, approver_id))} if approver_id else None
    pending = await _pending(session, project.id)
    out["pending_request"] = {"id": str(pending.id), "created_at": pending.created_at.isoformat()} if pending else None
    return out


class ProjectDeletionIn(BaseModel):
    confirm_name: str | None = None     # required when anything is in PROD
    reason: str | None = Field(default=None, max_length=2000)   # goes with an owner's request


@router.post("/{project_id}/deletion")
async def delete_project_completely(project_id: UUID, body: ProjectDeletionIn, session: DbSession,
                                    current_user: CurrentActiveUser):
    """Delete the project with every agent and version in it -- or, when an owner's agents have PROD versions, ask
    for approval and delete nothing yet."""
    project = await _project(session, project_id)
    may = await project_rights(session, current_user, project)
    if not may.can_delete:
        raise HTTPException(status_code=403, detail=may.reason)
    if project.name in PROTECTED:
        raise HTTPException(status_code=409, detail=f"The {project.name} can't be deleted.")
    if apps := await _coded_apps_in(session, project.id):
        raise HTTPException(status_code=409, detail=apps[0])
    items = await _contents(session, current_user, project)
    if blocked := _blocked(items):
        raise HTTPException(status_code=409, detail="These agents keep the project from being deleted. Ask their "
                                                    "owner or an admin, or move them out first. " + " ".join(blocked))
    prod = _prod(items)
    if prod and (body.confirm_name or "").strip() != project.name:
        raise HTTPException(status_code=400, detail=f"PROD is involved: type the project's name ({project.name}) "
                                                    "to confirm.")
    if _needs_approval(items):
        if await _pending(session, project.id):
            raise HTTPException(status_code=409, detail="A request to delete this project is already waiting for "
                                                        "approval.")
        approver = await _approver(session, project, current_user.id)
        if approver is None:
            raise HTTPException(status_code=409, detail="Nobody can approve deleting this project: its department "
                                                        "has no admin and its organisation no super admin.")
        request = ProjectDeletionRequest(
            project_id=project.id, project_name=project.name, org_id=project.org_id, dept_id=project.dept_id,
            requested_by=current_user.id, request_to=approver, reason=body.reason,
            agents=[{"id": i["id"], "name": i["name"]} for i in items], prod=prod)
        session.add(request)
        await session.flush()
        session.add(AgentAuditLog(agent_id=None, agent_name=project.name, action="project_deletion_requested",
                                  actor_id=current_user.id, org_id=project.org_id, dept_id=project.dept_id,
                                  environment="prod", details={"project_id": str(project.id),
                                                               "request_id": str(request.id), "prod": prod}))
        await _notify(session, approver, "project_delete_request", str(request.id),
                      f"{_name(current_user)} asks to delete the project {project.name} ({_prod_label(prod)})",
                      "/approval")
        await session.commit()
        return {"project_deleted": False, "agents_deleted": 0, "removed": [],
                "requested": {"id": str(request.id), "approver_id": str(approver)}}
    owner_id, name = project.owner_user_id or project.user_id, project.name
    done = await _delete_everything(session, project, items, current_user, "direct")
    if owner_id and owner_id != current_user.id:
        await _notify(session, owner_id, "project_deleted", f"{project_id}:{datetime.now(timezone.utc).timestamp()}",
                      f"{_name(current_user)} deleted your project {name}", "/")
    await session.commit()
    await _finish(project_id, done)
    return {"project_deleted": True, "agents_deleted": len(done),
            "removed": [{"agent": a.name, "environment": v["environment"], "version": v["version"]}
                        for a, rows in done for v in rows], "requested": None}


# ----------------------------------------------------------------------------- Review & Approval
async def approval_items(session, user) -> list:
    """Project deletion requests as Review & Approval rows. They use the "agent_deletion" card (a red "Delete
    request"), and `decide` below takes their approve/reject."""
    from agentcore.api.approvals import ApprovalAgent, SubmittedBy, _build_approver_info

    items = []
    for req in await _reviewable(session, user, ProjectDeletionRequest):
        requester = await session.get(User, req.requested_by)
        approver = await session.get(User, req.request_to) if req.request_to else None
        names = ", ".join(a["name"] for a in req.agents)
        count = f"{len(req.agents)} agent{'' if len(req.agents) == 1 else 's'}"
        items.append(ApprovalAgent(
            id=str(req.id), entityType="agent_deletion", title=f"Delete project {req.project_name}",
            status=req.status, submitted=req.created_at.isoformat(), version=count,
            environment="PROD",
            description=(f"Delete the project {req.project_name} with its {count} ({names}) and "
                         f"all their versions. In PROD: {_prod_label(req.prod)}. Each version's pod, API keys, "
                         "triggers and conversations go with it."),
            submittedBy=SubmittedBy(name=_name(requester), email=getattr(requester, "email", None)),
            approver=_build_approver_info(approver), recentChanges=req.reason or "",
            adminComments=req.decision_comment))
    return items


async def decide(session, user, item_id: str, *, approve: bool, comment: str):
    """Approve/reject from Review & Approval. None when `item_id` is not a project deletion request."""
    from agentcore.api.approvals import ApprovalResponse

    try:
        req = await session.get(ProjectDeletionRequest, UUID(item_id))
    except ValueError:
        return None
    if req is None:
        return None
    if req.status != PENDING:
        raise HTTPException(status_code=409, detail=f"This request was already {req.status}.")
    if req.requested_by == user.id:
        raise HTTPException(status_code=403, detail="You asked for this deletion; a second person decides it.")
    project = await session.get(Project, req.project_id) if req.project_id else None
    now = datetime.now(timezone.utc)
    if project is None:     # deleted some other way since
        req.status, req.decided_by, req.decided_at = CANCELLED, user.id, now
        session.add(req)
        await session.commit()
        raise HTTPException(status_code=409, detail="That project no longer exists; the request was closed.")
    may = await project_rights(session, user, project)
    if not may.prod_direct:
        raise HTTPException(status_code=403, detail="Only the project's department admin or its organisation's "
                                                    "super admin can decide this request.")
    items = await _contents(session, user, project)
    if approve and (blocked := await _coded_apps_in(session, project.id) + _blocked(items) + [f"{i['name']}: you cannot delete its PROD versions."
                                                  for i in items if i["may_delete"] and not i["prod_direct"]
                                                  and any(v["environment"] == "prod" for v in i["versions"])]):
        raise HTTPException(status_code=409, detail="You cannot delete everything in this project: " + " ".join(blocked))
    req.status, req.decided_by, req.decided_at, req.decision_comment = (
        (APPROVED if approve else REJECTED), user.id, now, comment or None)
    session.add(req)
    await session.flush()   # the decision is written before the project (and the request's link to it) goes
    session.add(AgentAuditLog(agent_id=None, agent_name=project.name, actor_id=user.id, org_id=project.org_id,
                              dept_id=project.dept_id, environment="prod",
                              action="project_deletion_approved" if approve else "project_deletion_rejected",
                              details={"project_id": str(project.id), "request_id": str(req.id),
                                       "comment": comment or None}))
    name, project_id, done = project.name, project.id, []
    if approve:
        done = await _delete_everything(session, project, items, user, "approved", keep_request=req.id)
    await _notify(session, req.requested_by, "project_delete_result", str(req.id),
                  f"{_name(user)} {'approved' if approve else 'rejected'} deleting the project {name}", "/approval")
    await session.commit()
    if approve:
        await _finish(project_id, done)
    return ApprovalResponse(success=True, agentId=str(project_id), newStatus=req.status, timestamp=now.isoformat(),
                            approvedBy=_name(user),
                            message=(f"Project {name} deleted with {len(done)} agent{'' if len(done) == 1 else 's'}."
                                     if approve
                                     else "Deletion rejected."))
