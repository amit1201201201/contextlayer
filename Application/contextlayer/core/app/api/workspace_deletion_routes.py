"""Deleting a workspace from Helix (docs/agent-product-deletion-plan.md, phase U2).

A workspace is the same `platform_org_units` row Agent Fabric calls a department. Deleting it is all or nothing:
every lake in it goes the D4 way (each product with it, the D2 way: versions retired, grants and shares revoked,
scheduled refreshes stopped), any product still in it is tombstoned, every connection is removed with its stored
credential, every service account it holds is revoked, and approvals still waiting inside it are withdrawn. Then the
control plane archives the unit (`:archive`): people whose only workspace this was move to the one the admin chose,
every role there is revoked, and the row stays -- archived -- because the ledger and history still name it.

WHO: a Helix super admin, after typing the workspace's name. Never the Default workspace.
"""
from __future__ import annotations

import os
import uuid
from typing import Any

from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy import text as sqltext

from ..db.session import Principal, TenantSession
from ..errors import HelixError, not_found
from . import lake_deletion_routes as ld
from . import product_deletion_routes as pd
from .deps import CapabilitiesClient, get_capabilities, get_principal, get_scoped, requires

router = APIRouter(prefix="/helix/api/v1", tags=["workspace deletion"])

DEFAULT_KEYS = ("default", "default_workspace")


def _all(scoped: TenantSession, sql: str, **kw: Any):
    return scoped.session.execute(sqltext(sql), kw).all()


def _refuse(message: str, status: int = 403) -> HelixError:
    return HelixError(code="workspace.deletion_refused", status=status, message=message,
                      reason_code="WORKSPACE_DELETION_REFUSED")


def _workspace(scoped: TenantSession, actor: Principal, unit_id: uuid.UUID):
    if not any(len(s.split(".")) <= 2 for s in (actor.scope_paths or ())):
        raise _refuse("Only a super admin can delete a workspace.")
    row = scoped.session.execute(sqltext("""
        SELECT id, key, name, scope_path::text AS path FROM platform_org_units
         WHERE id = :u AND kind = 'workspace' AND status = 'active'"""), {"u": unit_id}).first()
    if row is None:
        raise not_found(message="No such workspace.")
    return row


def _people(scoped: TenantSession, unit_id) -> list[dict[str, Any]]:
    """Everyone holding a role in the unit, in either product, and whether it is their only workspace."""
    rows = scoped.session.execute(sqltext("""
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
         ORDER BY 2"""), {"u": unit_id}).mappings().all()
    return [{**dict(r), "principal_id": str(r["principal_id"]), "roles": sorted(r["roles"])} for r in rows]


def _contents(scoped: TenantSession, actor: Principal, caps: CapabilitiesClient, unit_id) -> dict[str, Any]:
    lakes = []
    for r in _all(scoped, "SELECT id FROM helix_lakes WHERE workspace_id = :w AND deleted_at IS NULL ORDER BY name",
                  w=unit_id):
        lake = ld._lake(scoped, r.id)
        lakes.append({"lake": lake, "id": str(lake.id), "name": lake.name,
                      "products": ld._contents(scoped, actor, caps, lake)})
    loose = [r.id for r in _all(scoped, """
        SELECT p.id FROM helix_context_products p
         WHERE p.workspace_id = :w AND p.deleted_at IS NULL
           AND p.lake_id NOT IN (SELECT id FROM helix_lakes WHERE workspace_id = :w AND deleted_at IS NULL)""",
                                w=unit_id)]
    connections = [{"id": str(r.id), "name": r.name} for r in _all(scoped, """
        SELECT id, name FROM helix_connections WHERE workspace_id = :w ORDER BY name""", w=unit_id)]
    accounts = [r.id for r in _all(scoped, """
        SELECT id FROM helix_service_accounts WHERE workspace_id = :w AND status <> 'revoked'""", w=unit_id)]
    return {"lakes": lakes, "loose_products": loose, "connections": connections, "service_accounts": accounts}


@router.get("/admin/workspaces/{unit_id}/deletion", dependencies=[Depends(requires("role.grant"))])
def workspace_deletion_preview(unit_id: uuid.UUID, scoped: TenantSession = Depends(get_scoped),
                               principal: Principal = Depends(get_principal),
                               caps: CapabilitiesClient = Depends(get_capabilities)) -> dict[str, Any]:
    ws = _workspace(scoped, principal, unit_id)
    inside = _contents(scoped, principal, caps, unit_id)
    targets = _all(scoped, """
        SELECT id, name FROM platform_org_units
         WHERE kind = 'workspace' AND status = 'active' AND id <> :u ORDER BY name""", u=unit_id)
    return {"workspace": {"id": str(ws.id), "name": ws.name, "protected": ws.key in DEFAULT_KEYS},
            "lakes": [{"id": lk["id"], "name": lk["name"],
                       "products": [{"name": p["name"], "prod": any(v["stage"] == "prod" for v in p["versions"])}
                                    for p in lk["products"]]} for lk in inside["lakes"]],
            "loose_products": len(inside["loose_products"]), "connections": inside["connections"],
            "service_accounts": len(inside["service_accounts"]), "people": _people(scoped, unit_id),
            "move_targets": [{"id": str(t.id), "name": t.name} for t in targets]}


class WorkspaceDeletionIn(BaseModel):
    confirm_name: str
    finish: bool = False                         # the last product to empty it archives the unit
    move_people_to: uuid.UUID | None = None      # with `finish`: where people whose only workspace this was go


def _archive(actor: Principal, unit_id: uuid.UUID, move_people_to) -> dict[str, Any]:
    from .admin_routes import _base_url, _client, _headers, _upstream_error  # noqa: PLC0415

    try:
        res = _client().post(f"{_base_url()}/platform/v1/orgs/{actor.org_id}/workspaces/{unit_id}:archive",
                             headers=_headers(), timeout=float(os.getenv("HELIX_ADMIN_TIMEOUT", "15.0")),
                             json={"move_people_to": str(move_people_to) if move_people_to else None,
                                   "acting_person_id": str(actor.user_id)})
        res.raise_for_status()
        return res.json()
    except Exception as exc:  # noqa: BLE001
        raise _upstream_error(exc, "archiving the workspace (everything inside was deleted; try again)") from exc


@router.post("/admin/workspaces/{unit_id}/deletion", dependencies=[Depends(requires("role.grant"))])
def delete_workspace(unit_id: uuid.UUID, body: WorkspaceDeletionIn, scoped: TenantSession = Depends(get_scoped),
                     principal: Principal = Depends(get_principal),
                     caps: CapabilitiesClient = Depends(get_capabilities)) -> dict[str, Any]:
    from ..gateway import identity  # noqa: PLC0415
    from .build_routes import delete_connection  # noqa: PLC0415

    ws = _workspace(scoped, principal, unit_id)
    if ws.key in DEFAULT_KEYS:
        raise _refuse(f"The {ws.name} can't be deleted.", 409)
    if body.confirm_name.strip() != ws.name:
        raise _refuse(f"Type {ws.name} to delete it.", 422)
    inside = _contents(scoped, principal, caps, unit_id)
    why = f"the workspace {ws.name} was deleted"
    for lk in inside["lakes"]:                                   # D4, every product with it
        ld._delete_lake(scoped, lk["lake"], lk["products"], why=why, via="workspace_deleted")
    for product_id in inside["loose_products"]:                  # D2
        product = pd._product(scoped, product_id)
        rows = pd._versions(scoped, product)
        for v in list(rows):
            pd._retire(scoped, product, v, rows, why=why, via="workspace_deleted")
        pd._tombstone(scoped, product, why=why, via="workspace_deleted")
    for account_id in inside["service_accounts"]:
        identity.revoke_service_account(scoped, account_id=account_id, reason=why, revoked_by=principal.user_id)
    scoped.session.execute(sqltext("""
        UPDATE helix_approval_request SET decision = 'withdrawn', reviewed_by = :by, reviewed_at = now(),
               updated_at = now()
         WHERE decision = 'pending' AND (scope_path = :p OR scope_path LIKE :p || '.%')"""),   # a text column
                           {"by": principal.user_id, "p": ws.path})
    # LAST: removing a connection commits (it destroys a stored credential through the vault), which also ends the
    # tenant context -- so everything above is already done, and the context is renewed after each one.
    for c in inside["connections"]:
        delete_connection(uuid.UUID(c["id"]), force=True, scoped=scoped)
        scoped.renew_context()
    archived = _archive(principal, unit_id, body.move_people_to) if body.finish else None
    return {"workspace": ws.name, "lakes_deleted": len(inside["lakes"]),
            "products_deleted": sum(len(lk["products"]) for lk in inside["lakes"]) + len(inside["loose_products"]),
            "connections_deleted": len(inside["connections"]),
            "service_accounts_revoked": len(inside["service_accounts"]), "archived": archived}
