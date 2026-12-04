"""Deleting a user from Agent Fabric (docs/agent-product-deletion-plan.md, phase U1).

A person's work is never lost just because the person goes. The admin chooses, for each removal:
  * GIVE IT TO A NEW OWNER -- one per department, from the people who can own agents there (a developer or department
    admin of that department, or a super admin). PROD agents keep running; only the owner changes.
  * DELETE IT WITH THE USER -- their agents (every version) and projects the D1/D3 way, and their PRIVATE catalogue
    items through each catalogue's own delete. Anything other people use -- a shared catalogue item, a project holding
    a colleague's agent, models, datasets -- is kept and goes to the acting admin.
Then, either way: approvals waiting on them go to the department's admin (else the organisation's super admin), their
own pending deletion requests are cancelled, triggers / API keys / Teams apps they set up move to the agent's owner,
org settings (tags, cost limits) move to the acting admin, and the user row stays as a tombstone -- history (who
deployed, approved, reviewed) still points at it -- renamed so the email can be used again. Last, the control plane
takes away their Agent Fabric roles, and switches the person off when they hold none in any product.

WHO: root; a super admin, for anyone in their organisation but another super admin; a department admin, for people
whose every department is one they administer. Never yourself, never root, never the organisation's last super admin.

DEACTIVATING is the same hand-over (or delete) of their work, without the rest of leaving: their roles stay, their row
stays as it is, switched off, and the control plane suspends them so no product lets them in. ACTIVATING switches a
deactivated or removed person back on; a removed one gets back the roles the removal took. Their work stays with its
new owner. Who: root; a super admin, for anyone but a super admin; a department admin, for a developer or consumer
whose departments are all theirs.
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import datetime, timezone
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from loguru import logger
from pydantic import BaseModel
from sqlalchemy import func, text
from sqlmodel import select

from agentcore.api.agent_deletion import _after_commit, _delete_agent, _remove_version, versions
from agentcore.api.project_deletion import PROTECTED, _delete_everything
from agentcore.api.utils import DbSession
from agentcore.services.auth.decorators import PermissionChecker
from agentcore.services.auth.permissions import normalize_role
from agentcore.services.database.models.agent.model import Agent
from agentcore.services.database.models.agent_deletion.model import AgentAuditLog
from agentcore.services.database.models.project.model import Project
from agentcore.services.database.models.user.model import User

router = APIRouter(prefix="/users", tags=["users"])

OWNING_ROLES = ("developer", "department_admin")      # plus the organisation's super admins
ORG = "org"                                           # the group of things that belong to no department


@dataclass(frozen=True)
class Kind:
    key: str
    label: str
    table: str
    owner: str               # the owner column
    name: str
    private: str = "false"   # SQL: true for a row nobody else can see -- deleted with the user
    route: bool = False      # deleted through the catalogue's own route (external services), after the commit


_UNSHARED = "lower(visibility::text) = 'private' AND (shared_user_ids IS NULL OR shared_user_ids::text IN ('null', '[]'))"
KINDS = (
    Kind("agents", "agents", "agentcore_agent", "user_id", "name"),
    Kind("projects", "projects", "agentcore_project", "user_id", "name"),
    Kind("mcp_servers", "MCP servers", "agentcore_mcp_registry", "created_by_id", "server_name", _UNSHARED, True),
    Kind("connectors", "connectors", "agentcore_connector_catalogue", "created_by", "name", _UNSHARED, True),
    Kind("knowledge_bases", "knowledge bases", "agentcore_knowledge_base", "created_by", "name",
         "lower(visibility::text) = 'private'", True),
    Kind("guardrails", "guardrails", "agentcore_guardrail_catalogue", "created_by", "name", _UNSHARED, True),
    Kind("models", "models", "platform_model_registry", "created_by_id", "COALESCE(display_name, model_name)"),
    Kind("vector_dbs", "vector databases", "agentcore_vector_db_catalogue", "created_by", "name"),
    Kind("datasets", "datasets", "agentcore_dataset", "user_id", "name"),
    # Coded apps run in Azure: always handed over, never deleted with the person (kept, as models are).
    Kind("coded_apps", "coded apps", "agentcore_coded_app", "created_by", "name"),
)
# Soft-deleted agents and projects count too: they are still theirs, and still hold a project's rows down.
_OWNS = {"agentcore_project": "(t.user_id = :t OR t.owner_user_id = :t)"}

# Approvals that wait on one person: (table, what "still waiting" means, may request_to be NULL).
_WAITING = (
    ("agentcore_approval_request", "decision IS NULL", False),
    ("agentcore_mcp_approval_request", "decision IS NULL", False),
    ("agentcore_model_approval_request", "decision IS NULL", False),
    ("agentcore_mcp_registry", "approval_status = 'pending'", True),
    ("platform_model_registry", "approval_status = 'pending'", True),
    ("agentcore_agent_deletion_request", "status = 'pending'", True),
    ("agentcore_project_deletion_request", "status = 'pending'", True),
)


# ----------------------------------------------------------------------------- who and what
async def _person_name(session, user: User) -> str:
    if (user.display_name or "").strip():
        return user.display_name.strip()
    if user.platform_person_id:
        got = (await session.execute(text("SELECT display_name FROM platform_persons WHERE id = :p"),
                                     {"p": user.platform_person_id})).scalar()
        if got:
            return got
    return user.username


async def _org_of(session, user: User) -> UUID | None:
    from agentcore.api.users import ACTIVE_ORG_STATUSES

    # A live membership first; else the last one they held -- someone whose roles were all revoked is still
    # somebody's to clean up.
    return (await session.execute(text("""
        SELECT org_id FROM agentcore_user_organization_membership WHERE user_id = :u
         ORDER BY status = ANY(:s) DESC LIMIT 1"""), {"u": user.id, "s": list(ACTIVE_ORG_STATUSES)})).scalar()


async def _departments_of(session, user: User) -> set[UUID]:
    return set((await session.execute(text(
        "SELECT department_id FROM agentcore_user_department_membership WHERE user_id = :u AND status = 'active'"),
        {"u": user.id})).scalars().all())


async def _authorise(session, actor: User, target: User, org_id: UUID | None) -> None:
    """Raise unless `actor` may remove `target` (module docstring, WHO)."""
    from agentcore.api.users import ACTIVE_ORG_STATUSES
    from agentcore.services.auth.dept_admin import scopes_administered_by

    a, t = normalize_role(actor.role), normalize_role(target.role)
    if actor.id == target.id:
        raise HTTPException(status_code=400, detail="You can't delete your own account.")
    if t == "root":
        raise HTTPException(status_code=403, detail="Root users cannot be deleted.")
    if t == "super_admin":
        if a != "root":
            raise HTTPException(status_code=403, detail="Only root can delete a super admin.")
        others = (await session.execute(text("""
            SELECT count(*) FROM agentcore_user_organization_membership m JOIN agentcore_user u ON u.id = m.user_id
             WHERE m.org_id = :o AND m.status = ANY(:s) AND u.id <> :t AND u.deleted_at IS NULL
               AND lower(u.role) = 'super_admin'"""), {"o": org_id, "s": list(ACTIVE_ORG_STATUSES), "t": target.id})).scalar()
        if not others:
            raise HTTPException(status_code=409, detail="This is the organisation's last super admin. Make someone "
                                                        "else super admin first.")
        return
    if a == "root":
        return
    if a == "super_admin":
        mine = set((await session.execute(text(
            "SELECT org_id FROM agentcore_user_organization_membership WHERE user_id = :u AND status = ANY(:s)"),
            {"u": actor.id, "s": list(ACTIVE_ORG_STATUSES)})).scalars().all())
        if org_id in mine:
            return
    if a == "department_admin":
        theirs = await _departments_of(session, target)
        if theirs and theirs <= set(await scopes_administered_by(session, actor.id)):
            return
        raise HTTPException(status_code=403, detail="A department admin can delete only people whose departments "
                                                    "they all administer.")
    raise HTTPException(status_code=403, detail="Only an admin can delete users.")


async def _candidates(session, target: User, dept_id: UUID | None, org_id: UUID | None) -> list[dict]:
    """Who can own this group's work: a developer or department admin of the department, or a super admin."""
    from agentcore.api.users import ACTIVE_ORG_STATUSES

    rows = (await session.execute(text("""
        SELECT u.id, COALESCE(NULLIF(trim(u.display_name), ''), pe.display_name, u.username) AS name, lower(u.role) AS role
          FROM agentcore_user u LEFT JOIN platform_persons pe ON pe.id = u.platform_person_id
         WHERE u.deleted_at IS NULL AND u.is_active AND u.id <> :t
           AND ((CAST(:d AS uuid) IS NOT NULL AND lower(u.role) = ANY(:roles) AND EXISTS (
                    SELECT 1 FROM agentcore_user_department_membership m
                     WHERE m.user_id = u.id AND m.department_id = :d AND m.status = 'active'))
             OR (lower(u.role) = 'super_admin' AND EXISTS (
                    SELECT 1 FROM agentcore_user_organization_membership o
                     WHERE o.user_id = u.id AND o.org_id = :o AND o.status = ANY(:s))))
         ORDER BY lower(u.role) = 'department_admin' DESC, 2"""),
        {"t": target.id, "d": dept_id, "o": org_id, "roles": list(OWNING_ROLES), "s": list(ACTIVE_ORG_STATUSES)})).all()
    return [{"id": str(r.id), "name": r.name, "role": r.role} for r in rows]


async def _default_owner(session, actor: User, target: User, dept_id: UUID | None, org_id, candidates) -> str | None:
    """The department's admin, else the person deleting, else any super admin -- whoever of those can own it."""
    from agentcore.services.auth import dept_admin
    from agentcore.services.database.models.department.model import Department

    ids = [c["id"] for c in candidates]
    if dept_id and (dept := await session.get(Department, dept_id)):
        admin = await dept_admin.resolve(dept)
        if admin and str(admin) in ids:
            return str(admin)
    if str(actor.id) in ids:
        return str(actor.id)
    return next((c["id"] for c in candidates if c["role"] == "super_admin"), None)


async def _owned(session, target: User) -> list[dict]:
    """Everything the person owns, one row per item: kind, id, name, department, and what deleting would do."""
    out = []
    for k in KINDS:
        rows = (await session.execute(text(f"""
            SELECT t.id, {k.name} AS name, t.dept_id, ({k.private}) AS private FROM {k.table} t
             WHERE {_OWNS.get(k.table, f't.{k.owner} = :t')} ORDER BY 2"""), {"t": target.id})).all()
        out += [{"kind": k.key, "id": str(r.id), "name": r.name, "dept_id": str(r.dept_id) if r.dept_id else None,
                 "private": bool(r.private)} for r in rows]
    agents = [UUID(i["id"]) for i in out if i["kind"] == "agents"]
    live = {}
    if agents:
        live = {str(r.id): r for r in (await session.execute(text("""
            SELECT a.id,
                   EXISTS (SELECT 1 FROM agentcore_agent_deployment_uat d WHERE d.agent_id = a.id
                            AND d.status::text = 'PUBLISHED') AS uat,
                   EXISTS (SELECT 1 FROM agentcore_agent_deployment_prod d WHERE d.agent_id = a.id
                            AND d.status::text = 'PUBLISHED') AS prod,
                   (SELECT count(*) FROM agentcore_trigger_config c WHERE c.agent_id = a.id) AS triggers
              FROM agentcore_agent a WHERE a.id = ANY(:ids)"""), {"ids": agents})).all()}
    shared_projects = set((await session.execute(text("""
        SELECT DISTINCT p.id FROM agentcore_project p JOIN agentcore_agent a ON a.project_id = p.id
         WHERE (p.user_id = :t OR p.owner_user_id = :t) AND a.user_id IS DISTINCT FROM :t"""),
        {"t": target.id})).scalars().all())
    # A coded app keeps its project from being deleted (its foreign key), whoever owns the app.
    projects = [UUID(i["id"]) for i in out if i["kind"] == "projects"]
    apps_in = {str(r.project_id): list(r.names) for r in (await session.execute(text("""
        SELECT project_id, array_agg(name ORDER BY name) AS names FROM agentcore_coded_app
         WHERE project_id = ANY(:ids) GROUP BY project_id"""), {"ids": projects})).all()} if projects else {}
    for i in out:
        if i["kind"] == "agents":
            r = live.get(i["id"])
            i.update(uat=bool(r and r.uat), prod=bool(r and r.prod), triggers=int(r.triggers) if r else 0,
                     on_delete="delete")
        elif i["kind"] == "projects":
            i["on_delete"] = "keep" if UUID(i["id"]) in shared_projects else "delete"
            i["coded_apps"] = apps_in.get(i["id"], [])
        else:
            kind = next(k for k in KINDS if k.key == i["kind"])
            i["on_delete"] = "delete" if kind.route and i["private"] else "keep"
    return out


async def _target(session, user_id: UUID) -> User:
    """By Agent Fabric id -- or by platform principal id, which is all Helix's delete dialog knows."""
    user = (await session.exec(select(User).where(User.id == user_id, User.deleted_at.is_(None)))).first()
    if user is None:
        found = (await session.execute(text("""
            SELECT u.id FROM agentcore_user u JOIN platform_principals p ON p.person_id = u.platform_person_id
             WHERE p.id = :p AND u.deleted_at IS NULL"""), {"p": user_id})).scalar()
        user = await session.get(User, found) if found else None
    if user is None:
        raise HTTPException(status_code=404, detail="User not found.")
    return user


async def _principal(session, user: User, org_id) -> UUID | None:
    if not (user.platform_person_id and org_id):
        return None
    return (await session.execute(text(
        "SELECT id FROM platform_principals WHERE person_id = :p AND org_id = :o AND type = 'human'"),
        {"p": user.platform_person_id, "o": org_id})).scalar()


async def preview(session, actor: User, target: User) -> dict:
    org_id = await _org_of(session, target)
    await _authorise(session, actor, target, org_id)
    items = await _owned(session, target)
    if normalize_role(actor.role) == "department_admin":
        # Their work can sit outside their departments (they moved, or an admin placed it): that part is not ours.
        from agentcore.services.auth.dept_admin import scopes_administered_by

        admin_of = {str(d) for d in await scopes_administered_by(session, actor.id)}
        if any((i["dept_id"] or ORG) not in admin_of for i in items):
            raise HTTPException(status_code=403, detail="Some of their work is in departments you don't administer. "
                                                        "A super admin can delete them.")
    principal = await _principal(session, target, org_id)
    apps = set((await session.execute(text("""
        SELECT r.app FROM platform_role_bindings b JOIN platform_roles r ON r.id = b.role_id
         WHERE b.subject_id = :p AND b.revoked_at IS NULL"""), {"p": principal})).scalars().all()) if principal else set()
    names = {str(r.id): r.name for r in (await session.execute(text(
        "SELECT id, name FROM platform_org_units WHERE id = ANY(:ids)"),
        {"ids": [UUID(i["dept_id"]) for i in items if i["dept_id"]]})).all()}
    groups = []
    for key in sorted({i["dept_id"] or ORG for i in items}, key=lambda k: (k == ORG, names.get(k, ""))):
        dept = None if key == ORG else UUID(key)
        cands = await _candidates(session, target, dept, org_id)
        groups.append({"key": key, "name": names.get(key, "Organisation-wide"),
                       "items": [i for i in items if (i["dept_id"] or ORG) == key], "candidates": cands,
                       "default_owner": await _default_owner(session, actor, target, dept, org_id, cands)})
    counts = (await session.execute(text("""
        SELECT (SELECT count(*) FROM agentcore_trigger_config WHERE created_by = :t) AS triggers,
               (SELECT count(*) FROM agentcore_agent_api_key WHERE created_by = :t) AS api_keys,
               (SELECT count(*) FROM agentcore_teams_app WHERE published_by = :t) AS teams_apps,
               (SELECT count(*) FROM agentcore_trigger_config WHERE created_by = :t AND trigger_type = 'email_monitor')
                   AS email_triggers,
               (SELECT count(*) FROM agentcore_tag WHERE created_by = :t) AS tags,
               (SELECT count(*) FROM agentcore_cost_limit WHERE created_by = :t) AS cost_limits"""),
        {"t": target.id})).mappings().one()
    waiting = 0
    for table, pending, _ in _WAITING:
        waiting += (await session.execute(text(
            f"SELECT count(*) FROM {table} WHERE request_to = :t AND {pending}"), {"t": target.id})).scalar()
    return {"user": {"id": str(target.id), "name": await _person_name(session, target), "email": target.email,
                     "username": target.username, "role": normalize_role(target.role),
                     "principal_id": str(principal) if principal else None, "org_id": str(org_id) if org_id else None},
            # In Agent Fabric by having an account here -- roles or not (someone whose roles were revoked is still
            # somebody to clean up); in Helix by holding a role there (Helix's own dialog also counts what they own).
            "in_products": {"agentcore": True, "helix": "helix" in apps},
            "groups": groups, "running": dict(counts), "waiting_on_them": waiting,
            "has_prod": any(i.get("prod") for i in items)}


# ----------------------------------------------------------------------------- doing it
async def _approver(session, dept_id, org_id, target: User, cache: dict) -> UUID | None:
    from agentcore.services.auth import dept_admin
    from agentcore.services.auth.super_admin import resolve_super_admin_user_id
    from agentcore.services.database.models.department.model import Department

    if (dept_id, org_id) not in cache:
        found = None
        if dept_id and (dept := await session.get(Department, dept_id)):
            found = await dept_admin.resolve(dept)
        if not found or found == target.id:
            found = await resolve_super_admin_user_id(session, org_id, exclude_user_id=target.id)
        cache[(dept_id, org_id)] = found
    return cache[(dept_id, org_id)]


async def _hand_over(session, target: User, dept_id: UUID | None, owner: UUID, kinds=None) -> int:
    """Every item of `kinds` the person owns in one department (None: the organisation-wide ones) becomes `owner`'s."""
    moved = 0
    for k in KINDS:
        if kinds is not None and k.key not in kinds:
            continue
        where = "t.dept_id IS NOT DISTINCT FROM :d"
        if k.table == "agentcore_project":
            moved += (await session.execute(text(f"""
                UPDATE agentcore_project t SET user_id = CASE WHEN t.user_id = :t THEN :n ELSE t.user_id END,
                       owner_user_id = CASE WHEN t.owner_user_id = :t THEN :n ELSE t.owner_user_id END,
                       -- the new owner has a Starter Project of their own; this one becomes an ordinary project
                       name = CASE WHEN t.name = ANY(:protected) THEN t.name || ' (from ' || :from || ')' ELSE t.name END
                 WHERE (t.user_id = :t OR t.owner_user_id = :t) AND {where}"""),
                {"t": target.id, "n": owner, "d": dept_id, "protected": sorted(PROTECTED),
                 "from": await _person_name(session, target)})).rowcount
        else:
            moved += (await session.execute(text(
                f"UPDATE {k.table} t SET {k.owner} = :n WHERE t.{k.owner} = :t AND {where}"),
                {"t": target.id, "n": owner, "d": dept_id})).rowcount
    return moved


async def _delete_agents(session, actor: User, agent_ids: list[UUID]) -> list[tuple[Agent, list[dict]]]:
    done = []
    for agent_id in agent_ids:
        agent = await session.get(Agent, agent_id)
        rows = await versions(session, agent.id)
        for v in rows:
            await _remove_version(session, agent, v, actor, "user_removed")
        await _delete_agent(session, agent, actor, "user_removed")
        done.append((agent, rows))
    return done


async def _remove_in_control_plane(org_id, principal: UUID | None, actor: User, action: str = ":remove") -> dict:
    """`:remove` takes away their Agent Fabric roles (the control plane switches them off when none are left
    anywhere); `:suspend` deactivates them, roles kept; `:activate` switches them back on."""
    if principal is None:
        return {"deprovisioned": False, "roles_left": 0}
    base = (os.environ.get("PLATFORM_BASE_URL") or os.environ.get("AGENTCORE_PLATFORM_BASE_URL") or "").rstrip("/")
    key = (os.getenv("PLATFORM_SERVICE_KEY") or os.getenv("AGENTCORE_PLATFORM_SERVICE_KEY") or "").strip()
    if not base:
        raise HTTPException(status_code=503, detail="The platform is not configured (PLATFORM_BASE_URL), so the "
                                                    "user's access could not be removed. Nothing was changed.")
    import httpx

    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            r = await client.post(f"{base}/platform/v1/orgs/{org_id}/principals/{principal}{action}",
                                  headers={"X-Service-Key": key, "X-Platform-Contract-Version": "1"},
                                  json={"apps": ["agentcore"], "acting_person_id": str(actor.platform_person_id)
                                        if actor.platform_person_id else None})
            r.raise_for_status()
            return r.json()
    except Exception as exc:  # noqa: BLE001 -- refuse the whole removal rather than leave their roles working
        logger.exception("control plane {} of principal {} failed", action, principal)
        raise HTTPException(status_code=502, detail="The platform could not change the user's access, so nothing "
                                                    f"was changed. Try again. ({exc})") from exc


async def _delete_privately_held(session, actor: User, items: list[dict]) -> list[str]:
    """After the commit: the catalogue items nobody else can see, through each catalogue's own delete (they clean up
    external services and storage). One that refuses stays with the person it was handed to. Returns the failures."""
    from agentcore.api import (connector_catalogue, guardrails_catalogue, knowledge_bases, mcp_registry,
                               model_registry, vector_db_catalogue)
    from agentcore.services.deps import get_storage_service

    failed = []
    for i in items:
        try:
            if i["kind"] == "mcp_servers":
                await mcp_registry.delete_mcp_server(server_id=UUID(i["id"]), session=session, current_user=actor)
            elif i["kind"] == "connectors":
                await connector_catalogue.delete_connector(connector_id=UUID(i["id"]), current_user=actor,
                                                           session=session)
            elif i["kind"] == "knowledge_bases":
                await knowledge_bases.delete_knowledge_base(kb_id=UUID(i["id"]), current_user=actor, session=session,
                                                            storage_service=get_storage_service())
            elif i["kind"] == "guardrails":
                await guardrails_catalogue.delete_guardrail_catalogue(guardrail_id=UUID(i["id"]), current_user=actor,
                                                                      session=session)
            elif i["kind"] == "models":
                await model_registry.delete_registry_model(model_id=UUID(i["id"]), session=session, current_user=actor)
            elif i["kind"] == "vector_dbs":
                await vector_db_catalogue.delete_vector_db_catalogue(vector_db_id=UUID(i["id"]), current_user=actor,
                                                                     session=session)
        except Exception as exc:  # noqa: BLE001
            await session.rollback()
            failed.append(f"{i['name']}: {getattr(exc, 'detail', None) or exc}")
    return failed


class RemovalIn(BaseModel):
    mode: str                                 # "handover" | "delete"
    owners: dict[str, UUID] = {}              # group key (a department id, or "org") -> the new owner
    confirm: str | None = None                # the user's email or username, when deleting anything in PROD


async def remove(session, actor: User, target: User, body: RemovalIn, *, deactivate: bool = False) -> dict:
    if body.mode not in ("handover", "delete"):
        raise HTTPException(status_code=422, detail="mode must be 'handover' or 'delete'.")
    view = await preview(session, actor, target)
    org_id = UUID(view["user"]["org_id"]) if view["user"]["org_id"] else None
    deleting = body.mode == "delete"
    if deleting and view["has_prod"] and (body.confirm or "").strip().lower() not in {
            (target.email or "").lower(), (target.username or "").lower()}:
        raise HTTPException(status_code=422, detail="Type the user's email to delete their agents in PROD.")
    if deleting and (held := [f"{i['name']} ({', '.join(i['coded_apps'])})" for g in view["groups"] for i in g["items"]
                              if i["kind"] == "projects" and i["on_delete"] == "delete" and i.get("coded_apps")]):
        raise HTTPException(status_code=409, detail="These projects hold coded apps, so they can't be deleted. Move "
                                                    "the apps to another project first, or hand the work over: "
                                                    + "; ".join(held))

    owners: dict[str, UUID] = {}
    for g in view["groups"]:
        allowed = {c["id"] for c in g["candidates"]}
        if deleting:   # what is kept goes to the person deleting, when they can own it there
            pick = str(actor.id) if str(actor.id) in allowed else g["default_owner"]
        else:
            pick = str(body.owners.get(g["key"]) or "") or g["default_owner"]
        needed = not deleting or any(i["on_delete"] == "keep" for i in g["items"])
        if needed and (not pick or pick not in allowed):
            raise HTTPException(status_code=422, detail=f"Choose who gets the work in {g['name']}: someone who can "
                                                        "own it there.")
        if pick:
            owners[g["key"]] = UUID(pick)

    deleted_agents, deleted_projects, later = [], [], []
    for g in view["groups"]:
        dept = None if g["key"] == ORG else UUID(g["key"])
        owner = owners.get(g["key"])
        if deleting:
            gone = [UUID(i["id"]) for i in g["items"] if i["kind"] == "agents"]
            deleted_agents += await _delete_agents(session, actor, gone)
            for i in g["items"]:
                if i["kind"] == "projects" and i["on_delete"] == "delete":
                    project = await session.get(Project, UUID(i["id"]))
                    await _delete_everything(session, project, [], actor, "user_removed")
                    deleted_projects.append(project.id)
            later += [i for i in g["items"] if i["on_delete"] == "delete" and i["kind"] not in ("agents", "projects")]
        if owner:
            await _hand_over(session, target, dept, owner)
            for agent_id in [UUID(i["id"]) for i in g["items"] if i["kind"] == "agents" and not deleting]:
                session.add(AgentAuditLog(agent_id=agent_id, agent_name=next(i["name"] for i in g["items"]
                                                                             if i["id"] == str(agent_id)),
                                          action="owner_changed", actor_id=actor.id, org_id=org_id, dept_id=dept,
                                          details={"from": str(target.id), "to": str(owner), "how": "user_removed"}))
            await _tell_new_owner(session, owner, target, g, deleting, "deactivated" if deactivate else "deleted")

    keeper = owners.get(ORG) or next(iter(owners.values()), None) or actor.id
    if normalize_role(actor.role) != "root":
        keeper = actor.id
    await _settle_the_rest(session, actor, target, org_id, keeper, "deactivated" if deactivate else "deleted")
    if deactivate:   # kept as it is, switched off: Activate gives it back
        target.is_active = False
        session.add(target)
    else:
        await _tombstone(session, target)
    cp = await _remove_in_control_plane(org_id, UUID(view["user"]["principal_id"]) if view["user"]["principal_id"]
                                        else None, actor, ":suspend" if deactivate else ":remove")
    await session.commit()

    for agent, rows in deleted_agents:
        await _after_commit(agent, rows, True)
    failed = await _delete_privately_held(session, actor, later) if later else []
    from agentcore.services.auth.invalidation import clear_user_caches

    await clear_user_caches(target.id)
    count = lambda kind: sum(1 for g in view["groups"] for i in g["items"] if i["kind"] == kind)  # noqa: E731
    return {"mode": body.mode, "deleted": {"agents": len(deleted_agents), "projects": len(deleted_projects),
                                           "catalogue_items": len(later) - len(failed)} if deleting else {},
            "handed_over": {} if deleting else {k.key: count(k.key) for k in KINDS if count(k.key)},
            "not_deleted": failed, "roles_left": cp.get("roles_left", 0), "deactivated": deactivate,
            "signed_out_everywhere": bool(cp.get("deprovisioned") or cp.get("suspended"))}


async def _tell_new_owner(session, owner: UUID, target: User, group: dict, deleting: bool,
                          word: str = "deleted") -> None:
    from agentcore.services.approval_notifications import upsert_approval_notification

    kept = [i for i in group["items"] if not deleting or i["on_delete"] == "keep"]
    if not kept:
        return
    what = ", ".join(f"{sum(1 for i in kept if i['kind'] == k.key)} {k.label}" for k in KINDS
                     if any(i["kind"] == k.key for i in kept))
    await upsert_approval_notification(
        session, recipient_user_id=owner, entity_type="user_handover",
        entity_id=f"{target.id.hex}:{group['key'].replace('-', '')[:20]}",   # the column holds 64
        title=f"{await _person_name(session, target)} was {word}; you now own {what} in {group['name']}."[:250])


async def _settle_the_rest(session, actor: User, target: User, org_id, keeper: UUID, word: str = "deleted") -> None:
    """What hangs off the person rather than off one item."""
    t = {"t": target.id, "k": keeper}
    # Set up by them, on someone's agent: follows the agent's owner (after the hand-over), else the keeper.
    for table, col in (("agentcore_trigger_config", "created_by"), ("agentcore_agent_api_key", "created_by"),
                       ("agentcore_teams_app", "published_by")):
        await session.execute(text(f"""
            UPDATE {table} x SET {col} = COALESCE(NULLIF(a.user_id, :t), :k)
              FROM agentcore_agent a WHERE a.id = x.agent_id AND x.{col} = :t"""), t)
    # Organisation settings and evaluators: to the person deleting.
    for table, col in (("agentcore_tag", "created_by"), ("agentcore_cost_limit", "created_by"),
                       ("agentcore_evaluator", "user_id")):
        await session.execute(text(f"UPDATE {table} SET {col} = :k WHERE {col} = :t"), t)
    # Waiting on them: to their department's admin, else the organisation's super admin.
    cache: dict = {}
    for table, pending, nullable in _WAITING:
        for row in (await session.execute(text(
                f"SELECT id, dept_id, org_id FROM {table} WHERE request_to = :t AND {pending}"), t)).all():
            to = await _approver(session, row.dept_id, row.org_id or org_id, target, cache)
            if to or nullable:
                await session.execute(text(f"UPDATE {table} SET request_to = :a WHERE id = :id"),
                                      {"a": to, "id": row.id})
    await session.execute(text("""
        UPDATE agentcore_hitl_request h SET assigned_to = COALESCE(NULLIF(a.user_id, :t), :k)
          FROM agentcore_agent a WHERE a.id = h.agent_id AND h.assigned_to = :t AND h.status = 'pending'"""), t)
    # Their own deletion requests have nobody left to ask for them.
    for table in ("agentcore_agent_deletion_request", "agentcore_project_deletion_request"):
        await session.execute(text(f"""
            UPDATE {table} SET status = 'cancelled', decided_at = now(),
                   decision_comment = 'Cancelled: the person who asked was {word}.'
             WHERE requested_by = :t AND status = 'pending'"""), t)
    # Theirs alone.
    await session.execute(text("""
        WITH l AS (DELETE FROM agentcore_agent_edit_lock WHERE locked_by = :t),
             r AS (DELETE FROM agentcore_agent_publish_recipient WHERE recipient_user_id = :t)
        DELETE FROM agentcore_password_reset_token WHERE user_id = :t"""), t)


async def _tombstone(session, target: User) -> None:
    """Kept, because history points at it; renamed, so the email and sign-in can be used by a new account later."""
    target.display_name = await _person_name(session, target)
    target.deleted_at = datetime.now(timezone.utc)
    target.is_active = False
    target.username = f"{target.username}#deleted-{target.id.hex[:8]}"
    target.email = None
    target.entra_object_id = None
    session.add(target)


# ----------------------------------------------------------------------------- API
@router.get("/{user_id}/removal")
async def removal_preview(user_id: UUID, session: DbSession,
                          current_user: User = Depends(PermissionChecker(["view_admin_page"]))) -> dict:
    return await preview(session, current_user, await _target(session, user_id))


@router.post("/{user_id}/removal")
async def remove_user(user_id: UUID, body: RemovalIn, session: DbSession,
                      current_user: User = Depends(PermissionChecker(["view_admin_page"]))) -> dict:
    return await remove(session, current_user, await _target(session, user_id), body)


@router.delete("/{user_id}")
async def delete_user(user_id: UUID, session: DbSession,
                      current_user: User = Depends(PermissionChecker(["view_admin_page"]))) -> dict:
    """The old one-click delete, kept for callers that still use it: hands everything to the default owners."""
    out = await remove(session, current_user, await _target(session, user_id), RemovalIn(mode="handover"))
    return {"detail": "User deleted; their work was handed over.", **out}


# ----------------------------------------------------------------------------- deactivate and activate
PLAIN_ROLES = ("developer", "consumer")


async def _actor_orgs(session, actor: User) -> set[UUID]:
    from agentcore.api.users import ACTIVE_ORG_STATUSES

    return set((await session.execute(text(
        "SELECT org_id FROM agentcore_user_organization_membership WHERE user_id = :u AND status = ANY(:s)"),
        {"u": actor.id, "s": list(ACTIVE_ORG_STATUSES)})).scalars().all())


async def _former_departments(session, principal_id) -> set[UUID]:
    """The departments of their Agent Fabric roles: those they hold, and those a removal took."""
    if principal_id is None:
        return set()
    return set((await session.execute(text("""
        SELECT DISTINCT b.scope_id FROM platform_role_bindings b JOIN platform_roles r ON r.id = b.role_id
         WHERE b.subject_id = :p AND r.app = 'agentcore' AND b.scope_id IS NOT NULL
           AND (b.revoked_at IS NULL OR b.revoked_reason = 'removed')"""), {"p": principal_id})).scalars().all())


async def _may_switch(session, actor: User, target: User, org_id, departments: set, *, deactivating: bool) -> None:
    """Raise unless `actor` may deactivate or activate `target` (module docstring)."""
    from agentcore.services.auth.dept_admin import scopes_administered_by

    a, t = normalize_role(actor.role), normalize_role(target.role)
    if actor.id == target.id or (target.platform_person_id and target.platform_person_id == actor.platform_person_id):
        raise HTTPException(status_code=400, detail="You can't deactivate or activate your own account.")
    if t == "root":
        raise HTTPException(status_code=403, detail="Root can't be deactivated.")
    if t == "super_admin" and a != "root":
        raise HTTPException(status_code=403, detail="Only root can deactivate or activate a super admin.")
    if a == "root":
        if deactivating and t == "super_admin":
            await _authorise(session, actor, target, org_id)   # never the organisation's last super admin
        return
    if a == "super_admin" and org_id in await _actor_orgs(session, actor):
        return
    if (a == "department_admin" and t in PLAIN_ROLES and departments
            and departments <= set(await scopes_administered_by(session, actor.id))):
        return
    raise HTTPException(status_code=403, detail="Only a super admin, or the admin of all of a developer's departments, "
                                                "can do this.")


async def refuse_if_switched_off(session, actor: User, email: str | None) -> None:
    """Add user cannot bring back a deactivated or removed person: Activate does, with their own roles. (Adding one
    granted roles they could not use, to an account nobody could see was switched off.)"""
    if not email:
        return
    orgs = None if normalize_role(actor.role) == "root" else list(await _actor_orgs(session, actor))
    state = (await session.execute(text("""
        SELECT status FROM platform_principals
         WHERE lower(email::text) = :e AND type = 'human' AND deprovisioned_at IS NOT NULL
           AND (CAST(:orgs AS uuid[]) IS NULL OR org_id = ANY(CAST(:orgs AS uuid[])))
         LIMIT 1"""), {"e": email.strip().lower(), "orgs": orgs})).scalar()
    if state:
        raise HTTPException(status_code=409, detail=(
            f"{email} is {'deactivated' if state == 'suspended' else 'removed'}. Activate them from Users "
            "(Deactivated & removed) instead of adding them again: they get their own roles back."))


async def _person_row(session, user_id: UUID) -> User:
    """A user by Agent Fabric id -- live or deleted -- or by platform principal id: their live row, else their latest
    deleted one."""
    user = await session.get(User, user_id)
    person = user.platform_person_id if user else (await session.execute(text(
        "SELECT person_id FROM platform_principals WHERE id = :p"), {"p": user_id})).scalar()
    if person:
        user = (await session.exec(select(User).where(User.platform_person_id == person)
                                   .order_by(User.deleted_at.is_(None).desc(), User.deleted_at.desc()))).first() or user
    if user is None:
        raise HTTPException(status_code=404, detail="User not found.")
    return user


async def _switched_off_principal(session, actor: User, user: User):
    if not user.platform_person_id:
        return None
    orgs = None if normalize_role(actor.role) == "root" else list(await _actor_orgs(session, actor))
    return (await session.execute(text("""
        SELECT id, org_id, status, deprovisioned_at, email::text AS email FROM platform_principals
         WHERE person_id = :pe AND type = 'human' AND deprovisioned_at IS NOT NULL
           AND (CAST(:orgs AS uuid[]) IS NULL OR org_id = ANY(CAST(:orgs AS uuid[])))
         ORDER BY deprovisioned_at DESC LIMIT 1"""), {"pe": user.platform_person_id, "orgs": orgs})).mappings().first()


@router.get("/switched-off")
async def switched_off_users(session: DbSession,
                             current_user: User = Depends(PermissionChecker(["view_admin_page"]))) -> list[dict]:
    """Deactivated and removed people in the admin's organisations whom this admin may activate."""
    orgs = None if normalize_role(current_user.role) == "root" else list(await _actor_orgs(session, current_user))
    rows = (await session.execute(text("""
        SELECT pr.id, pr.org_id, pr.person_id, pr.status, pr.deprovisioned_at, pr.email::text AS email,
               COALESCE(pr.display_name, pe.display_name) AS name, o.name AS org
          FROM platform_principals pr
          LEFT JOIN platform_persons pe ON pe.id = pr.person_id
          LEFT JOIN platform_organizations o ON o.id = pr.org_id
         WHERE pr.type = 'human' AND pr.deprovisioned_at IS NOT NULL AND pr.person_id IS NOT NULL
           AND (CAST(:orgs AS uuid[]) IS NULL OR pr.org_id = ANY(CAST(:orgs AS uuid[])))
         ORDER BY pr.deprovisioned_at DESC"""), {"orgs": orgs})).mappings().all()
    out = []
    for r in rows:
        user = (await session.exec(select(User).where(User.platform_person_id == r["person_id"])
                                   .order_by(User.deleted_at.is_(None).desc(), User.deleted_at.desc()))).first()
        if user is None:
            continue
        departments = await _former_departments(session, r["id"])
        try:
            await _may_switch(session, current_user, user, r["org_id"], departments, deactivating=False)
        except HTTPException:
            continue
        names = (await session.execute(text("SELECT name FROM platform_org_units WHERE id = ANY(:d) ORDER BY name"),
                                       {"d": list(departments)})).scalars().all()
        out.append({"user_id": str(user.id), "principal_id": str(r["id"]), "name": r["name"] or r["email"],
                    "email": r["email"], "role": normalize_role(user.role), "org": r["org"],
                    "state": "deactivated" if r["status"] == "suspended" else "removed",
                    "since": r["deprovisioned_at"].isoformat() if r["deprovisioned_at"] else None,
                    "departments": list(names)})
    return out


@router.post("/{user_id}/deactivation")
async def deactivate_user(user_id: UUID, body: RemovalIn, session: DbSession,
                          current_user: User = Depends(PermissionChecker(["view_admin_page"]))) -> dict:
    """Hand over (or delete) their work and switch them off, roles kept. The preview is `GET .../removal`."""
    target = await _target(session, user_id)
    org_id = await _org_of(session, target)
    await _may_switch(session, current_user, target, org_id, await _departments_of(session, target), deactivating=True)
    return await remove(session, current_user, target, body, deactivate=True)


@router.post("/{user_id}/activation")
async def activate_user(user_id: UUID, session: DbSession,
                        current_user: User = Depends(PermissionChecker(["view_admin_page"]))) -> dict:
    """Switch a deactivated or removed person back on (`user_id`: their Agent Fabric or platform principal id). A
    removed person gets back the roles the removal took; their work stays with its new owner."""
    from agentcore.services.auth.invalidation import clear_user_caches

    user = await _person_row(session, user_id)
    principal = await _switched_off_principal(session, current_user, user)
    if principal is None and user.platform_person_id:
        # Already switched on -- Helix's Activate ran first -- with Agent Fabric's part still to give back.
        orgs = None if normalize_role(current_user.role) == "root" else list(await _actor_orgs(session, current_user))
        principal = (await session.execute(text("""
            SELECT pr.id, pr.org_id, pr.status, pr.deprovisioned_at, pr.email::text AS email
              FROM platform_principals pr
             WHERE pr.person_id = :pe AND pr.type = 'human'
               AND (CAST(:orgs AS uuid[]) IS NULL OR pr.org_id = ANY(CAST(:orgs AS uuid[])))
               AND (:deleted OR EXISTS (SELECT 1 FROM platform_role_bindings b JOIN platform_roles r ON r.id = b.role_id
                                         WHERE b.subject_id = pr.id AND r.app = 'agentcore'
                                           AND b.revoked_reason = 'removed'))
             LIMIT 1"""), {"pe": user.platform_person_id, "orgs": orgs,
                           "deleted": user.deleted_at is not None})).mappings().first()
    if principal is None and user.deleted_at is None and not user.is_active:
        # Switched off here alone, by the old Active box: the platform never stopped them.
        await _may_switch(session, current_user, user, await _org_of(session, user), await _departments_of(session, user),
                          deactivating=False)
        user.is_active = True
        session.add(user)
        await session.commit()
        await clear_user_caches(user.id)
        return {"user_id": str(user.id), "activated": True, "given_back": [], "not_given_back": []}
    if principal is None:
        raise HTTPException(status_code=409, detail=f"{await _person_name(session, user)} is not deactivated or removed.")
    await _may_switch(session, current_user, user, principal["org_id"], await _former_departments(session, principal["id"]),
                      deactivating=False)
    if user.deleted_at is not None:   # removed: their deleted row comes back, under its own name
        username = user.username.split("#deleted-")[0]
        taken = (await session.exec(select(User).where(User.deleted_at.is_(None),
                                                       func.lower(User.username) == username.lower()))).first()
        if taken is not None:
            raise HTTPException(status_code=409, detail=f"Another account now uses {username}, so this one can't come "
                                                        "back under it.")
    cp = await _remove_in_control_plane(principal["org_id"], principal["id"], current_user, ":activate")
    if user.deleted_at is not None:
        user.username, user.email, user.deleted_at = username, principal["email"] or username, None
    user.is_active = True
    session.add(user)
    await session.commit()
    await clear_user_caches(user.id)
    return {"user_id": str(user.id), "principal_id": str(principal["id"]), "activated": True,
            "given_back": cp.get("given_back", []), "not_given_back": cp.get("not_given_back", [])}


async def hand_over_on_move(session, actor: User, target: User, left: set[UUID]) -> None:
    """A person moving department leaves their work behind: it goes to each department's default owner."""
    org_id = await _org_of(session, target)
    for dept in left:
        cands = await _candidates(session, target, dept, org_id)
        owner = await _default_owner(session, actor, target, dept, org_id, cands)
        if owner:
            await _hand_over(session, target, dept, UUID(owner))
