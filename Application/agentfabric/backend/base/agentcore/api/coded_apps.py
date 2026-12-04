"""Coded agents and apps (plan Phases 2-4): what the `helix` CLI, the app pages and the Control Panel call.

OFF MEANS ABSENT. With CODED_APPS_ENABLED unset every route here answers 404, exactly as
before the feature existed. Apps are scoped to the caller's organisations; reading needs
`view_coded_apps`, changing anything needs `deploy_coded_apps` (platform migration 0038).
"""
from __future__ import annotations

import asyncio
import hashlib
import os
import re
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request
from loguru import logger
from pydantic import BaseModel, Field
from sqlalchemy import case, func
from sqlmodel import select

from agentcore.api.utils import CurrentActiveUser, DbSession
from agentcore.services.auth.permissions import get_permissions_for_role, normalize_role
from agentcore.services.auth.scope_membership import scope_memberships
from agentcore.services.approval_notifications import upsert_approval_notification
from agentcore.services.coded_apps import azure, bindings, pipeline, signin
from agentcore.services.database.models.coded_app.model import (
    CodedApp, CodedAppAccess, CodedAppApiKey, CodedAppAudit, CodedAppBinding, CodedAppDeployment, CodedAppPromotion,
    CodedAppSecretRef, CodedAppService, CodedAppVersion)
from agentcore.services.database.models.organization.model import Organization
from agentcore.services.database.models.project.model import Project
from agentcore.services.database.models.user.model import User

NAME = r"^[a-z]([a-z0-9-]*[a-z0-9])?$"
SECRET_NAME = re.compile(r"^[a-z0-9][a-z0-9-]{0,62}$")
EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


async def _switched_on() -> None:
    if not azure.enabled():
        raise HTTPException(status_code=404, detail="Not Found")


router = APIRouter(prefix="/apps", tags=["Coded apps"], dependencies=[Depends(_switched_on)])


async def _require(user, action: str) -> None:
    if normalize_role(getattr(user, "role", None)) == "root":
        return
    if action not in await get_permissions_for_role(user.role):
        raise HTTPException(status_code=403, detail=f"You need the '{action}' permission for this.")


async def _orgs(session, user) -> set[UUID] | None:
    """The caller's organisations; None means every organisation (root)."""
    if normalize_role(getattr(user, "role", None)) == "root":
        return None
    org_ids, _ = await scope_memberships(session, user.id)
    return org_ids


async def _app(session, user, app_id: UUID) -> CodedApp:
    app = await session.get(CodedApp, app_id)
    orgs = await _orgs(session, user)
    if app is None or app.status == "deleted" or (orgs is not None and app.org_id not in orgs):
        raise HTTPException(status_code=404, detail="No such app.")
    return app


def _env(environment: str, *, deploy: bool = False) -> str:
    """dev, uat or prod. PROD can be read and configured (secrets, access), but only an approved promotion deploys it."""
    if deploy and environment == "prod":
        raise HTTPException(status_code=400, detail="PROD releases go through `helix promote` and approval; "
                                                    "deploy to dev or uat.")
    if environment not in (*pipeline.ENVIRONMENTS, "prod"):
        raise HTTPException(status_code=400, detail="environment must be one of dev, uat, prod")
    return environment


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value else None


def _audit(session, app: CodedApp, action: str, user=None, *, env: str | None = None, version: int | None = None,
           message: str | None = None, **details) -> None:
    """One row of the app's audit trail (plan 4.2), committed with the change it records."""
    session.add(CodedAppAudit(app_id=app.id, org_id=app.org_id, environment=env, action=action, version=version,
                              actor_id=getattr(user, "id", None), message=message, details=details or None))


async def _current_deployments(session, app_id: UUID) -> list[dict]:
    rows = (await session.exec(select(CodedAppDeployment, CodedAppVersion.number)
                               .join(CodedAppVersion, CodedAppVersion.id == CodedAppDeployment.version_id)
                               .where(CodedAppDeployment.app_id == app_id)
                               .order_by(CodedAppDeployment.created_at.desc()).limit(20))).all()
    return [{"id": str(d.id), "environment": d.environment, "version": n, "status": d.status, "url": d.url,
             "detail": d.detail, "created_at": _iso(d.created_at), "finished_at": _iso(d.finished_at)}
            for d, n in rows]


# ----------------------------------------------------------------------------- organisation quotas (4.3)
def _quota(name: str, default: float) -> float:
    return float(os.getenv(name, default))


async def _check_vcpu(session, app: CodedApp, env: str, version: CodedAppVersion) -> None:
    """The organisation's coded apps together may use at most CODED_APPS_ORG_MAX_VCPU (default 64) vCPU at full
    scale. This deploy replaces whatever the app runs in `env`, so that is left out of the count."""
    from agenthelix.spec import Manifest

    limit = _quota("CODED_APPS_ORG_MAX_VCPU", 64)
    rows = (await session.exec(select(CodedAppDeployment, CodedAppVersion.manifest)
                               .join(CodedAppVersion, CodedAppVersion.id == CodedAppDeployment.version_id)
                               .join(CodedApp, CodedApp.id == CodedAppDeployment.app_id)
                               .where(CodedApp.org_id == app.org_id, CodedAppDeployment.status.in_(LIVE)))).all()
    used = sum(pipeline.full_scale_vcpu(Manifest.model_validate(m), d.environment)
               for d, m in rows if not (d.app_id == app.id and d.environment == env))
    need = pipeline.full_scale_vcpu(Manifest.model_validate(version.manifest), env)
    if used + need > limit:
        raise HTTPException(status_code=409, detail=(
            f"Over your organisation's quota: this needs {need:g} vCPU at full scale, {used:g} of {limit:g} are in use. "
            "Lower max-replicas or size, stop another app, or ask the platform team for more."))


# ----------------------------------------------------------------------------- apps
class AppIn(BaseModel):
    name: str = Field(pattern=NAME, min_length=2, max_length=24)
    description: str | None = None
    org_id: UUID | None = None
    project_id: UUID | None = None   # created from a project: the app takes its organisation and department


LIVE = ("running", "paused")   # a paused (stopped) deployment is still the one an environment runs


async def _live(session, app_ids: list[UUID]) -> dict[UUID, dict]:
    """Per app, what runs in each environment: {app_id: {env: {version, url, paused, deployed_at}}}."""
    if not app_ids:
        return {}
    rows = (await session.exec(select(CodedAppDeployment, CodedAppVersion.number)
                               .join(CodedAppVersion, CodedAppVersion.id == CodedAppDeployment.version_id)
                               .where(CodedAppDeployment.app_id.in_(app_ids), CodedAppDeployment.status.in_(LIVE)))).all()
    out: dict[UUID, dict] = {}
    for d, number in rows:
        out.setdefault(d.app_id, {})[d.environment] = {"version": number, "url": d.url, "paused": d.status == "paused",
                                                       "deployed_at": _iso(d.finished_at)}
    return out


async def _pending(session, app_ids: list[UUID]) -> dict[UUID, dict]:
    """Per app, the promotion waiting for approval, if any."""
    if not app_ids:
        return {}
    rows = (await session.exec(select(CodedAppPromotion, CodedAppVersion.number)
                               .join(CodedAppVersion, CodedAppVersion.id == CodedAppPromotion.version_id)
                               .where(CodedAppPromotion.app_id.in_(app_ids), CodedAppPromotion.decision.is_(None)))).all()
    return {p.app_id: {"id": str(p.id), "version": n, "requested_at": _iso(p.requested_at)} for p, n in rows}


async def _usable_project(session, user, orgs, project_id: UUID) -> Project:
    """A project the caller may put apps in: one in their organisations, or their own personal project."""
    project = await session.get(Project, project_id)
    mine = project is not None and user.id in (project.user_id, project.owner_user_id)
    if project is None or (project.org_id is None and not mine) or (
            project.org_id is not None and orgs is not None and project.org_id not in orgs):
        raise HTTPException(status_code=403, detail="That project is not one you can add apps to.")
    return project


@router.get("")
async def list_apps(session: DbSession, user: CurrentActiveUser, name: str | None = None,
                    project_id: UUID | None = None, unassigned: bool = False):
    await _require(user, "view_coded_apps")
    orgs = await _orgs(session, user)
    query = select(CodedApp).where(CodedApp.status != "deleted")
    if orgs is not None:
        query = query.where(CodedApp.org_id.in_(orgs or {UUID(int=0)}))
    if name:
        query = query.where(CodedApp.name == name)
    if project_id:
        query = query.where(CodedApp.project_id == project_id)
    if unassigned:  # apps from before every app had a project
        query = query.where(CodedApp.project_id.is_(None))
    apps = (await session.exec(query.order_by(CodedApp.name))).all()
    live, pending = await _live(session, [a.id for a in apps]), await _pending(session, [a.id for a in apps])
    direct = {a.id for a in apps if await _prod_direct(session, user, a)}
    return [{"id": str(a.id), "name": a.name, "description": a.description, "org_id": str(a.org_id),
             "project_id": str(a.project_id) if a.project_id else None, "created_at": _iso(a.created_at),
             "environments": live.get(a.id, {}), "pending_promotion": pending.get(a.id),
             "prod_direct": a.id in direct} for a in apps]


@router.post("", status_code=201)
async def create_app(body: AppIn, session: DbSession, user: CurrentActiveUser):
    await _require(user, "deploy_coded_apps")
    orgs = await _orgs(session, user)
    if not body.project_id:   # decision D12: every app belongs to a project
        raise HTTPException(status_code=400, detail="Every app belongs to a project: choose one "
                                                    "(helix deploy --project <name>).")
    project = await _usable_project(session, user, orgs, body.project_id)
    org_id, dept_id = project.org_id, project.dept_id   # a personal project has no org: chosen below
    if org_id is None and body.org_id:
        if (orgs is not None and body.org_id not in orgs) or not await session.get(Organization, body.org_id):
            raise HTTPException(status_code=403, detail="You are not a member of that organisation.")
        org_id = body.org_id
    elif org_id is None:
        choices = orgs if orgs is not None else set((await session.exec(select(Organization.id))).all())
        if len(choices) != 1:
            raise HTTPException(status_code=400, detail={
                "message": "Say which organisation the app belongs to (helix deploy --org <id>).",
                "organisations": [str(o) for o in sorted(choices, key=str)]})
        org_id = next(iter(choices))
    # ponytail: one shared Container Apps environment, so names are unique across organisations
    # (resources are named <app>-<service>-<env>). One environment per org (decision D1) lifts this.
    limit = int(_quota("CODED_APPS_MAX_APPS_PER_ORG", 20))
    count = (await session.exec(select(func.count()).select_from(CodedApp).where(
        CodedApp.org_id == org_id, CodedApp.status != "deleted"))).one()
    if count >= limit:
        raise HTTPException(status_code=409, detail=f"Your organisation has {count} coded apps, the most it may have "
                                                    f"({limit}). Delete one, or ask the platform team for more.")
    taken = (await session.exec(select(CodedApp).where(CodedApp.name == body.name,
                                                       CodedApp.status != "deleted"))).first()
    if taken:
        raise HTTPException(status_code=409, detail=f"The app name '{body.name}' is taken; choose another.")
    app = CodedApp(name=body.name, description=body.description, org_id=org_id, dept_id=dept_id,
                   project_id=body.project_id, created_by=user.id)
    session.add(app)
    _audit(session, app, "created", user, message=f"in project {project.name}")
    await session.commit()
    return {"id": str(app.id), "name": app.name, "org_id": str(app.org_id),
            "project_id": str(app.project_id) if app.project_id else None}


# ----------------------------------------------------------------------------- kill switch: a resource, for every app
async def _owner_dept(session, kind: str, resource_id: str) -> UUID | None:
    """The department that owns a bound resource (its admin may switch it off), or None."""
    from agentcore.services.database.models.connector_catalogue.model import ConnectorCatalogue
    from agentcore.services.database.models.vector_db_catalogue.model import VectorDBCatalogue

    try:
        if kind == "mcp":
            from agentcore.services.mcp_service_client import get_mcp_server_via_service

            dept = ((await get_mcp_server_via_service(resource_id)) or {}).get("dept_id")
            return UUID(str(dept)) if dept else None
        if kind == "connector":
            row = await session.get(ConnectorCatalogue, UUID(resource_id))
        elif kind in ("vector_db", "graph"):
            row = await session.get(VectorDBCatalogue, UUID(resource_id))
        elif kind == "agent":
            from agentcore.services.database.models.agent.model import Agent

            row = await session.get(Agent, UUID(resource_id))
        else:
            return None   # a context product is Helix's: super admins only
    except (ValueError, TypeError):
        return None
    return getattr(row, "dept_id", None)


async def _may_switch_resource(session, user, org_id, dept_id) -> bool:
    from agentcore.services.auth.dept_admin import scopes_administered_by

    role = normalize_role(getattr(user, "role", None))
    if role == "root":
        return True
    if role == "super_admin":
        return org_id in (await _orgs(session, user) or set())
    return role == "department_admin" and dept_id is not None and dept_id in set(
        await scopes_administered_by(session, user.id))


@router.get("/resources")
async def bound_resources(session: DbSession, user: CurrentActiveUser):
    """Every resource the organisation's coded apps are bound to, whether it is switched off, and whether this admin
    may switch it (super admins: all; a department admin: what their departments own)."""
    from agentcore.services.database.models.coded_app.model import CodedAppSwitchedOff

    await _require(user, "view_coded_apps")
    orgs = await _orgs(session, user)
    query = select(CodedAppBinding).where(CodedAppBinding.revoked_at.is_(None), CodedAppBinding.resource_type != "guardrail")
    if orgs is not None:
        query = query.where(CodedAppBinding.org_id.in_(list(orgs)))
    grouped: dict[tuple, dict] = {}
    for row in (await session.exec(query)).all():
        entry = grouped.setdefault((row.org_id, row.resource_type, row.resource_id), {
            "org_id": str(row.org_id), "kind": row.resource_type, "resource_id": row.resource_id,
            "name": row.resource_name, "apps": set(), "stages": set()})
        entry["apps"].add(str(row.app_id))
        entry["stages"].add(row.stage)
    off = {(o.org_id, o.resource_type, o.resource_id): o for o in (await session.exec(select(CodedAppSwitchedOff).where(
        *([CodedAppSwitchedOff.org_id.in_(list(orgs))] if orgs is not None else [])))).all()}
    out = []
    for key, entry in sorted(grouped.items(), key=lambda kv: (kv[1]["kind"], kv[1]["name"])):
        dept = await _owner_dept(session, entry["kind"], entry["resource_id"])
        row = off.get(key)
        out.append(entry | {"apps": len(entry["apps"]), "stages": sorted(entry["stages"]),
                            "switched_off": {"id": str(row.id), "reason": row.reason, "at": _iso(row.created_at)}
                            if row else None,
                            "may_switch": await _may_switch_resource(session, user, key[0], dept)})
    return out


class SwitchOffIn(BaseModel):
    org_id: UUID
    kind: str
    resource_id: str = Field(min_length=1, max_length=64)
    reason: str | None = Field(None, max_length=500)


@router.post("/resources/switch-off", status_code=201)
async def switch_off_resource(body: SwitchOffIn, session: DbSession, user: CurrentActiveUser):
    """Switch a resource off for every coded app in the organisation: their calls to it are refused at once.
    Bindings stay, so switching it back on restores every app."""
    from agentcore.services.database.models.coded_app.model import CodedAppSwitchedOff

    bound = (await session.exec(select(CodedAppBinding).where(
        CodedAppBinding.org_id == body.org_id, CodedAppBinding.resource_type == body.kind,
        CodedAppBinding.resource_id == body.resource_id))).first()
    if bound is None:
        raise HTTPException(status_code=404, detail="No coded app in this organisation uses that resource.")
    dept = await _owner_dept(session, body.kind, body.resource_id)
    if not await _may_switch_resource(session, user, body.org_id, dept):
        raise HTTPException(status_code=403, detail="Only a super admin, or the admin of the department that owns "
                                                    "it, can switch this off.")
    existing = (await session.exec(select(CodedAppSwitchedOff).where(
        CodedAppSwitchedOff.org_id == body.org_id, CodedAppSwitchedOff.resource_type == body.kind,
        CodedAppSwitchedOff.resource_id == body.resource_id))).first()
    if existing is None:
        existing = CodedAppSwitchedOff(org_id=body.org_id, resource_type=body.kind, resource_id=body.resource_id,
                                       resource_name=bound.resource_name, dept_id=dept, reason=body.reason,
                                       switched_off_by=user.id)
        session.add(existing)
        await session.commit()
        await bindings.forget()
    return {"id": str(existing.id), "kind": body.kind, "name": existing.resource_name, "switched_off": True}


@router.delete("/resources/switch-off/{switch_id}")
async def switch_on_resource(switch_id: UUID, session: DbSession, user: CurrentActiveUser):
    """Switch a resource back on for every app that is bound to it."""
    from agentcore.services.database.models.coded_app.model import CodedAppSwitchedOff

    row = await session.get(CodedAppSwitchedOff, switch_id)
    if row is None:
        raise HTTPException(status_code=404, detail="That resource is not switched off.")
    if not await _may_switch_resource(session, user, row.org_id, row.dept_id):
        raise HTTPException(status_code=403, detail="Only a super admin, or the admin of the department that owns "
                                                    "it, can switch this back on.")
    await session.delete(row)
    await session.commit()
    await bindings.forget()
    return {"id": str(switch_id), "switched_off": False}


@router.get("/{app_id}")
async def get_app(app_id: UUID, session: DbSession, user: CurrentActiveUser):
    await _require(user, "view_coded_apps")
    app = await _app(session, user, app_id)
    versions = (await session.exec(select(CodedAppVersion).where(CodedAppVersion.app_id == app.id)
                                   .order_by(CodedAppVersion.number.desc()).limit(20))).all()
    return {"id": str(app.id), "name": app.name, "description": app.description, "org_id": str(app.org_id),
            "project_id": str(app.project_id) if app.project_id else None,
            "status": app.status, "daily_quota": app.daily_quota, "created_at": _iso(app.created_at),
            "versions": [{"number": v.number, "status": v.status, "sha256": v.source_sha256,
                          "bytes": v.source_bytes, "created_at": _iso(v.created_at)} for v in versions],
            "deployments": await _current_deployments(session, app.id),
            "pending_promotion": (await _pending(session, [app.id])).get(app.id),
            "prod_direct": await _prod_direct(session, user, app)}


class MoveIn(BaseModel):
    project_id: UUID


@router.patch("/{app_id}")
async def move_app(app_id: UUID, body: MoveIn, session: DbSession, user: CurrentActiveUser):
    """Put an app in a project: the one-time move for apps created before every app had a project."""
    await _require(user, "deploy_coded_apps")
    app = await _app(session, user, app_id)
    project = await _usable_project(session, user, await _orgs(session, user), body.project_id)
    if project.org_id not in (None, app.org_id):
        raise HTTPException(status_code=400, detail="That project belongs to another organisation.")
    app.project_id, app.dept_id, app.updated_at = project.id, project.dept_id, datetime.now(timezone.utc)
    session.add(app)
    _audit(session, app, "moved", user, message=f"to project {project.name}")
    await session.commit()
    return {"id": str(app.id), "project_id": str(project.id)}


# ----------------------------------------------------------------------------- versions (2.2)
@router.post("/{app_id}/versions", status_code=201)
async def upload_version(app_id: UUID, request: Request, session: DbSession, user: CurrentActiveUser):
    """The body is the source archive: the tar.gz `helix deploy` packs, or a zip of the repo from the UI."""
    await _require(user, "deploy_coded_apps")
    app = await _app(session, user, app_id)
    with tempfile.TemporaryDirectory(prefix="helix-upload-") as tmp:
        upload, size = Path(tmp) / "upload.bin", 0
        with upload.open("wb") as fh:
            async for chunk in request.stream():
                size += len(chunk)
                if size > pipeline.MAX_UPLOAD:
                    raise HTTPException(status_code=413, detail=f"Uploads are limited to {pipeline.MAX_UPLOAD >> 20} MB; "
                                                                "add large files to .helixignore.")
                fh.write(chunk)
        root, archive = Path(tmp) / "src", upload
        try:
            if pipeline.is_zip(upload):
                root = pipeline.unpack_zip(upload, root)
                archive = Path(tmp) / "source.tar.gz"
                pipeline.pack_source(root, archive)
            else:
                pipeline.unpack(archive, root)
            manifest = pipeline.read_manifest(root)
        except Exception as exc:  # noqa: BLE001 -- a bad archive or manifest is the caller's to fix
            raise HTTPException(status_code=400, detail=f"Could not read the upload: {exc}") from exc
        if manifest.name != app.name:
            raise HTTPException(status_code=400, detail=f"helix.yaml names '{manifest.name}', but this app is '{app.name}'.")
        if errors := pipeline.check(root, "uat"):
            raise HTTPException(status_code=400, detail={"message": "helix validate found errors", "errors": errors})

        number = ((await session.exec(select(func.max(CodedAppVersion.number))
                                      .where(CodedAppVersion.app_id == app.id))).one() or 0) + 1
        blob = f"apps/{app.id}/v{number}/source.tar.gz"
        digest, size = hashlib.sha256(archive.read_bytes()).hexdigest(), archive.stat().st_size
        await azure.upload_blob(blob, str(archive))
    version = CodedAppVersion(app_id=app.id, number=number,
                              manifest=manifest.model_dump(mode="json", by_alias=True, exclude_none=True),
                              source_ref=blob, source_sha256=digest, source_bytes=size,
                              created_by=user.id)
    app.updated_at = datetime.now(timezone.utc)
    session.add(version)
    session.add(app)
    _audit(session, app, "uploaded", user, version=number, message=f"{size} bytes, sha256 {digest[:12]}")
    await session.commit()
    return {"number": number, "sha256": version.source_sha256, "bytes": size, "source": blob}


# ----------------------------------------------------------------------------- deployments (2.3, 2.4)
class DeployIn(BaseModel):
    environment: str = "uat"
    version: int | None = None


@router.post("/{app_id}/deployments", status_code=202)
async def deploy(app_id: UUID, body: DeployIn, session: DbSession, user: CurrentActiveUser):
    await _require(user, "deploy_coded_apps")
    app = await _app(session, user, app_id)
    env = _env(body.environment, deploy=True)
    if (await _live(session, [app.id])).get(app.id, {}).get(env, {}).get("paused"):
        raise HTTPException(status_code=409, detail=f"{env.upper()} is stopped; start it first (Control Panel).")
    query = select(CodedAppVersion).where(CodedAppVersion.app_id == app.id)
    query = (query.where(CodedAppVersion.number == body.version) if body.version
             else query.order_by(CodedAppVersion.number.desc()))
    version = (await session.exec(query)).first()
    if version is None:
        raise HTTPException(status_code=404, detail="No such version; upload one with `helix deploy`.")
    await _check_vcpu(session, app, env, version)
    busy = (await session.exec(select(CodedAppDeployment).where(
        CodedAppDeployment.app_id == app.id, CodedAppDeployment.environment == env,
        CodedAppDeployment.status == "deploying"))).all()
    for d in busy:
        if pipeline.in_progress(d.id):
            raise HTTPException(status_code=409, detail=f"A deploy to {env} is already running ({d.id}).")
        _interrupted(d)
        session.add(d)
    dep = CodedAppDeployment(app_id=app.id, version_id=version.id, environment=env, deployed_by=user.id)
    session.add(dep)
    _audit(session, app, "deploy_started", user, env=env, version=version.number)
    await session.commit()
    pipeline.start(dep.id)
    return {"id": str(dep.id), "version": version.number, "environment": env}


def _interrupted(dep: CodedAppDeployment) -> None:
    dep.status, dep.finished_at = "failed", datetime.now(timezone.utc)
    dep.detail = "interrupted: Agent Fabric restarted during the deploy; run it again"


@router.get("/{app_id}/deployments/{deployment_id}")
async def deployment(app_id: UUID, deployment_id: UUID, session: DbSession, user: CurrentActiveUser,
                     after: int = 0):
    """Status plus log lines after `after`; the CLI polls this to stream a deploy."""
    await _require(user, "view_coded_apps")
    app = await _app(session, user, app_id)
    dep = await session.get(CodedAppDeployment, deployment_id)
    if dep is None or dep.app_id != app.id:
        raise HTTPException(status_code=404, detail="No such deployment.")
    lines = pipeline.events(dep.id, after)
    if dep.status == "deploying" and not pipeline.in_progress(dep.id):
        _interrupted(dep)
        session.add(dep)
        await session.commit()
    version = await session.get(CodedAppVersion, dep.version_id)
    return {"id": str(dep.id), "environment": dep.environment, "version": version.number, "status": dep.status,
            "url": dep.url, "detail": dep.detail, "events": lines, "next": after + len(lines)}


@router.get("/{app_id}/environments/{environment}")
async def environment_view(app_id: UUID, environment: str, session: DbSession, user: CurrentActiveUser):
    """What runs in one environment: the live version, and each service's settings (from its helix.yaml,
    read-only by design) with its state in Azure."""
    import asyncio

    from agenthelix.spec import SECRET_REF, Manifest

    await _require(user, "view_coded_apps")
    app = await _app(session, user, app_id)
    env = _env(environment)
    row = (await session.exec(select(CodedAppDeployment, CodedAppVersion)
                              .join(CodedAppVersion, CodedAppVersion.id == CodedAppDeployment.version_id)
                              .where(CodedAppDeployment.app_id == app.id, CodedAppDeployment.environment == env,
                                     CodedAppDeployment.status.in_(LIVE))
                              .order_by(CodedAppDeployment.created_at.desc()))).first()
    if row is None:
        return {"environment": env, "live": None, "services": []}
    dep, version = row
    manifest = Manifest.model_validate(version.manifest)
    states = await asyncio.gather(*(azure.revision_state(f"{app.name}-{n}-{env}") for n in manifest.services))
    services = []
    for (name, svc), state in zip(manifest.services.items(), states):
        env_vars = []
        for key, value in svc.env.items():
            ref = SECRET_REF.findall(value)
            env_vars.append({"name": key, "secret": ref[0]} if ref else {"name": key, "value": value})
        services.append({"name": name, "route": svc.route, "port": svc.port, "size": svc.size,
                         "min_replicas": svc.min_replicas, "max_replicas": svc.max_replicas,
                         "scale_on": svc.scale_on, "public_paths": svc.public_paths, "env": env_vars, **state})
    return {"environment": env, "auth": manifest.auth, "signin": "agenthelix" if signin.enabled() else "entra",
            "url": dep.url,
            "live": {"id": str(dep.id), "version": version.number, "deployed_at": _iso(dep.finished_at),
                     "paused": dep.status == "paused"},
            "services": services}


@router.get("/{app_id}/logs")
async def logs(app_id: UUID, session: DbSession, user: CurrentActiveUser, service: str,
               environment: str = "uat", lines: int = 200):
    """A service's console output: live from a running replica, else the stored copy (minutes behind)."""
    await _require(user, "view_coded_apps")
    app = await _app(session, user, app_id)
    env = _env(environment)
    if not re.match(NAME, service):
        raise HTTPException(status_code=400, detail="No such service.")
    name, lines = f"{app.name}-{service}-{env}", max(1, min(lines, 1000))
    try:
        live = await azure.log_tail(name, service, lines)
    except azure.AzureError as exc:
        if exc.status == 404:
            raise HTTPException(status_code=404, detail=f"'{service}' is not deployed to {env}.") from exc
        raise
    if live is not None:
        return {"source": "live", "lines": live}
    return {"source": "stored", "lines": await azure.log_history(name, lines),
            "note": "Nothing is running right now (the service scaled to zero), so these are the stored logs, "
                    "which arrive a few minutes late."}


# ----------------------------------------------------------------------------- secrets (2.6)
class SecretIn(BaseModel):
    value: str = Field(min_length=1, max_length=24_000)


@router.get("/{app_id}/secrets")
async def list_secrets(app_id: UUID, session: DbSession, user: CurrentActiveUser, environment: str = "uat"):
    await _require(user, "view_coded_apps")
    app = await _app(session, user, app_id)
    refs = (await session.exec(select(CodedAppSecretRef).where(
        CodedAppSecretRef.app_id == app.id, CodedAppSecretRef.environment == _env(environment))
        .order_by(CodedAppSecretRef.name))).all()
    return [{"name": r.name, "updated_at": _iso(r.updated_at)} for r in refs]   # never values


@router.put("/{app_id}/secrets/{environment}/{name}")
async def set_secret(app_id: UUID, environment: str, name: str, body: SecretIn,
                     session: DbSession, user: CurrentActiveUser):
    await _require(user, "deploy_coded_apps")
    app = await _app(session, user, app_id)
    env = _env(environment)
    if not SECRET_NAME.match(name):
        raise HTTPException(status_code=400, detail="Secret names are lowercase letters, digits and hyphens.")
    if name.startswith("helix-"):
        raise HTTPException(status_code=400, detail="Names starting with 'helix-' are reserved for the platform.")
    vault_name = pipeline.vault_secret_name(app.id, env, name)
    await azure.set_secret(vault_name, body.value)
    # Only this app's identity in this environment may read it.
    identity = await azure.ensure_identity(pipeline.app_identity_name(app.id, env),
                                           {"helix-app": app.name, "helix-app-id": str(app.id), "helix-env": env})
    await azure.grant_secret_read(identity["principalId"], vault_name)
    ref = (await session.exec(select(CodedAppSecretRef).where(
        CodedAppSecretRef.app_id == app.id, CodedAppSecretRef.environment == env,
        CodedAppSecretRef.name == name))).first() or CodedAppSecretRef(
        app_id=app.id, environment=env, name=name, key_vault_secret_name=vault_name)
    ref.updated_by, ref.updated_at = user.id, datetime.now(timezone.utc)
    session.add(ref)
    _audit(session, app, "secret_set", user, env=env, message=name)   # the name, never the value
    await session.commit()
    return {"name": name, "environment": env,
            "note": "Running versions pick it up within 30 minutes or on the next deploy."}


@router.delete("/{app_id}/secrets/{environment}/{name}")
async def delete_secret(app_id: UUID, environment: str, name: str, session: DbSession, user: CurrentActiveUser):
    await _require(user, "deploy_coded_apps")
    app = await _app(session, user, app_id)
    env = _env(environment)
    ref = (await session.exec(select(CodedAppSecretRef).where(
        CodedAppSecretRef.app_id == app.id, CodedAppSecretRef.environment == env,
        CodedAppSecretRef.name == name))).first()
    if ref is None:
        raise HTTPException(status_code=404, detail="No such secret.")
    await azure.delete_secret(ref.key_vault_secret_name)
    await session.delete(ref)
    _audit(session, app, "secret_deleted", user, env=env, message=name)
    await session.commit()
    return {"deleted": name, "environment": env}


# ----------------------------------------------------------------------------- access list (2.5)
class AccessIn(BaseModel):
    email: str = Field(max_length=254)


async def _access_rows(session, app_id: UUID, env: str) -> list[CodedAppAccess]:
    return (await session.exec(select(CodedAppAccess).where(
        CodedAppAccess.app_id == app_id, CodedAppAccess.environment == env)
        .order_by(CodedAppAccess.email))).all()


async def _apply_access(app: CodedApp, env: str, object_ids: list[str]) -> str:
    """Change who may sign in on the live entry point now; no redeploy needed."""
    if signin.enabled():   # Agent Helix sign-in reads the list each time it signs someone in
        return "applies at their next sign-in (within an hour)"
    path = f"{azure.config().rg}/providers/Microsoft.App/containerApps/{app.name}-{env}/authConfigs/current"
    try:
        current = await azure.arm("GET", path)
    except azure.AzureError as exc:
        if exc.status == 404:
            return "applies on the next deploy"
        raise
    aad = current["properties"]["identityProviders"]["azureActiveDirectory"]
    aad["validation"]["defaultAuthorizationPolicy"] = {"allowedPrincipals": {
        "identities": object_ids or ["00000000-0000-0000-0000-000000000000"]}}
    await azure.arm("PUT", path, body={"properties": current["properties"]})
    return "applied to the running app"


@router.get("/{app_id}/access")
async def list_access(app_id: UUID, session: DbSession, user: CurrentActiveUser, environment: str = "uat"):
    await _require(user, "view_coded_apps")
    app = await _app(session, user, app_id)
    return [{"email": a.email, "added_at": _iso(a.added_at)}
            for a in await _access_rows(session, app.id, _env(environment))]


@router.put("/{app_id}/access/{environment}")
async def add_access(app_id: UUID, environment: str, body: AccessIn, session: DbSession, user: CurrentActiveUser):
    await _require(user, "deploy_coded_apps")
    app = await _app(session, user, app_id)
    env, email = _env(environment), body.email.strip().lower()
    if not EMAIL.match(email):
        raise HTTPException(status_code=400, detail="That is not an email address.")
    rows = await _access_rows(session, app.id, env)
    if not any(r.email == email for r in rows):
        object_id = await signin.person(session, email)
        if object_id is None:
            raise HTTPException(status_code=404, detail=signin.not_found(email))
        row = CodedAppAccess(app_id=app.id, environment=env, email=email, object_id=object_id, added_by=user.id)
        session.add(row)
        _audit(session, app, "access_added", user, env=env, message=email)
        await session.commit()
        rows.append(row)
    return {"email": email, "environment": env, "status": await _apply_access(app, env, [r.object_id for r in rows])}


@router.delete("/{app_id}/access/{environment}/{email}")
async def remove_access(app_id: UUID, environment: str, email: str, session: DbSession, user: CurrentActiveUser):
    await _require(user, "deploy_coded_apps")
    app = await _app(session, user, app_id)
    env, email = _env(environment), email.strip().lower()
    rows = await _access_rows(session, app.id, env)
    gone = [r for r in rows if r.email == email]
    if not gone:
        raise HTTPException(status_code=404, detail=f"{email} is not on the {env} access list.")
    await session.delete(gone[0])
    _audit(session, app, "access_removed", user, env=env, message=email)
    await session.commit()
    rest = [r.object_id for r in rows if r.email != email]
    return {"removed": email, "environment": env, "status": await _apply_access(app, env, rest)}


# ----------------------------------------------------------------------------- start / stop (4.1)
async def _live_deployment(session, app: CodedApp, env: str) -> CodedAppDeployment | None:
    return (await session.exec(select(CodedAppDeployment).where(
        CodedAppDeployment.app_id == app.id, CodedAppDeployment.environment == env,
        CodedAppDeployment.status.in_(LIVE)).order_by(CodedAppDeployment.created_at.desc()))).first()


@router.post("/{app_id}/environments/{environment}/{action}")
async def start_stop(app_id: UUID, environment: str, action: str, session: DbSession, user: CurrentActiveUser):
    """Stop (pause) or start every part of the app in one environment. A stopped app costs nothing and keeps
    its version, settings and URL; starting brings back exactly what ran."""
    await _require(user, "deploy_coded_apps")
    if action not in ("start", "stop"):
        raise HTTPException(status_code=404, detail="Not Found")
    app = await _app(session, user, app_id)
    env = _env(environment)
    dep = await _live_deployment(session, app, env)
    if dep is None:
        raise HTTPException(status_code=404, detail=f"Nothing runs in {env.upper()}.")
    rg = azure.config().rg
    listing = await azure.arm("GET", f"{rg}/providers/Microsoft.App/containerApps")
    parts = [ca["name"] for ca in listing.get("value", [])
             if ca.get("tags", {}).get("helix-app-id") == str(app.id) and ca.get("tags", {}).get("helix-env") == env]
    for name in parts:
        await azure.arm("POST", f"{rg}/providers/Microsoft.App/containerApps/{name}/{action}")
    from agentcore.api import coded_agents

    if action == "stop":   # its triggers wait too, rather than hand events to a stopped agent
        await coded_agents.stop_triggers(app.id, env)
    else:
        await coded_agents.start_triggers(app.id, env)
    dep.status = "paused" if action == "stop" else "running"
    session.add(dep)
    _audit(session, app, "stopped" if action == "stop" else "started", user, env=env, parts=parts)
    await session.commit()
    return {"environment": env, "status": dep.status, "parts": parts}


# ----------------------------------------------------------------------------- PROD promotion (4.1)
class PromoteIn(BaseModel):
    version: int | None = None                           # default: the version live in UAT
    justification: str | None = Field(default=None, max_length=2000)
    emails: list[str] | None = None                      # who may open it in PROD; default: the UAT access list


async def _prod_direct(session, user, app: CodedApp) -> bool:
    """Who releases to PROD without a request, as for agents (api/publish.py ADMIN_ROLES): root, the organisation's
    super admin (`_app` already limits them to their organisations), and the admin of the app's department."""
    from agentcore.services.auth.dept_admin import scopes_administered_by

    role = normalize_role(getattr(user, "role", None))
    if role in ("root", "super_admin"):
        return True
    return (role == "department_admin" and app.dept_id is not None
            and app.dept_id in set(await scopes_administered_by(session, user.id)))


async def _approver(session, app: CodedApp, requester) -> UUID:
    """The approvers of agent promotion: the department admin, else the organisation's super admin.
    An admin's own request goes to the next admin up; with nobody above, to themselves (an admin's agent
    promotion needs no one else either), still recorded and decided in Review & Approval."""
    from agentcore.api.approvals import _resolve_department_admin_user_id, _resolve_super_admin_user_id

    try:
        admin = await _resolve_department_admin_user_id(session=session, dept_id=app.dept_id, requested_by=requester.id)
    except HTTPException:
        admin = None
    if admin and admin != requester.id:
        return admin
    for exclude in (requester.id, None):   # someone else if there is one, else the super admin themselves
        try:
            return await _resolve_super_admin_user_id(session=session, org_id=app.org_id, exclude_user_id=exclude)
        except HTTPException:
            continue
    if admin:
        return admin
    raise HTTPException(status_code=400, detail="Nobody can approve this: the app's department has no "
                                                "department admin and its organisation no super admin.")


async def _prod_access(session, app: CodedApp, emails: list[str] | None) -> list[dict]:
    """[{email, object_id}] for PROD: the given people, or by default everyone on the UAT list."""
    if emails is None:
        return [{"email": a.email, "object_id": a.object_id} for a in await _access_rows(session, app.id, "uat")]
    known = {a.email: a.object_id for a in (await session.exec(select(CodedAppAccess).where(
        CodedAppAccess.app_id == app.id))).all()}
    out = []
    for email in dict.fromkeys(e.strip().lower() for e in emails if e.strip()):
        if not EMAIL.match(email):
            raise HTTPException(status_code=400, detail=f"{email} is not an email address.")
        object_id = known.get(email) or await signin.person(session, email)
        if object_id is None:
            raise HTTPException(status_code=404, detail=signin.not_found(email))
        out.append({"email": email, "object_id": object_id})
    return out


async def _evals_gate(app: CodedApp, version: CodedAppVersion) -> None:
    """PROD gate (plan 6.5): the evals, run against what UAT runs now (the version being promoted), must pass."""
    lines: list[str] = []
    try:
        await pipeline.start_and_wait(f"{app.name}-evals-uat", pipeline.EVALS_TIMEOUT, lines.append)
    except azure.AzureError as exc:
        if exc.status == 404:
            raise HTTPException(status_code=400, detail=f"v{version.number} declares evals but they are not set up "
                                                        "in UAT: deploy it to UAT again.") from exc
        raise
    except pipeline.Failed as exc:
        raise HTTPException(status_code=400, detail={
            "message": f"v{version.number}'s evals failed against UAT, so it cannot go to PROD",
            "errors": str(exc).splitlines()}) from exc


async def _vulnerability_gate(version: CodedAppVersion, services: list[CodedAppService]) -> None:
    """PROD gate (plan 4.3): no image may carry a CRITICAL vulnerability that has a fix. Scans run in parallel."""
    images = [f"{s.image.rsplit(':', 1)[0]}@{s.image_digest}" for s in services]
    results = await asyncio.gather(*(pipeline.scan(i, lambda _line: None) for i in images), return_exceptions=True)
    if broken := [f"{s.name}: {r}" for s, r in zip(services, results) if isinstance(r, BaseException)]:
        raise HTTPException(status_code=503, detail={"message": "The vulnerability scan could not run; try again.",
                                                     "errors": broken})
    if blocked := [f"{s.name}: {f}" for s, r in zip(services, results) for f in r]:
        raise HTTPException(status_code=400, detail={
            "message": f"v{version.number} has critical vulnerabilities with a fix: update the base image or "
                       "packages, deploy to UAT, then promote again", "errors": blocked})


@router.post("/{app_id}/promotions", status_code=201)
async def promote(app_id: UUID, body: PromoteIn, session: DbSession, user: CurrentActiveUser):
    """Ask to run the version live in UAT in PROD. Checked now, so approvers never approve what cannot deploy."""
    from agenthelix.spec import Manifest

    await _require(user, "promote_coded_apps")
    app = await _app(session, user, app_id)
    uat = await _live_deployment(session, app, "uat")
    version = await session.get(CodedAppVersion, uat.version_id) if uat else None
    if version is None or (body.version and body.version != version.number):
        live = f"v{version.number}" if version else "nothing"
        raise HTTPException(status_code=400, detail=f"Only the version live in UAT can go to PROD, and UAT runs {live}. "
                                                    "Deploy the version you want to UAT and test it first.")
    waiting = (await _pending(session, [app.id])).get(app.id)
    if waiting:
        raise HTTPException(status_code=409, detail=f"v{waiting['version']} is already waiting for approval.")
    prod = await _live_deployment(session, app, "prod")
    if prod and prod.version_id == version.id:
        raise HTTPException(status_code=409, detail=f"v{version.number} already runs in PROD.")

    manifest = Manifest.model_validate(version.manifest)
    services = [s for s in (await session.exec(select(CodedAppService).where(
        CodedAppService.version_id == version.id, CodedAppService.status == "built"))).all() if s.image_digest]
    built = {s.name: s.image_digest for s in services}
    parts = pipeline.built_parts(manifest)
    if set(parts) - set(built):
        raise HTTPException(status_code=400, detail=f"v{version.number} has parts without a tested image; "
                                                    "deploy it to UAT again.")
    have = {r.name for r in (await session.exec(select(CodedAppSecretRef).where(
        CodedAppSecretRef.app_id == app.id, CodedAppSecretRef.environment == "prod"))).all()}
    if missing := sorted(set(manifest.secrets) - have):
        raise HTTPException(status_code=400, detail=f"Set these PROD secrets first: {', '.join(missing)} "
                                                    "(helix secrets set <name> --env prod).")
    with tempfile.TemporaryDirectory(prefix="helix-promote-") as tmp:   # PROD turns rule warnings into errors
        archive, root = Path(tmp) / "source.tar.gz", Path(tmp) / "src"
        await azure.download_blob(version.source_ref, str(archive))
        pipeline.unpack(archive, root)
        if errors := pipeline.check(root, "prod"):
            raise HTTPException(status_code=400, detail={"message": f"v{version.number} does not meet the PROD rules",
                                                         "errors": errors})
    if os.getenv("CODED_APPS_PROD_SCAN", "true").strip().lower() not in ("0", "false", "no", "off"):
        await _vulnerability_gate(version, [s for s in services if s.name in parts])
    if manifest.evals and "prod" in manifest.evals.required_for:
        await _evals_gate(app, version)

    org_wide = await _prod_binding_problems(session, app)   # refuses when a binding cannot go to PROD
    direct = await _prod_direct(session, user, app) and (not org_wide or _super(user))
    if direct:
        approver = user.id
    elif org_wide:   # decision P2-4: an organisation-wide resource in PROD is the super admin's call
        from agentcore.api.approvals import _resolve_super_admin_user_id

        approver = await _resolve_super_admin_user_id(session=session, org_id=app.org_id) or await _approver(
            session, app, user)
    else:
        approver = await _approver(session, app, user)
    request = CodedAppPromotion(app_id=app.id, version_id=version.id, org_id=app.org_id, dept_id=app.dept_id,
                                digests={n: built[n] for n in parts},
                                access=await _prod_access(session, app, body.emails),
                                justification=(body.justification or "").strip() or None,
                                requested_by=user.id, request_to=approver)
    if direct:   # admins release to PROD without approval, as for agents; the request stays as the record
        request.decision, request.reviewed_by = "approved", user.id
        request.reviewed_at = datetime.now(timezone.utc)
        request.comments = "Released directly by an admin (no approval needed, as for agents)."
        dep = await _release(session, user, app, version, request)
        session.add(request)
        _audit(session, app, "promotion_direct", user, env="prod", version=version.number,
               message=request.justification, access=[a["email"] for a in request.access])
        await session.commit()
        await bindings.forget()   # the PROD bindings changed
        pipeline.start(dep.id)
        return {"id": str(request.id), "version": version.number, "status": "approved", "direct": True,
                "deployment_id": str(dep.id), "approver": None}
    session.add(request)
    _audit(session, app, "promotion_requested", user, env="prod", version=version.number,
           message=request.justification, access=[a["email"] for a in request.access])
    await session.flush()
    await upsert_approval_notification(session, recipient_user_id=request.request_to,
                                       entity_type="coded_app_request", entity_id=str(request.id),
                                       title=f"{app.name} v{version.number} is waiting for PROD approval")
    await session.commit()
    approver = await session.get(User, request.request_to)
    return {"id": str(request.id), "version": version.number, "status": "pending",
            "approver": getattr(approver, "email", None) or getattr(approver, "username", None)}


@router.get("/{app_id}/promotions")
async def promotions(app_id: UUID, session: DbSession, user: CurrentActiveUser):
    await _require(user, "view_coded_apps")
    app = await _app(session, user, app_id)
    rows = (await session.exec(select(CodedAppPromotion, CodedAppVersion.number)
                               .join(CodedAppVersion, CodedAppVersion.id == CodedAppPromotion.version_id)
                               .where(CodedAppPromotion.app_id == app.id)
                               .order_by(CodedAppPromotion.requested_at.desc()).limit(20))).all()
    return [{"id": str(p.id), "version": n, "status": p.decision or "pending", "justification": p.justification,
             "comments": p.comments, "access": [a["email"] for a in p.access], "requested_at": _iso(p.requested_at),
             "reviewed_at": _iso(p.reviewed_at), "deployment_id": str(p.deployment_id) if p.deployment_id else None}
            for p, n in rows]


# ----------------------------------------------------------------------------- deciding, from Review & Approval
async def _may_decide(session, user, request: CodedAppPromotion) -> bool:
    """Who acts on an agent promotion: the routed approver, the organisation's designated super admin, or root."""
    from agentcore.api.approvals import _designated_super_admin_org_ids

    if normalize_role(getattr(user, "role", None)) == "root" or request.request_to == user.id:
        return True
    return request.org_id in await _designated_super_admin_org_ids(session, user)


async def approval_rows(session, user) -> list:
    """(promotion, app, version number) this person may decide or follow, for the Review & Approval list."""
    from agentcore.api.approvals import _designated_super_admin_org_ids

    query = (select(CodedAppPromotion, CodedApp, CodedAppVersion.number)
             .join(CodedApp, CodedApp.id == CodedAppPromotion.app_id)
             .join(CodedAppVersion, CodedAppVersion.id == CodedAppPromotion.version_id)
             .order_by(CodedAppPromotion.requested_at.desc()))
    if normalize_role(getattr(user, "role", None)) != "root":
        orgs = await _designated_super_admin_org_ids(session, user)
        query = query.where((CodedAppPromotion.request_to == user.id)
                            | CodedAppPromotion.org_id.in_(orgs or {UUID(int=0)}))
    return (await session.exec(query)).all()


async def decide(session, user, request_id: str, approve: bool, comments: str) -> dict | None:
    """Approve or reject a PROD promotion. None when the id is not one (the caller tries its other kinds)."""
    try:
        request = await session.get(CodedAppPromotion, UUID(request_id))
    except ValueError:
        return None
    if request is None:
        return None
    if not await _may_decide(session, user, request):
        raise HTTPException(status_code=403, detail="Not allowed to act on this approval")
    if request.decision is not None:
        raise HTTPException(status_code=400, detail=f"This request was already {request.decision}.")
    if not (comments or "").strip():
        raise HTTPException(status_code=400, detail="Either comments or attachments are required for approval"
                            if approve else "A reason is required to reject")
    app = await session.get(CodedApp, request.app_id)
    version = await session.get(CodedAppVersion, request.version_id)
    request.decision = "approved" if approve else "rejected"
    request.reviewed_by, request.reviewed_at = user.id, datetime.now(timezone.utc)
    request.comments = comments.strip()
    dep = await _release(session, user, app, version, request) if approve else None
    session.add(request)
    _audit(session, app, f"promotion_{request.decision}", user, env="prod", version=version.number,
           message=request.comments)
    if request.requested_by:
        await upsert_approval_notification(
            session, recipient_user_id=request.requested_by, entity_type="coded_app_request_result",
            entity_id=str(request.id), title=f"{app.name} v{version.number} was {request.decision} for PROD")
    await session.commit()
    if dep is not None:
        await bindings.forget()   # the PROD bindings changed
        pipeline.start(dep.id)
    return {"message": f"{app.name} v{version.number} approved: deploying to PROD" if approve
            else f"{app.name} v{version.number} rejected; PROD is unchanged",
            "status": request.decision, "deployment_id": str(dep.id) if dep else None}


def _super(user) -> bool:
    return normalize_role(getattr(user, "role", None)) in ("root", "super_admin")


async def _verdict(session, app, row: CodedAppBinding, stage: str) -> tuple[str | None, bool, str | None]:
    """Whether a binding can serve `stage` now: why not (or None), whether its resource is shared with the whole
    organisation, and the stage's own copy of a knowledge base or graph. The PROD gate and the policy simulation ask."""
    from agentcore.services.database.models.connector_catalogue.model import ConnectorCatalogue
    from agentcore.services.database.models.vector_db_catalogue.model import VectorDBCatalogue
    from agentcore.services.mcp_service_client import get_mcp_server_via_service

    name = stage.upper()
    if row.resource_type == "mcp":
        server = await get_mcp_server_via_service(row.resource_id)
        reason = "it no longer exists" if server is None else {
            "not_visible": "it is no longer shared with this app",
            "wrong_stage": f"it is not offered in {name}"}.get(bindings.mcp_refusal(server, app, stage) or "")
        return reason, bool(not reason and bindings.org_wide(server)), None
    if row.resource_type == "connector":
        connector = await session.get(ConnectorCatalogue, UUID(row.resource_id))
        reason = "it no longer exists" if connector is None else {
            "not_visible": "it is no longer shared with this app",
            "not_connected": "it is not connected"}.get(bindings.connector_refusal(connector, app) or "")
        return reason, bool(not reason and connector.visibility != "private"
                            and connector.public_scope == "organization"), None
    if row.resource_type == "agent":
        release = await bindings.live_release(session, UUID(row.resource_id), stage)
        reason = {"not_released": f"it has no live {name} release",
                  "not_visible": f"its {name} release is not shared with this app"}.get(
            bindings.agent_refusal(release, app) or "")
        return reason, bool(not reason and str(getattr(release.visibility, "value",
                                                        release.visibility)).upper() == "PUBLIC"), None
    if row.resource_type in ("vector_db", "graph"):
        if row.stage == stage:
            entry, missing = await session.get(VectorDBCatalogue, UUID(row.resource_id)), "it no longer exists"
        else:
            entry = (await session.exec(select(VectorDBCatalogue).where(
                VectorDBCatalogue.source_entry_id == UUID(row.resource_id), VectorDBCatalogue.environment == stage)
                .order_by(VectorDBCatalogue.created_at.desc()))).first()
            missing = (f"it has no {name} copy yet (it gets one when the agent that owns it is released to "
                       f"{name})")
        if entry is None:
            return missing, False, None
        reason = {"not_visible": f"its {name} copy belongs to another department"}.get(
            bindings.store_refusal(entry, app, stage) or "")
        return reason, False, str(entry.id)
    return None, False, None   # a context product: Context Helix checks the grant itself


async def _prod_plan(session, app: CodedApp) -> tuple[bool, dict]:
    """The PROD gate for bindings (SDK plan, Phases 2-3). Refuses when a UAT binding cannot serve PROD. Returns
    whether one is shared with the whole organisation (so the promotion is the super admin's call, decision P2-4),
    and the PROD resource for each binding whose PROD copy differs (knowledge bases and graphs: their PROD copy)."""
    problems, org_wide, prod_ids = [], False, {}
    for row in await bindings.live(session, app.id, "uat"):
        reason, shared, copy = await _verdict(session, app, row, "prod")
        org_wide = org_wide or shared
        if copy:
            prod_ids[row.id] = copy
        if reason:
            problems.append(f"{bindings.KINDS[row.resource_type]} {row.resource_name}: {reason}")
    if problems:
        raise HTTPException(status_code=409, detail={"message": "These bindings cannot go to PROD; unbind them or "
                                                                "fix them first.", "errors": problems})
    return org_wide, prod_ids


async def _prod_binding_problems(session, app: CodedApp) -> bool:
    return (await _prod_plan(session, app))[0]


async def _guardrail_versions(session, app: CodedApp) -> list[tuple]:
    """(id, name, active version id) of every guardrail the app may use: what PROD runs until the next promotion."""
    from agentcore.api.coded_app_llm import _guardrail_usable
    from agentcore.services.database.models.guardrail_catalogue.model import GuardrailCatalogue
    from agentcore.services.database.models.guardrail_version.model import GuardrailVersion

    pins = []
    for guard in (await session.exec(select(GuardrailCatalogue))).all():
        if not _guardrail_usable(guard, app):
            continue
        version = (await session.exec(select(GuardrailVersion.id).where(
            GuardrailVersion.guardrail_id == guard.id, GuardrailVersion.is_active.is_(True))
            .order_by(GuardrailVersion.version_number.desc()).limit(1))).first()
        if version is not None:
            pins.append((guard.id, guard.name, version))
    return pins


async def _bindings_to_prod(session, user, app: CodedApp) -> None:
    """Copy the app's UAT bindings to PROD as the promotion is approved, pinning each context product to the version
    PROD serves now (decision 5: versions move only at a promotion). PROD bindings the app no longer has in UAT end."""
    org_wide, prod_ids = await _prod_plan(session, app)
    if org_wide and not _super(user):
        raise HTTPException(status_code=403, detail="This app uses a resource shared with the whole organisation: "
                                                    "a super admin must approve its PROD release.")
    ended = await bindings.live(session, app.id, "prod")
    for old in ended:
        bindings.revoke(old, user.id)
        session.add(old)
    if ended:
        await session.flush()   # the partial unique index needs the old PROD rows ended before the new ones land
    for row in await bindings.live(session, app.id, "uat"):
        extra = {}
        if row.resource_type == "context_product":
            from agentcore.services.coded_apps import context_broker

            got = await context_broker.provision(app, "prod", row.resource_id, row.config.get("scopes") or [],
                                                 await _person(session, row.bound_by or user.id))
            extra = {k: got[k] for k in ("pinned_version", "client_id", "secret_ref")}
        session.add(CodedAppBinding(app_id=app.id, org_id=app.org_id, stage="prod", resource_type=row.resource_type,
                                    resource_id=prod_ids.get(row.id, row.resource_id),
                                    resource_name=row.resource_name, config=row.config,
                                    bound_by=row.bound_by, approved_by=user.id, **extra))
    for guard_id, name, version_id in await _guardrail_versions(session, app):   # pinned until the next promotion
        session.add(CodedAppBinding(app_id=app.id, org_id=app.org_id, stage="prod", resource_type="guardrail",
                                    resource_id=str(guard_id), resource_name=name, config={},
                                    pinned_version=str(version_id), approved_by=user.id))
    for old in ended:
        if old.resource_type == "context_product":
            try:
                await _release_context_grant(old)
            except HTTPException as exc:   # the new credential already serves; an orphan is only a cleanup task
                logger.warning("old PROD context credential {} for {} not revoked: {}", old.client_id, app.name,
                               exc.detail)


async def _release(session, user, app: CodedApp, version: CodedAppVersion,
                   request: CodedAppPromotion) -> CodedAppDeployment:
    """Deploy an approved promotion to PROD: exactly the images UAT tested. The caller commits, then starts it."""
    built = {s.name: s.image_digest for s in (await session.exec(select(CodedAppService).where(
        CodedAppService.version_id == version.id, CodedAppService.status == "built"))).all()}
    if any(built.get(n) != d for n, d in request.digests.items()):   # the invariant: PROD runs what UAT ran
        raise HTTPException(status_code=409, detail="The images differ from the ones UAT tested; ask again.")
    prod = await _live_deployment(session, app, "prod")
    if prod is not None and prod.status == "paused":
        raise HTTPException(status_code=409, detail="PROD is stopped; start it before approving.")
    busy = (await session.exec(select(CodedAppDeployment).where(
        CodedAppDeployment.app_id == app.id, CodedAppDeployment.environment == "prod",
        CodedAppDeployment.status == "deploying"))).all()
    if any(pipeline.in_progress(d.id) for d in busy):
        raise HTTPException(status_code=409, detail="A PROD deploy of this app is already running.")
    await _check_vcpu(session, app, "prod", version)
    await _bindings_to_prod(session, user, app)
    listed = {a.email for a in await _access_rows(session, app.id, "prod")}
    for person in request.access:
        if person["email"] not in listed:
            session.add(CodedAppAccess(app_id=app.id, environment="prod", email=person["email"],
                                       object_id=person["object_id"], added_by=user.id))
    dep = CodedAppDeployment(app_id=app.id, version_id=version.id, environment="prod",
                             deployed_by=request.requested_by)
    session.add(dep)
    request.deployment_id = dep.id
    return dep


# ----------------------------------------------------------------------------- operations (4.2)
class RollbackIn(BaseModel):
    environment: str = "uat"
    version: int | None = None    # default: the version that ran here before the current one


@router.post("/{app_id}/rollback", status_code=202)
async def rollback(app_id: UUID, body: RollbackIn, session: DbSession, user: CurrentActiveUser):
    """Go back to a version that already ran in this environment. No rebuild: its tested images are reused.
    In PROD the target was approved when it first went there, so rolling back needs no new request."""
    app = await _app(session, user, app_id)
    env = _env(body.environment)
    await _require(user, "promote_coded_apps" if env == "prod" else "deploy_coded_apps")
    live = await _live_deployment(session, app, env)
    if live is None:
        raise HTTPException(status_code=404, detail=f"Nothing runs in {env.upper()}.")
    if live.status == "paused":
        raise HTTPException(status_code=409, detail=f"{env.upper()} is stopped; start it first.")
    current = (await session.get(CodedAppVersion, live.version_id)).number
    ran = (await session.exec(select(CodedAppVersion.number, CodedAppVersion.id)
                              .join(CodedAppDeployment, CodedAppDeployment.version_id == CodedAppVersion.id)
                              .where(CodedAppDeployment.app_id == app.id, CodedAppDeployment.environment == env,
                                     CodedAppDeployment.status == "superseded", CodedAppVersion.number != current)
                              .order_by(CodedAppDeployment.created_at.desc()))).all()
    if body.version is not None:
        ran = [r for r in ran if r[0] == body.version]
    if not ran:
        which = f"v{body.version}" if body.version is not None else "an earlier version"
        raise HTTPException(status_code=400, detail=f"{which} has not run in {env.upper()}, so there is nothing to roll "
                                                    "back to. Deploy (or, for PROD, promote) the version instead.")
    number, version_id = ran[0]
    await _check_vcpu(session, app, env, await session.get(CodedAppVersion, version_id))
    if any(pipeline.in_progress(d.id) for d in (await session.exec(select(CodedAppDeployment).where(
            CodedAppDeployment.app_id == app.id, CodedAppDeployment.environment == env,
            CodedAppDeployment.status == "deploying"))).all()):
        raise HTTPException(status_code=409, detail=f"A deploy to {env} is already running.")
    dep = CodedAppDeployment(app_id=app.id, version_id=version_id, environment=env, deployed_by=user.id)
    session.add(dep)
    _audit(session, app, "rollback", user, env=env, version=number, message=f"from v{current} to v{number}")
    await session.commit()
    pipeline.start(dep.id)
    return {"id": str(dep.id), "version": number, "environment": env, "from": current}


@router.delete("/{app_id}")
async def delete_app(app_id: UUID, session: DbSession, user: CurrentActiveUser, confirm: str = ""):
    """Remove the app from Azure in every environment (containers, identities, secrets, images, source files,
    sign-in callbacks). The record and its audit trail stay, marked deleted; the name becomes free again."""
    await _require(user, "deploy_coded_apps")
    app = await _app(session, user, app_id)
    if confirm != app.name:
        raise HTTPException(status_code=400, detail=f"To delete, confirm with the app's name: ?confirm={app.name}")
    live = (await _live(session, [app.id])).get(app.id, {})
    if "prod" in live:
        await _require(user, "promote_coded_apps")   # taking PROD down needs the PROD permission
    deploying = (await session.exec(select(CodedAppDeployment).where(
        CodedAppDeployment.app_id == app.id, CodedAppDeployment.status == "deploying"))).all()
    if any(pipeline.in_progress(d.id) for d in deploying):
        raise HTTPException(status_code=409, detail="A deploy is running; wait for it to finish.")
    try:
        removed = await pipeline.remove(app)
        from agentcore.api import coded_agents

        await coded_agents.stop_triggers(app.id, delete=True)
    except Exception as exc:  # noqa: BLE001 -- every step is safe to repeat, so the answer is "try again"
        raise HTTPException(status_code=502, detail=f"Part of the removal failed ({exc}); nothing was marked "
                                                    "deleted, and trying again finishes it.") from exc
    now = datetime.now(timezone.utc)
    for dep in (await session.exec(select(CodedAppDeployment).where(
            CodedAppDeployment.app_id == app.id, CodedAppDeployment.status.in_((*LIVE, "deploying"))))).all():
        dep.status, dep.finished_at = "removed", dep.finished_at or now
        session.add(dep)
    for key in (await session.exec(select(CodedAppApiKey).where(
            CodedAppApiKey.app_id == app.id, CodedAppApiKey.is_active))).all():
        key.is_active = False   # its model calls stop at once
        session.add(key)
    for request in (await session.exec(select(CodedAppPromotion).where(
            CodedAppPromotion.app_id == app.id, CodedAppPromotion.decision.is_(None)))).all():
        request.decision, request.reviewed_at, request.comments = "cancelled", now, "the app was deleted"
        session.add(request)
    from agentcore.services.database.models.hitl_request.model import HITLRequest, HITLStatus

    for asked in (await session.exec(select(HITLRequest).where(
            HITLRequest.agent_id == app.id, HITLRequest.status == HITLStatus.PENDING))).all():
        asked.status = HITLStatus.CANCELLED   # nobody is waiting for these decisions any more
        session.add(asked)
    # The project link goes (a project can then be deleted); the audit trail keeps where it was.
    _audit(session, app, "deleted", user, message=f"was in {sorted(live) or 'no environment'}", removed=removed,
           project_id=str(app.project_id) if app.project_id else None)
    app.status, app.project_id, app.updated_at = "deleted", None, now
    session.add(app)
    await session.commit()
    return {"deleted": app.name, "removed": removed}


@router.get("/{app_id}/audit")
async def audit_trail(app_id: UUID, session: DbSession, user: CurrentActiveUser, limit: int = 100):
    """The app's audit trail, newest first."""
    await _require(user, "view_coded_apps")
    app = await _app(session, user, app_id)
    rows = (await session.exec(select(CodedAppAudit, User.email, User.username)
                               .outerjoin(User, User.id == CodedAppAudit.actor_id)
                               .where(CodedAppAudit.app_id == app.id)
                               .order_by(CodedAppAudit.created_at.desc()).limit(max(1, min(limit, 500))))).all()
    return [{"at": _iso(a.created_at), "action": a.action, "environment": a.environment, "version": a.version,
             "by": email or username or ("Agent Helix" if a.actor_id is None else None), "message": a.message,
             "details": a.details} for a, email, username in rows]


# ----------------------------------------------------------------------------- app keys (5.1)
@router.post("/{app_id}/keys/local")
async def local_key(app_id: UUID, request: Request, session: DbSession, user: CurrentActiveUser):
    """A key for running the app on your own machine (`helix dev`), shown once; the previous local key stops
    working. Deployed environments get theirs from Key Vault at deploy time and never see this one."""
    from agentcore.api.coded_app_llm import issue_key

    await _require(user, "deploy_coded_apps")
    app = await _app(session, user, app_id)
    key = await issue_key(session, app.id, "local", user.id)
    _audit(session, app, "key_issued", user, env="local")
    await session.commit()
    return {"key": key, "environment": "local", "base_url": f"{str(request.base_url).rstrip('/')}/api/llm/v1"}


@router.post("/{app_id}/keys/{environment}/rotate")
async def rotate_key(app_id: UUID, environment: str, session: DbSession, user: CurrentActiveUser):
    """`helix keys rotate --env <env>`: a new platform key for a deployed environment (G8, done in Phase 4).

    The old key stops working at once. The new one goes to the app's Key Vault secret, and the running services
    restart so they read it; there is a moment of refused calls while they do. PROD takes an admin over the app,
    as releasing to PROD does."""
    from agentcore.api.coded_app_llm import issue_key

    await _require(user, "deploy_coded_apps")
    app = await _app(session, user, app_id)
    env = _env(environment)
    if env == "prod" and not await _prod_direct(session, user, app):
        raise HTTPException(status_code=403, detail="Only the department admin or a super admin may rotate the PROD key.")
    live = await _live_deployment(session, app, env)
    key = await issue_key(session, app.id, env, user.id)
    await azure.set_secret(pipeline.vault_secret_name(app.id, env, pipeline.PLATFORM_KEY), key)
    _audit(session, app, "key_rotated", user, env=env)
    await session.commit()
    services = []
    if live is not None:
        version = await session.get(CodedAppVersion, live.version_id)
        services = list(((version.manifest if version else None) or {}).get("services", {}))
    restarted = await pipeline.restart_services(app, env, services) if services else []
    return {"rotated": env, "restarted": restarted, "running": live is not None}


# ----------------------------------------------------------------------------- bindings (SDK plan, Phase 2)
class BindingIn(BaseModel):
    kind: str = Field(description="mcp | context_product | connector | vector_db | graph")
    name: str = Field(min_length=1, max_length=200, description="The resource's name (or id), as the catalog shows it.")
    tools: list[str] = Field(default_factory=list, description="mcp: the tools the app may call (empty = every tool).")
    scopes: list[str] = Field(default_factory=list, description="context_product: the grant's scopes.")
    mode: str = Field("read", description="connector: read, or write (DML and Outlook send; decision 6).")
    embedding: str | None = Field(None, description="vector_db/graph: the embedding model the index was built with.")


def _binding_view(row: CodedAppBinding) -> dict:
    return {"id": str(row.id), "kind": row.resource_type, "name": row.resource_name, "resource_id": row.resource_id,
            "stage": row.stage, "tools": row.config.get("tools"), "scopes": row.config.get("scopes"),
            "mode": row.config.get("mode"), "embedding": row.config.get("embedding"),
            "pinned_version": row.pinned_version, "created_at": _iso(row.created_at),
            "bound_by": str(row.bound_by) if row.bound_by else None,
            "approved_by": str(row.approved_by) if row.approved_by else None}


async def _visible_mcp(session, user, name: str) -> dict:
    """The MCP server with this name (or id) that the developer may see, by the MCP page's rule."""
    from agentcore.api.mcp_registry import _can_access_server
    from agentcore.services.database.models.mcp_registry.model import McpRegistry
    from agentcore.services.mcp_service_client import fetch_mcp_servers_async

    named = [s for s in await fetch_mcp_servers_async(active_only=False) if name in (s.get("server_name"), str(s.get("id")))]
    org_ids, dept_pairs = await scope_memberships(session, user.id, pairs=True)
    for server in named:
        if _can_access_server(McpRegistry.model_validate(server), user, org_ids, dept_pairs):
            return server
    raise HTTPException(status_code=404, detail={"code": "not_visible",
                                                 "message": f"No MCP server '{name}' that you may use."})


async def _person(session, user_id) -> str:
    """The platform person behind an Agent Fabric user: who Helix checks a context product against."""
    person = getattr(await session.get(User, user_id), "platform_person_id", None)
    if not person:
        raise HTTPException(status_code=400, detail="This account is not linked to a platform person yet: sign in "
                                                    "again, then bind.")
    return str(person)


async def _bind_context_product(session, user, app: CodedApp, body: BindingIn) -> tuple[str, str, dict, dict]:
    """A UAT credential from Context Helix, pinned to the version UAT serves now (re-pinned only by binding again)."""
    from agentcore.services.coded_apps import context_broker

    got = await context_broker.provision(app, "uat", body.name, body.scopes, await _person(session, user.id))
    extra = {k: got[k] for k in ("pinned_version", "client_id", "secret_ref")}
    return got["product_id"], got["product_name"], {"scopes": sorted(set(body.scopes))}, extra


async def _release_context_grant(row: CodedAppBinding) -> None:
    from agentcore.services.coded_apps import context_broker

    await context_broker.release(row)


async def _visible_connector(session, user, app: CodedApp, name: str):
    """The app organisation's connector with this name (or id) that the developer may use, by the Connectors page."""
    from agentcore.api.connector_catalogue import _can_access_connector
    from agentcore.services.database.models.connector_catalogue.model import ConnectorCatalogue

    rows = (await session.exec(select(ConnectorCatalogue).where(ConnectorCatalogue.org_id == app.org_id))).all()
    org_ids, dept_pairs = await scope_memberships(session, user.id, pairs=True)
    for row in rows:
        if name in (row.name, str(row.id)) and _can_access_connector(row, user, org_ids, dept_pairs):
            return row
    raise HTTPException(status_code=404, detail={"code": "not_visible",
                                                 "message": f"No connector '{name}' that you may use."})


async def _visible_store(session, user, app: CodedApp, name: str, graph: bool, stage: str = "uat"):
    """The knowledge base (vector index) or graph with this name (or id) at `stage` that the developer may see, by the
    vector-DB catalogue page's rule."""
    from sqlalchemy import or_

    from agentcore.api.vector_db_catalogue import _visibility_filters
    from agentcore.services.database.models.vector_db_catalogue.model import VectorDBCatalogue

    query = select(VectorDBCatalogue).where(VectorDBCatalogue.org_id == app.org_id,
                                            VectorDBCatalogue.environment == stage,
                                            (VectorDBCatalogue.provider == bindings.GRAPH_PROVIDER) if graph
                                            else (VectorDBCatalogue.provider != bindings.GRAPH_PROVIDER))
    if filters := await _visibility_filters(session, user):
        query = query.where(or_(*filters))
    for row in (await session.exec(query)).all():
        if name in (row.name, str(row.id), row.index_name):
            return row
    kind = "knowledge graph" if graph else "knowledge base"
    raise HTTPException(status_code=404, detail={"code": "not_visible",
                                                 "message": f"No {kind} '{name}' in {stage.upper()} that you may see."})


async def _visible_agent(session, user, app: CodedApp, name: str):
    """The app organisation's agent with this name (or id) whose UAT release the developer may chat with."""
    from agentcore.api.orchestrator import _user_can_access_deployment
    from agentcore.services.database.models.agent.model import Agent

    for agent in (await session.exec(select(Agent).where(Agent.org_id == app.org_id))).all():
        if name not in (agent.name, str(agent.id)):
            continue
        release = await bindings.live_release(session, agent.id, "uat")
        if release is not None and await _user_can_access_deployment(session, user, release):
            return agent, release
    raise HTTPException(status_code=404, detail={"code": "not_visible", "message": (
        f"No agent '{name}' with a live UAT release that you may use.")})


async def _embedding_for(session, app: CodedApp, wanted: str | None, required: bool) -> str | None:
    """An embedding model the app may use (queries are embedded with the model the index was built with)."""
    from agentcore.api.coded_app_llm import _models

    if not wanted:
        if required:
            raise HTTPException(status_code=400, detail="Say which embedding model built this index (--embedding).")
        return None
    names = {m.display_name: m.display_name for m in await _models(session, app, "uat", "embedding")}
    names |= {m.model_name: m.display_name for m in await _models(session, app, "uat", "embedding")}
    if wanted not in names:
        raise HTTPException(status_code=400, detail=f"'{wanted}' is not an embedding model this app may use. "
                                                    f"Available: {', '.join(sorted(set(names.values()))) or 'none'}.")
    return names[wanted]


@router.get("/{app_id}/bindings")
async def list_bindings(app_id: UUID, session: DbSession, user: CurrentActiveUser):
    await _require(user, "view_coded_apps")
    app = await _app(session, user, app_id)
    rows = (await session.exec(select(CodedAppBinding).where(CodedAppBinding.app_id == app.id,
                                                             CodedAppBinding.revoked_at.is_(None))
                               .order_by(CodedAppBinding.stage, CodedAppBinding.resource_name))).all()
    return [_binding_view(r) for r in rows]


@router.post("/{app_id}/bindings", status_code=201)
async def bind(app_id: UUID, body: BindingIn, session: DbSession, user: CurrentActiveUser):
    """Let the app use a resource in local, DEV and UAT runs (`helix bind`). The developer must see the resource,
    and it must be shared with the app's department or organisation. PROD gets it with the next approved promotion."""
    await _require(user, "deploy_coded_apps")
    app = await _app(session, user, app_id)
    if body.kind not in bindings.KINDS:
        raise HTTPException(status_code=400, detail=f"kind must be one of {', '.join(bindings.KINDS)}")
    if body.kind == "mcp":
        server = await _visible_mcp(session, user, body.name)
        if reason := bindings.mcp_refusal(server, app, "uat"):
            raise HTTPException(status_code=403, detail={"code": reason, "message": (
                f"The MCP server '{server['server_name']}' is not shared with this app's department or organisation"
                if reason == "not_visible" else f"The MCP server '{server['server_name']}' is not available in UAT")})
        resource_id, name, config = str(server["id"]), server["server_name"], {"tools": sorted(set(body.tools))}
        extra = {}
    elif body.kind == "context_product":
        resource_id, name, config, extra = await _bind_context_product(session, user, app, body)
    elif body.kind == "agent":
        agent, release = await _visible_agent(session, user, app, body.name)
        if reason := bindings.agent_refusal(release, app):
            raise HTTPException(status_code=403, detail={"code": reason, "message": (
                f"The agent '{agent.name}' is not shared with this app's department")})
        resource_id, name, config, extra = str(agent.id), agent.name, {}, {}
    elif body.kind == "connector":
        if body.mode not in ("read", "write"):
            raise HTTPException(status_code=400, detail="mode must be read or write")
        row = await _visible_connector(session, user, app, body.name)
        if reason := bindings.connector_refusal(row, app):
            raise HTTPException(status_code=403, detail={"code": reason, "message": (
                f"The connector '{row.name}' is not shared with this app's department or organisation"
                if reason == "not_visible" else f"The connector '{row.name}' is not connected")})
        resource_id, name, config, extra = str(row.id), row.name, {"mode": body.mode}, {}
    else:
        row = await _visible_store(session, user, app, body.name, graph=body.kind == "graph")
        if reason := bindings.store_refusal(row, app, "uat"):
            raise HTTPException(status_code=403, detail={"code": reason, "message": (
                f"'{row.name}' belongs to another department")})
        embedding = await _embedding_for(session, app, body.embedding, required=body.kind == "vector_db")
        resource_id, name, config, extra = str(row.id), row.name, {"embedding": embedding}, {}
    current = next((r for r in await bindings.live(session, app.id, "uat", body.kind) if r.resource_id == resource_id),
                   None)
    replaced = None
    if current is not None and extra:   # its old credential is revoked once the new one is saved
        replaced = SimpleNamespace(client_id=current.client_id, secret_ref=current.secret_ref,
                                   org_id=current.org_id)
    if current is not None:   # binding again changes what the app may do with it (and re-pins a context product)
        current.config, current.bound_by = config, user.id
        for field, value in extra.items():
            setattr(current, field, value)
        row = current
    else:
        row = CodedAppBinding(app_id=app.id, org_id=app.org_id, stage="uat", resource_type=body.kind,
                              resource_id=resource_id, resource_name=name, config=config, bound_by=user.id, **extra)
    session.add(row)
    _audit(session, app, "bound", user, env="uat", message=f"{bindings.KINDS[body.kind]} {name}", **config)
    await session.commit()
    await bindings.forget()
    if replaced is not None:
        await _release_context_grant(replaced)
    return _binding_view(row)


@router.delete("/{app_id}/bindings/{binding_id}")
async def unbind(app_id: UUID, binding_id: UUID, session: DbSession, user: CurrentActiveUser):
    """Stop the app using a resource. The next call is refused. A PROD binding takes an admin over the app."""
    await _require(user, "deploy_coded_apps")
    app = await _app(session, user, app_id)
    row = await session.get(CodedAppBinding, binding_id)
    if row is None or row.app_id != app.id or row.revoked_at is not None:
        raise HTTPException(status_code=404, detail="No such binding.")
    if row.stage == "prod" and not await _prod_direct(session, user, app):
        raise HTTPException(status_code=403, detail="Only the department admin or a super admin may remove a PROD "
                                                    "binding.")
    if row.resource_type == "context_product":
        await _release_context_grant(row)
    bindings.revoke(row, user.id)
    session.add(row)
    _audit(session, app, "unbound", user, env=row.stage, message=f"{bindings.LABELS[row.resource_type]} "
                                                                 f"{row.resource_name}")
    await session.commit()
    await bindings.forget()
    return {"removed": _binding_view(row)}


@router.get("/{app_id}/policy")
async def policy(app_id: UUID, session: DbSession, user: CurrentActiveUser, environment: str = "uat",
                 project: UUID | None = None):
    """Policy simulation (SDK plan, Phase 5): what the app may use in `environment` -- its models, guardrails and
    each binding, with the reason the gateway would refuse it -- as it stands, or as if it moved to `project` (one
    you may move it to). For PROD, also whether the next promotion would pass and who must approve it. Writes
    nothing."""
    from agentcore.api.coded_app_llm import _guardrail_usable, _models
    from agentcore.services.database.models.guardrail_catalogue.model import GuardrailCatalogue

    await _require(user, "view_coded_apps")
    app = await _app(session, user, app_id)
    stage = bindings.stage_of(_env(environment))
    if project is not None:
        target = await _usable_project(session, user, await _orgs(session, user), project)
        if target.org_id not in (None, app.org_id):
            raise HTTPException(status_code=400, detail="That project belongs to another organisation.")
        app = SimpleNamespace(**(app.model_dump() | {"dept_id": target.dept_id}))
    rows = []
    for row in await bindings.live(session, app.id, stage):
        reason = (await _verdict(session, app, row, stage))[0]
        rows.append({"kind": row.resource_type, "name": row.resource_name, "allowed": reason is None,
                     "reason": reason})
    out = {"environment": environment, "dept_id": str(app.dept_id) if app.dept_id else None,
           "models": [m.display_name for m in await _models(session, app, stage, "llm")],
           "embeddings": [m.display_name for m in await _models(session, app, stage, "embedding")],
           "guardrails": sorted(g.name for g in (await session.exec(select(GuardrailCatalogue))).all()
                                if _guardrail_usable(g, app)),
           "bindings": rows}
    if stage == "prod":
        try:
            org_wide = (await _prod_plan(session, app))[0]
            out["promotion"] = {"allowed": True, "needs_super_admin": org_wide}
        except HTTPException as exc:
            out["promotion"] = {"allowed": False, "errors": exc.detail["errors"]}
    return out


# ----------------------------------------------------------------------------- kill switch: one app; daily quotas
async def _admin_over(session, user, app_id: UUID) -> CodedApp:
    await _require(user, "view_coded_apps")
    app = await _app(session, user, app_id)
    if not await _prod_direct(session, user, app):
        raise HTTPException(status_code=403, detail="Only the department admin or a super admin can do this.")
    return app


@router.post("/{app_id}/suspend")
async def suspend_app(app_id: UUID, session: DbSession, user: CurrentActiveUser):
    """The kill switch for one app: every gateway call with its keys or tokens is refused at once. Its containers
    keep running but can reach nothing on the platform. Resume undoes it."""
    app = await _admin_over(session, user, app_id)
    if app.status != "suspended":
        app.status, app.updated_at = "suspended", datetime.now(timezone.utc)
        session.add(app)
        _audit(session, app, "suspended", user, message="every platform call refused until resumed")
        await session.commit()
    return {"id": str(app.id), "status": app.status}


@router.post("/{app_id}/resume")
async def resume_app(app_id: UUID, session: DbSession, user: CurrentActiveUser):
    app = await _admin_over(session, user, app_id)
    if app.status == "suspended":
        app.status, app.updated_at = "active", datetime.now(timezone.utc)
        session.add(app)
        _audit(session, app, "resumed", user)
        await session.commit()
    return {"id": str(app.id), "status": app.status}


class QuotaIn(BaseModel):
    #: Gateway calls a day (UTC); None removes the cap.
    daily_quota: int | None = Field(None, ge=1, le=10_000_000)


@router.get("/{app_id}/quota")
async def get_quota(app_id: UUID, session: DbSession, user: CurrentActiveUser):
    """The app's daily cap and each binding's, with today's use (UTC)."""
    from agentcore.api.coded_app_llm import _count_today

    await _require(user, "view_coded_apps")
    app = await _app(session, user, app_id)
    rows = await bindings.live(session, app.id, "uat") + await bindings.live(session, app.id, "prod")
    return {"daily_quota": app.daily_quota, "used_today": await _count_today(f"app:{app.id}", add=False),
            "bindings": [{"id": str(r.id), "kind": r.resource_type, "name": r.resource_name, "stage": r.stage,
                          "daily_quota": (r.config or {}).get("daily_quota"),
                          "used_today": await _count_today(f"binding:{r.id}", add=False)}
                         for r in rows if r.resource_type != "guardrail"],
            "may_edit": await _prod_direct(session, user, app)}


@router.put("/{app_id}/quota")
async def set_quota(app_id: UUID, body: QuotaIn, session: DbSession, user: CurrentActiveUser):
    app = await _admin_over(session, user, app_id)
    app.daily_quota, app.updated_at = body.daily_quota, datetime.now(timezone.utc)
    session.add(app)
    _audit(session, app, "quota_set", user, message=f"daily quota {body.daily_quota or 'removed'}")
    await session.commit()
    return {"id": str(app.id), "daily_quota": app.daily_quota}


@router.put("/{app_id}/bindings/{binding_id}/quota")
async def set_binding_quota(app_id: UUID, binding_id: UUID, body: QuotaIn, session: DbSession,
                            user: CurrentActiveUser):
    app = await _admin_over(session, user, app_id)
    row = await session.get(CodedAppBinding, binding_id)
    if row is None or row.app_id != app.id or row.revoked_at is not None:
        raise HTTPException(status_code=404, detail="No such binding.")
    config = dict(row.config or {})
    if body.daily_quota:
        config["daily_quota"] = body.daily_quota
    else:
        config.pop("daily_quota", None)
    row.config = config
    session.add(row)
    _audit(session, app, "quota_set", user, env=row.stage,
           message=f"daily quota {body.daily_quota or 'removed'} for {bindings.LABELS[row.resource_type]} "
                   f"{row.resource_name}")
    await session.commit()
    await bindings.forget()
    return {"id": str(row.id), "daily_quota": config.get("daily_quota")}


# ----------------------------------------------------------------------------- traces (5.2)
@router.get("/{app_id}/traces")
async def traces(app_id: UUID, session: DbSession, user: CurrentActiveUser, environment: str | None = None,
                 limit: int = 50):
    """The app's latest traces, one row each: its root span, when, how long, how many spans and tokens."""
    from agentcore.services.database.models.coded_app.model import CodedAppTraceSpan as Span

    await _require(user, "view_coded_apps")
    app = await _app(session, user, app_id)
    query = (select(Span.trace_id, func.min(Span.started_at), func.count(),
                    func.sum(func.coalesce(Span.prompt_tokens, 0) + func.coalesce(Span.completion_tokens, 0)),
                    func.sum(case((Span.status == "error", 1), else_=0)), func.min(Span.environment))
             .where(Span.app_id == app.id).group_by(Span.trace_id)
             .order_by(func.min(Span.started_at).desc()).limit(max(1, min(limit, 200))))
    if environment:
        query = query.where(Span.environment == ("local" if environment == "local" else _env(environment)))
    rows = (await session.exec(query)).all()
    roots = {s.trace_id: s for s in (await session.exec(select(Span).where(
        Span.app_id == app.id, Span.trace_id.in_([r[0] for r in rows]), Span.parent_id.is_(None)))).all()}
    # A trace's status is its root's: a failed step the agent recovered from shows in `errors`, not as a failure.
    return [{"trace_id": tid, "name": roots[tid].name if tid in roots else "(no root span)",
             "started_at": _iso(start), "duration_ms": roots[tid].duration_ms if tid in roots else None,
             "spans": count, "tokens": int(tokens or 0), "errors": int(errors or 0),
             "status": roots[tid].status if tid in roots else ("error" if errors else "ok"), "environment": env}
            for tid, start, count, tokens, errors, env in rows]


@router.get("/{app_id}/traces/{trace_id}")
async def trace_spans(app_id: UUID, trace_id: str, session: DbSession, user: CurrentActiveUser):
    from agentcore.services.database.models.coded_app.model import CodedAppTraceSpan as Span

    await _require(user, "view_coded_apps")
    app = await _app(session, user, app_id)
    spans = (await session.exec(select(Span).where(Span.app_id == app.id, Span.trace_id == trace_id)
                                .order_by(Span.started_at))).all()
    if not spans:
        raise HTTPException(status_code=404, detail="No such trace.")
    return [{"span_id": s.span_id, "parent_id": s.parent_id, "name": s.name, "kind": s.kind, "status": s.status,
             "started_at": _iso(s.started_at), "duration_ms": s.duration_ms, "input": s.input, "output": s.output,
             "model": s.model, "prompt_tokens": s.prompt_tokens, "completion_tokens": s.completion_tokens,
             "attributes": s.attributes} for s in spans]


# ----------------------------------------------------------------------------- AI usage (5.4)
@router.get("/{app_id}/usage")
async def ai_usage(app_id: UUID, session: DbSession, user: CurrentActiveUser, days: int = 30,
                   environment: str | None = None):
    """What the app spent through the LLM gateway: totals, per model and per day, plus guardrail checks.
    Read straight from the gateway's own records (agentcore_coded_app_llm_usage)."""
    from datetime import timedelta

    from agentcore.services.database.models.coded_app.model import CodedAppLlmUsage as U

    await _require(user, "view_coded_apps")
    app = await _app(session, user, app_id)
    since = datetime.now(timezone.utc) - timedelta(days=max(1, min(days, 365)))
    scope = [U.app_id == app.id, U.created_at >= since]
    if environment:
        scope.append(U.environment == ("local" if environment == "local" else _env(environment)))
    models = (await session.exec(
        select(U.kind, U.model, func.count(), func.sum(U.prompt_tokens), func.sum(U.completion_tokens),
               func.sum(U.cost_usd), func.count(U.cost_usd), func.sum(case((U.status == "error", 1), else_=0)),
               func.sum(case((U.status == "blocked", 1), else_=0)), func.avg(U.latency_ms))
        .where(*scope).group_by(U.kind, U.model).order_by(U.kind, U.model))).all()
    day = func.date_trunc("day", U.created_at)
    daily = (await session.exec(
        select(day, func.count(), func.sum(U.prompt_tokens + U.completion_tokens), func.sum(U.cost_usd))
        .where(*scope, U.kind != "guardrail").group_by(day).order_by(day))).all()
    rows = [{"kind": k, "model": m, "calls": n, "prompt_tokens": int(p or 0), "completion_tokens": int(c or 0),
             "cost_usd": float(cost) if priced else None, "unpriced_calls": n - priced, "errors": int(err or 0),
             "blocked": int(blk or 0), "avg_latency_ms": round(float(lat)) if lat is not None else None}
            for k, m, n, p, c, cost, priced, err, blk, lat in models]
    calls = [r for r in rows if r["kind"] != "guardrail"]
    guards = [r for r in rows if r["kind"] == "guardrail"]
    priced = [r["cost_usd"] for r in calls if r["cost_usd"] is not None]
    return {
        "since": _iso(since), "environment": environment,
        "totals": {"calls": sum(r["calls"] for r in calls), "errors": sum(r["errors"] for r in calls),
                   "prompt_tokens": sum(r["prompt_tokens"] for r in calls),
                   "completion_tokens": sum(r["completion_tokens"] for r in calls),
                   "cost_usd": round(sum(priced), 6) if priced else None,
                   "unpriced_calls": sum(r["unpriced_calls"] for r in calls),
                   "guardrail_checks": sum(r["calls"] for r in guards),
                   "guardrail_blocked": sum(r["blocked"] for r in guards)},
        "models": rows,
        "daily": [{"day": d.date().isoformat(), "calls": n, "tokens": int(t or 0),
                   "cost_usd": float(c) if c is not None else None} for d, n, t, c in daily],
    }


# ----------------------------------------------------------------------------- jobs (6.1)
def _trigger(props: dict) -> tuple[str, str]:
    config = props.get("configuration") or {}
    kind = config.get("triggerType", "Manual")
    if kind == "Schedule":
        return "schedule", (config.get("scheduleTriggerConfig") or {}).get("cronExpression", "")
    if kind == "Event":
        rules = (((config.get("eventTriggerConfig") or {}).get("scale") or {}).get("rules") or [{}])
        return "queue", (rules[0].get("metadata") or {}).get("queueName", "")
    return "on demand", ""


@router.get("/{app_id}/jobs")
async def list_jobs(app_id: UUID, session: DbSession, user: CurrentActiveUser, environment: str = "uat"):
    """The app's jobs in one environment: when each runs and its last runs."""
    import asyncio

    await _require(user, "view_coded_apps")
    app = await _app(session, user, app_id)
    env = _env(environment)
    found = [j for j in await azure.jobs(str(app.id), env) if j["tags"].get("helix-env") == env]

    async def runs(job: dict) -> list[dict]:
        path = f"{azure.config().rg}/providers/Microsoft.App/jobs/{job['name']}/executions"
        listing = await azure.arm("GET", path, azure.API_JOBS)
        rows = sorted(listing.get("value", []), key=lambda e: (e.get("properties") or {}).get("startTime") or "",
                      reverse=True)[:5]
        return [{"name": e["name"], "status": e["properties"].get("status"),
                 "started_at": e["properties"].get("startTime"), "ended_at": e["properties"].get("endTime")}
                for e in rows]

    executions = await asyncio.gather(*(runs(j) for j in found))
    prefix, suffix = f"{app.name}-", f"-{env}"
    return [{"name": j["name"].removeprefix(prefix).removesuffix(suffix), "resource": j["name"],
             "trigger": _trigger(j["properties"])[0], "detail": _trigger(j["properties"])[1], "runs": runs_}
            for j, runs_ in zip(found, executions)]


@router.post("/{app_id}/jobs/{job}/run", status_code=202)
async def run_job(app_id: UUID, job: str, session: DbSession, user: CurrentActiveUser, environment: str = "uat"):
    """Start one run of a job now, whatever its trigger."""
    app = await _app(session, user, app_id)
    env = _env(environment)
    await _require(user, "promote_coded_apps" if env == "prod" else "deploy_coded_apps")
    if not re.match(NAME, job):
        raise HTTPException(status_code=404, detail="No such job.")
    name = f"{app.name}-{job}-{env}"
    if name not in {j["name"] for j in await azure.jobs(str(app.id), env)}:
        raise HTTPException(status_code=404, detail=f"'{job}' is not a job of {app.name} in {env.upper()}.")
    started = await azure.arm("POST", f"{azure.config().rg}/providers/Microsoft.App/jobs/{name}/start",
                              azure.API_JOBS, body={})
    execution = started.get("name") or str(started.get("id", "")).rsplit("/", 1)[-1]
    _audit(session, app, "job_run", user, env=env, message=f"{job}: {execution}")
    await session.commit()
    return {"job": job, "environment": env, "execution": execution}
