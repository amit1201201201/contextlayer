"""Deleting a department (docs/agent-product-deletion-plan.md, phase U2).

A department is the same `platform_org_units` row Helix calls a workspace. Deleting it is all or nothing, like a
project or a lake: everything inside goes -- every agent with every deployed version (the D1 way, so pods stop and
keys, triggers and Teams apps go with them), every project, the department's catalogue items (each through its own
delete, which also cleans up external services) and its datasets and cost limits. Then the control plane archives the
unit: people whose only department this was move to the one the admin chose (or were deleted beforehand, the U1 way),
every role there is revoked, and the row stays -- archived -- because audit and cost history still name it.

WHO: the organisation's super admin, after typing the department's name. Never root; never the Default workspace.
The old route here hard-deleted every member of the department and then usually failed; it is gone.
"""
from __future__ import annotations

import os
from uuid import UUID

from fastapi import APIRouter, HTTPException
from loguru import logger
from pydantic import BaseModel
from sqlalchemy import text

from agentcore.api.agent_deletion import _after_commit, _delete_agent, _remove_version, versions
from agentcore.api.project_deletion import _delete_everything
from agentcore.api.utils import CurrentActiveUser, DbSession
from agentcore.services.auth.permissions import normalize_role
from agentcore.services.database.models.agent.model import Agent
from agentcore.services.database.models.department.model import Department
from agentcore.services.database.models.project.model import Project

router = APIRouter(tags=["Departments"], prefix="/departments")

DEFAULT_KEYS = ("default", "default_workspace")
# The department's catalogue, deleted through each catalogue's own route after the commit: (kind, table, name column)
CATALOGUE = (
    ("mcp_servers", "agentcore_mcp_registry", "server_name"),
    ("connectors", "agentcore_connector_catalogue", "name"),
    ("knowledge_bases", "agentcore_knowledge_base", "name"),
    ("guardrails", "agentcore_guardrail_catalogue", "name"),
    ("models", "platform_model_registry", "COALESCE(display_name, model_name)"),
    ("vector_dbs", "agentcore_vector_db_catalogue", "name"),
)
_IN_DEPT_AGENTS = """SELECT a.id FROM agentcore_agent a
                      WHERE a.dept_id = :d OR a.project_id IN (SELECT id FROM agentcore_project WHERE dept_id = :d)"""


async def _department(session, department_id: UUID, user) -> Department:
    from agentcore.services.auth.scope_membership import scope_memberships

    if normalize_role(user.role) != "super_admin":
        raise HTTPException(status_code=403, detail="Only the organisation's super admin can delete a department.")
    dept = await session.get(Department, department_id)
    if dept is None or (dept.status or "active") != "active":
        raise HTTPException(status_code=404, detail="Department not found.")
    if dept.org_id not in set((await scope_memberships(session, user.id))[0]):
        raise HTTPException(status_code=403, detail="That department is in another organisation.")
    return dept


async def people(session, unit_id: UUID) -> list[dict]:
    """Everyone holding a role in the unit, in either product, and whether it is their only department."""
    rows = (await session.execute(text("""
        SELECT pr.id AS principal_id, COALESCE(pr.display_name, pe.display_name, pr.email::text) AS name,
               pr.email::text AS email, array_agg(DISTINCT r.app || ':' || r.key) AS roles,
               NOT EXISTS (SELECT 1 FROM platform_role_bindings x
                            WHERE x.subject_id = pr.id AND x.revoked_at IS NULL AND x.scope_type = 'workspace'
                              AND NOT x.scope_path <@ u.scope_path) AS only_here
          FROM platform_org_units u
          JOIN platform_role_bindings b ON b.scope_path <@ u.scope_path AND b.revoked_at IS NULL
          JOIN platform_roles r ON r.id = b.role_id
          JOIN platform_principals pr ON pr.id = b.subject_id
          LEFT JOIN platform_persons pe ON pe.id = pr.person_id
         WHERE u.id = :u
         GROUP BY pr.id, pr.display_name, pe.display_name, pr.email, u.scope_path
         ORDER BY 2"""), {"u": unit_id})).mappings().all()
    return [{**dict(r), "principal_id": str(r["principal_id"]), "roles": sorted(r["roles"])} for r in rows]


async def move_targets(session, dept: Department) -> list[dict]:
    rows = (await session.execute(text("""
        SELECT id, name FROM platform_org_units
         WHERE org_id = :o AND kind = 'workspace' AND status = 'active' AND id <> :d ORDER BY name"""),
        {"o": dept.org_id, "d": dept.id})).all()
    return [{"id": str(r.id), "name": r.name} for r in rows]


async def _contents(session, dept: Department) -> dict:
    agents = []
    for agent_id in (await session.execute(text(_IN_DEPT_AGENTS), {"d": dept.id})).scalars().all():
        agent = await session.get(Agent, agent_id)
        rows = await versions(session, agent.id)
        owner = (await session.execute(text(
            "SELECT COALESCE(NULLIF(trim(display_name), ''), username) FROM agentcore_user WHERE id = :u"),
            {"u": agent.user_id})).scalar() if agent.user_id else None
        agents.append({"agent": agent, "id": str(agent.id), "name": agent.name, "owner_name": owner, "versions": rows,
                       "uat": any(v["environment"] == "uat" for v in rows),
                       "prod": any(v["environment"] == "prod" for v in rows)})
    projects = [{"id": str(r.id), "name": r.name} for r in (await session.execute(text(
        "SELECT id, name FROM agentcore_project WHERE dept_id = :d ORDER BY name"), {"d": dept.id})).all()]
    catalogue = []
    for kind, table, name in CATALOGUE:
        catalogue += [{"kind": kind, "id": str(r.id), "name": r.name} for r in (await session.execute(text(
            f"SELECT id, {name} AS name FROM {table} WHERE dept_id = :d ORDER BY 2"), {"d": dept.id})).all()]
    datasets = (await session.execute(text("SELECT count(*) FROM agentcore_dataset WHERE dept_id = :d"),
                                      {"d": dept.id})).scalar()
    cost_limits = (await session.execute(text("SELECT count(*) FROM agentcore_cost_limit WHERE dept_id = :d"),
                                         {"d": dept.id})).scalar()
    # Coded apps run in Azure and are never deleted with a department: they must be moved out first.
    coded_apps = [{"id": str(r.id), "name": r.name} for r in (await session.execute(text("""
        SELECT id, name FROM agentcore_coded_app
         WHERE dept_id = :d OR project_id IN (SELECT id FROM agentcore_project WHERE dept_id = :d) ORDER BY name"""),
        {"d": dept.id})).all()]
    return {"agents": agents, "projects": projects, "catalogue": catalogue, "datasets": datasets,
            "cost_limits": cost_limits, "coded_apps": coded_apps}


@router.get("/{department_id}/deletion")
async def department_deletion_preview(department_id: UUID, session: DbSession, current_user: CurrentActiveUser):
    dept = await _department(session, department_id, current_user)
    inside = await _contents(session, dept)
    return {"department": {"id": str(dept.id), "name": dept.name, "protected": dept.key in DEFAULT_KEYS},
            "agents": [{k: v for k, v in a.items() if k not in ("agent", "versions")} for a in inside["agents"]],
            "projects": inside["projects"], "catalogue": inside["catalogue"], "datasets": inside["datasets"],
            "cost_limits": inside["cost_limits"], "coded_apps": inside["coded_apps"],
            "people": await people(session, dept.id),
            "move_targets": await move_targets(session, dept)}


class DepartmentDeletionIn(BaseModel):
    confirm_name: str
    finish: bool = False                     # the last product to empty it archives the unit
    move_people_to: UUID | None = None       # with `finish`: where people whose only department this was go


async def archive_unit(org_id, unit_id, move_people_to, actor) -> dict:
    """The control plane's last step (`:archive`). Raises rather than leave a half-deleted department looking live."""
    import httpx

    base = (os.environ.get("PLATFORM_BASE_URL") or os.environ.get("AGENTCORE_PLATFORM_BASE_URL") or "").rstrip("/")
    key = (os.getenv("PLATFORM_SERVICE_KEY") or os.getenv("AGENTCORE_PLATFORM_SERVICE_KEY") or "").strip()
    try:
        async with httpx.AsyncClient(timeout=15.0) as client:
            r = await client.post(f"{base}/platform/v1/orgs/{org_id}/workspaces/{unit_id}:archive",
                                  headers={"X-Service-Key": key, "X-Platform-Contract-Version": "1"},
                                  json={"move_people_to": str(move_people_to) if move_people_to else None,
                                        "acting_person_id": str(actor.platform_person_id)
                                        if actor.platform_person_id else None})
            r.raise_for_status()
            return r.json()
    except Exception as exc:  # noqa: BLE001
        logger.exception("archiving unit {} failed", unit_id)
        raise HTTPException(status_code=502, detail=f"Everything inside was deleted, but the platform could not "
                                                    f"archive the department. Try again. ({exc})") from exc


@router.post("/{department_id}/deletion")
async def delete_department(department_id: UUID, body: DepartmentDeletionIn, session: DbSession,
                            current_user: CurrentActiveUser):
    from agentcore.api.user_removal import _delete_privately_held

    dept = await _department(session, department_id, current_user)
    if dept.key in DEFAULT_KEYS:
        raise HTTPException(status_code=409, detail=f"The {dept.name} can't be deleted.")
    if body.confirm_name.strip() != dept.name:
        raise HTTPException(status_code=422, detail=f"Type {dept.name} to delete it.")
    inside = await _contents(session, dept)
    if inside["coded_apps"]:
        raise HTTPException(status_code=409, detail=f"{dept.name} has coded apps ("
                                                    + ", ".join(a["name"] for a in inside["coded_apps"])
                                                    + "). Move them to a project in another department first.")
    removed = []
    for a in inside["agents"]:                      # every version, then the agent (D1)
        for v in a["versions"]:
            await _remove_version(session, a["agent"], v, current_user, "department_deleted")
        await _delete_agent(session, a["agent"], current_user, "department_deleted")
        removed.append((a["agent"], a["versions"]))
    for p in inside["projects"]:                    # now empty (D3)
        await _delete_everything(session, await session.get(Project, UUID(p["id"])), [], current_user,
                                 "department_deleted")
    await session.execute(text("""
        WITH ri AS (DELETE FROM agentcore_dataset_run_item WHERE run_id IN (SELECT r.id FROM agentcore_dataset_run r
                      JOIN agentcore_dataset d ON d.id = r.dataset_id WHERE d.dept_id = :d)),
             ru AS (DELETE FROM agentcore_dataset_run WHERE dataset_id IN (SELECT id FROM agentcore_dataset WHERE dept_id = :d)),
             it AS (DELETE FROM agentcore_dataset_item WHERE dataset_id IN (SELECT id FROM agentcore_dataset WHERE dept_id = :d)),
             cl AS (DELETE FROM agentcore_cost_limit WHERE dept_id = :d)
        DELETE FROM agentcore_dataset WHERE dept_id = :d"""), {"d": dept.id})
    await session.commit()

    for agent, rows in removed:
        await _after_commit(agent, rows, True)
    failed = await _delete_privately_held(session, current_user, inside["catalogue"]) if inside["catalogue"] else []
    archived = None
    if body.finish:
        if failed:
            raise HTTPException(status_code=409, detail="Everything else was deleted, but these could not be, so the "
                                                        "department was not archived: " + "; ".join(failed))
        archived = await archive_unit(dept.org_id, dept.id, body.move_people_to, current_user)
    return {"department": dept.name, "agents_deleted": len(removed), "projects_deleted": len(inside["projects"]),
            "catalogue_deleted": len(inside["catalogue"]) - len(failed), "not_deleted": failed, "archived": archived}
