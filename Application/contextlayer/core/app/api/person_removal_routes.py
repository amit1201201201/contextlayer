"""Deleting a person from Context Helix (docs/agent-product-deletion-plan.md, phase U1).

Helix keeps no user table: a person is a control-plane principal with Helix role bindings, and what they own carries
their principal id with no foreign key (lakes, products, concepts, shares, consumers, Autopilot threads, saved views).
Removing their roles alone left all of that owned by somebody gone -- and only an owner may edit a lake or product,
so it could never be edited again. So, as in Agent Fabric (`api/user_removal.py` there), the admin chooses:
  * GIVE IT TO A NEW OWNER -- one per workspace, from the creators, workspace admins and super admins who can work
    there. Products in Prod keep serving; only the owner changes.
  * DELETE IT WITH THE PERSON -- their lakes (D4) and products (D2). A lake holding a colleague's product, shares on
    products that stay, concepts in lakes that stay: kept, and given to the admin doing it.
Then: approvals addressed to them go back to the unassigned pool (any admin whose scope covers them decides -- by
scope, as every decision here already is), their own deletion requests are withdrawn, their review-queue claims are
released, and the control plane takes away their Helix roles -- switching the person off when none are left anywhere.

WHO: a workspace admin whose scope covers every Helix role the person holds, or a super admin. Never yourself; a super
admin only by another super admin, and never the organisation's last.

DEACTIVATING is the same hand-over (or delete) of their work, but they keep their roles and the control plane suspends
them, so no product lets them in. ACTIVATING switches a deactivated or removed person back on; a removed one gets
back the Helix roles the removal took. Their work stays with its new owner. Only a super admin deactivates or
activates an admin (a workspace admin or super admin).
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
from .notify import notify

router = APIRouter(prefix="/helix/api/v1", tags=["person removal"])

ORG = "org"
OWNING_ROLES = ("creator", "workspace_admin", "super_admin")
_LAKE_WS = "(SELECT l.workspace_id FROM helix_lakes l WHERE l.id = t.lake_id)"

# (key, label, table, owner columns, workspace, still live, name)
KINDS = (
    ("lakes", "lakes", "helix_lakes", ("owner_user_id", "steward_user_id"), "t.workspace_id", "t.deleted_at IS NULL",
     "t.name"),
    ("products", "context products", "helix_context_products", ("owner_user_id", "steward_user_id"), "t.workspace_id",
     "t.deleted_at IS NULL", "t.name"),
    ("concepts", "concepts", "helix_concepts", ("owner_user_id", "steward_user_id"), _LAKE_WS, "t.recorded_to IS NULL",
     "COALESCE(t.title, t.path)"),
    ("shares", "shares and service accounts", "helix_service_accounts", ("owner_user_id",), "t.workspace_id",
     "t.status <> 'revoked'", "t.name"),
    ("consumers", "consumers", "helix_consumers", ("owner_user_id",), "t.workspace_id", "true", "t.name"),
    ("threads", "Autopilot threads", "helix_autopilot_threads", ("owner_user_id",), "t.workspace_id", "true", "t.title"),
    ("views", "saved graph views", "helix_saved_graph_views", ("owner_id",), _LAKE_WS, "true", "t.name"),
)
LISTED = {"lakes", "products", "shares", "consumers", "threads"}   # concepts and views are counted, not listed


def _all(scoped: TenantSession, sql: str, **kw: Any):
    return scoped.session.execute(sqltext(sql), kw).all()


def _one(scoped: TenantSession, sql: str, **kw: Any):
    return scoped.session.execute(sqltext(sql), kw).first()


def _refuse(message: str, status: int = 403, code: str = "person.removal_refused") -> HelixError:
    return HelixError(code=code, status=status, message=message, reason_code=code.upper().replace(".", "_"))


# ----------------------------------------------------------------------------- who and what
def _person(scoped: TenantSession, principal_id: uuid.UUID):
    row = _one(scoped, """
        SELECT pr.id, COALESCE(pr.display_name, pe.display_name, pr.email::text) AS name, pr.email::text AS email
          FROM platform_principals pr LEFT JOIN platform_persons pe ON pe.id = pr.person_id
         WHERE pr.id = :p AND pr.type = 'human'""", p=principal_id)
    if row is None:
        raise not_found(message="No such person in this organisation.")
    return row


def _roles(scoped: TenantSession, principal_id) -> list:
    return _all(scoped, """
        SELECT r.app, r.key AS role, b.scope_path::text AS scope FROM platform_role_bindings b
          JOIN platform_roles r ON r.id = b.role_id
         WHERE b.subject_id = :p AND b.revoked_at IS NULL AND (b.valid_to IS NULL OR b.valid_to > now())""",
                p=principal_id)


def _covers(scopes, path: str | None) -> bool:
    return bool(path) and any(path == s or path.startswith(s + ".") for s in scopes if s)


def _authorise(scoped: TenantSession, actor: Principal, principal_id: uuid.UUID, roles) -> None:
    if str(principal_id) == str(actor.user_id):
        raise _refuse("You can't delete yourself.", 400)
    helix = [r for r in roles if r.app == "helix"]
    mine = tuple(actor.scope_paths or ())
    if any(r.role == "super_admin" for r in helix):
        if not any(len(s.split(".")) <= 2 for s in mine):
            raise _refuse("Only a super admin can delete a super admin.")
        others = _one(scoped, """
            SELECT count(DISTINCT b.subject_id) AS n FROM platform_role_bindings b
              JOIN platform_roles r ON r.id = b.role_id AND r.app = 'helix' AND r.key = 'super_admin'
              JOIN platform_principals pr ON pr.id = b.subject_id AND pr.deprovisioned_at IS NULL
             WHERE b.revoked_at IS NULL AND b.subject_id <> :p""", p=principal_id).n
        if not others:
            raise _refuse("This is the organisation's last Helix super admin. Make someone else super admin first.",
                          409)
    uncovered = [r.scope for r in helix if not _covers(mine, r.scope)]
    if uncovered:
        raise _refuse("They hold Helix roles outside your workspaces (" + ", ".join(sorted(set(uncovered))) + "). "
                      "A super admin can delete them.")


def _candidates(scoped: TenantSession, principal_id, scope: str | None) -> list[dict[str, Any]]:
    """Who can own a workspace's work: its creators and workspace admins, and the super admins."""
    rows = _all(scoped, """
        SELECT DISTINCT ON (pr.id) pr.id, COALESCE(pr.display_name, pe.display_name, pr.email::text) AS name,
               r.key AS role
          FROM platform_role_bindings b
          JOIN platform_roles r ON r.id = b.role_id AND r.app = 'helix' AND r.key = ANY(:roles)
          JOIN platform_principals pr ON pr.id = b.subject_id AND pr.deprovisioned_at IS NULL
          LEFT JOIN platform_persons pe ON pe.id = pr.person_id
         WHERE b.revoked_at IS NULL AND (b.valid_to IS NULL OR b.valid_to > now()) AND pr.id <> :p
           AND (r.key = 'super_admin' OR (CAST(:s AS text) IS NOT NULL AND b.scope_path @> CAST(:s AS ltree)))
         ORDER BY pr.id, array_position(CAST(:roles AS text[]), r.key::text) DESC""",
                roles=list(OWNING_ROLES), p=principal_id, s=scope)
    rank = {r: i for i, r in enumerate(reversed(OWNING_ROLES))}
    return sorted(({"id": str(r.id), "name": r.name, "role": r.role} for r in rows),
                  key=lambda c: (rank[c["role"]], c["name"] or ""))


def _default_owner(actor: Principal, principal_id, org_id, scope, candidates) -> str | None:
    """The workspace's admin, else the person deleting, else a super admin -- whoever of those can own it."""
    from .approver import resolve_approver  # noqa: PLC0415

    ids = [c["id"] for c in candidates]
    admin = resolve_approver(org_id, scope, exclude_principal_id=principal_id) if scope else None
    if admin and str(admin) in ids:
        return str(admin)
    if str(actor.user_id) in ids:
        return str(actor.user_id)
    return next((c["id"] for c in candidates if c["role"] == "super_admin"), None)


def _owned(scoped: TenantSession, principal_id) -> list[dict[str, Any]]:
    out = []
    for key, _label, table, owners, ws, live, name in KINDS:
        mine = " OR ".join(f"t.{c} = :p" for c in owners)
        for r in _all(scoped, f"SELECT t.id, {name} AS name, {ws} AS ws FROM {table} t WHERE ({mine}) AND {live}",
                      p=principal_id):
            out.append({"kind": key, "id": str(r.id), "name": r.name, "workspace_id": str(r.ws) if r.ws else None})
    products = {i["id"]: i for i in out if i["kind"] == "products"}
    if products:
        for r in _all(scoped, """
                SELECT id, current_prod_version_id IS NOT NULL AS prod, current_uat_version_id IS NOT NULL AS uat
                  FROM helix_context_products WHERE id = ANY(:ids)""",
                      ids=[uuid.UUID(i) for i in products]):
            products[str(r.id)].update(prod=bool(r.prod), uat=bool(r.uat))
    shared = {str(r.lake_id) for r in _all(scoped, """
        SELECT DISTINCT p.lake_id FROM helix_context_products p JOIN helix_lakes l ON l.id = p.lake_id
         WHERE l.owner_user_id = :p AND p.deleted_at IS NULL AND p.owner_user_id IS DISTINCT FROM :p""",
                                          p=principal_id)}
    owned_lakes = {r.id for r in _all(scoped, "SELECT id FROM helix_lakes WHERE owner_user_id = :p AND "
                                              "deleted_at IS NULL", p=principal_id)}
    for i in out:
        if i["kind"] == "lakes":
            i["on_delete"] = "delete" if uuid.UUID(i["id"]) in owned_lakes and i["id"] not in shared else "keep"
        elif i["kind"] == "products":
            i["on_delete"] = "delete"
        else:
            i["on_delete"] = "keep"
    return out


def preview(scoped: TenantSession, actor: Principal, principal_id: uuid.UUID) -> dict[str, Any]:
    person = _person(scoped, principal_id)
    roles = _roles(scoped, principal_id)
    _authorise(scoped, actor, principal_id, roles)
    items = _owned(scoped, principal_id)
    units = {str(r.id): r for r in _all(scoped, "SELECT id, name, scope_path::text AS scope FROM platform_org_units "
                                                "WHERE id = ANY(:ids)",
                                        ids=[uuid.UUID(i["workspace_id"]) for i in items if i["workspace_id"]])}
    mine = tuple(actor.scope_paths or ())
    outside = [units[k].name if k in units else "outside any workspace" for k in {i["workspace_id"] or ORG for i in items}
               if not (_covers(mine, units[k].scope) if k in units else any(len(s.split(".")) <= 2 for s in mine))]
    if outside:
        raise _refuse("Some of their work is in places you don't administer (" + ", ".join(sorted(outside)) + "). "
                      "A super admin can delete them.")
    groups = []
    for key in sorted({i["workspace_id"] or ORG for i in items},
                      key=lambda k: (k == ORG, units[k].name if k in units else "")):
        scope = units[key].scope if key in units else None
        cands = _candidates(scoped, principal_id, scope)
        here = [i for i in items if (i["workspace_id"] or ORG) == key]
        groups.append({"key": key, "name": units[key].name if key in units else "Organisation-wide",
                       "items": [i for i in here if i["kind"] in LISTED],
                       "counts": {k[0]: sum(1 for i in here if i["kind"] == k[0]) for k in KINDS
                                  if any(i["kind"] == k[0] for i in here)},
                       "candidates": cands,
                       "default_owner": _default_owner(actor, principal_id, actor.org_id, scope, cands)})
    waiting = _one(scoped, "SELECT count(*) AS n FROM helix_approval_request WHERE request_to = :p "
                           "AND decision = 'pending'", p=principal_id).n
    claimed = _one(scoped, "SELECT count(*) AS n FROM helix_review_queue_items WHERE assignee_id = :p "
                           "AND state = 'claimed'", p=principal_id).n
    return {"person": {"principal_id": str(person.id), "name": person.name, "email": person.email},
            # In Helix by holding a role OR owning something here: revoking a role never took their work with it.
            "in_products": {"helix": any(r.app == "helix" for r in roles) or bool(items),
                            "agentcore": any(r.app == "agentcore" for r in roles)},
            "roles": [{"app": r.app, "role": r.role, "scope": r.scope} for r in roles],
            "groups": groups, "waiting_on_them": waiting, "claimed": claimed,
            "has_prod": any(i.get("prod") for i in items if i["kind"] == "products")}


# ----------------------------------------------------------------------------- doing it
def _hand_over(scoped: TenantSession, principal_id, ws: uuid.UUID | None, owner: uuid.UUID) -> int:
    moved = 0
    for _key, _label, table, owners, wsql, live, _name in KINDS:
        sets = ", ".join(f"{c} = CASE WHEN {c} = :p THEN :n ELSE {c} END" for c in owners)
        mine = " OR ".join(f"t.{c} = :p" for c in owners)
        moved += scoped.session.execute(sqltext(   # a tombstone keeps the owner it was deleted with
            f"UPDATE {table} t SET {sets} WHERE ({mine}) AND {live} AND {wsql} IS NOT DISTINCT FROM :w"),
            {"p": principal_id, "n": owner, "w": ws}).rowcount
    # Scheduled refreshes run as the policy's author: they keep running as the new owner.
    scoped.session.execute(sqltext(f"""
        UPDATE helix_pulse_policies t SET created_by = :n
         WHERE t.created_by = :p AND {_LAKE_WS} IS NOT DISTINCT FROM :w"""), {"p": principal_id, "n": owner, "w": ws})
    return moved


def _remove_in_control_plane(actor: Principal, principal_id: uuid.UUID, action: str = ":remove") -> dict[str, Any]:
    """`:remove` takes their Helix roles; `:suspend` deactivates them, roles kept; `:activate` switches them back on."""
    from .admin_routes import _base_url, _client, _headers, _upstream_error  # noqa: PLC0415

    try:
        res = _client().post(f"{_base_url()}/platform/v1/orgs/{actor.org_id}/principals/{principal_id}{action}",
                             headers=_headers(), json={"apps": ["helix"], "acting_person_id": str(actor.user_id)},
                             timeout=float(os.getenv("HELIX_ADMIN_TIMEOUT", "10.0")))
        res.raise_for_status()
        return res.json()
    except Exception as exc:  # noqa: BLE001 -- refuse the whole removal rather than leave their roles working
        raise _upstream_error(exc, "changing the person's access (nothing was changed)") from exc


class RemovalIn(BaseModel):
    mode: str                                  # "handover" | "delete"
    owners: dict[str, uuid.UUID] = {}          # workspace id (or "org") -> the new owner's principal id
    confirm: str | None = None                 # their email, when deleting a product that is in Prod


def remove(scoped: TenantSession, actor: Principal, caps: CapabilitiesClient, principal_id: uuid.UUID,
           body: RemovalIn, *, deactivate: bool = False) -> dict[str, Any]:
    from .. import ledger  # noqa: PLC0415

    if body.mode not in ("handover", "delete"):
        raise _refuse("mode must be 'handover' or 'delete'.", 422)
    view = preview(scoped, actor, principal_id)
    deleting = body.mode == "delete"
    if deleting and view["has_prod"] and (body.confirm or "").strip().lower() != (view["person"]["email"] or "").lower():
        raise _refuse("Type the person's email to delete their products in Prod.", 422)

    word = "deactivated" if deactivate else "deleted"
    why = f"{view['person']['name']} was {'deactivated' if deactivate else 'deleted from Helix'}"
    deleted_lakes = deleted_products = 0
    if deleting:
        # Their lakes, all-or-nothing (D4) -- each product in them goes too (D2).
        for i in [i for g in view["groups"] for i in g["items"] if i["kind"] == "lakes" and i["on_delete"] == "delete"]:
            lake = ld._lake(scoped, uuid.UUID(i["id"]))
            inside = ld._contents(scoped, actor, caps, lake)
            ld._delete_lake(scoped, lake, inside, why=why, via="person_removed")
            deleted_lakes += 1
            deleted_products += len(inside)
        # Their products in other people's lakes (D2), unless the lake just went.
        for r in _all(scoped, "SELECT id FROM helix_context_products WHERE owner_user_id = :p AND deleted_at IS NULL",
                      p=principal_id):
            product = pd._product(scoped, r.id)
            rows = pd._versions(scoped, product)
            for v in list(rows):
                pd._retire(scoped, product, v, rows, why=why, via="person_removed")
            pd._tombstone(scoped, product, why=why, via="person_removed")
            deleted_products += 1

    handed: dict[str, int] = {}
    for g in view["groups"]:
        allowed = {c["id"] for c in g["candidates"]}
        if deleting:
            pick = str(actor.user_id) if str(actor.user_id) in allowed else g["default_owner"]
        else:
            pick = str(body.owners.get(g["key"]) or "") or g["default_owner"]
        left = sum(n for k, n in g["counts"].items() if not (deleting and k in ("lakes", "products")))
        kept_lakes = [i for i in g["items"] if i["kind"] == "lakes" and i["on_delete"] == "keep"]
        if not (left or kept_lakes or not deleting):
            continue
        if not pick or pick not in allowed:
            raise _refuse(f"Choose who gets the work in {g['name']}: someone who can own it there.", 422)
        ws = None if g["key"] == ORG else uuid.UUID(g["key"])
        n = _hand_over(scoped, principal_id, ws, uuid.UUID(pick))
        handed[g["name"]] = n
        ledger.write(scoped, event_type="person.work_handed_over", actor=ledger.Actor.user(actor.user_id),
                     subject_kind="principal", subject_id=principal_id,
                     payload={"workspace": g["name"], "to": pick, "items": g["counts"], "mode": body.mode})
        what = ", ".join(f"{c} {k}" for k, c in g["counts"].items() if not (deleting and k in ("lakes", "products")))
        notify(scoped, recipient=pick, kind="ownership.received", subject_type="principal", subject_id=principal_id,
               title=f"{view['person']['name']} was {word}; you now own their {what or 'work'} in {g['name']}.")

    # Waiting on them: back to the pool every admin covering the scope already sees and decides by scope.
    scoped.session.execute(sqltext("""
        UPDATE helix_approval_request SET request_to = NULL, updated_at = now()
         WHERE request_to = :p AND decision = 'pending'"""), {"p": principal_id})
    scoped.session.execute(sqltext("""
        UPDATE helix_approval_request SET decision = 'withdrawn', reviewed_by = :by, reviewed_at = now(),
               updated_at = now()
         WHERE requested_by = :p AND decision = 'pending' AND subject_type IN ('product_deletion', 'lake_deletion')"""),
                           {"p": principal_id, "by": actor.user_id})
    scoped.session.execute(sqltext("""
        UPDATE helix_review_queue_items SET assignee_id = NULL, claimed_at = NULL,
               state = CASE WHEN state = 'claimed' THEN 'open' ELSE state END
         WHERE assignee_id = :p"""), {"p": principal_id})
    cp = _remove_in_control_plane(actor, principal_id, ":suspend" if deactivate else ":remove")
    return {"mode": body.mode, "deleted": {"lakes": deleted_lakes, "products": deleted_products} if deleting else {},
            "handed_over": handed, "roles_left": cp.get("roles_left", 0), "deactivated": deactivate,
            "signed_out_everywhere": bool(cp.get("deprovisioned") or cp.get("suspended"))}


# ----------------------------------------------------------------------------- API
@router.get("/admin/people/{principal_id}/removal", dependencies=[Depends(requires("role.grant"))])
def removal_preview(principal_id: uuid.UUID, scoped: TenantSession = Depends(get_scoped),
                    principal: Principal = Depends(get_principal)) -> dict[str, Any]:
    return preview(scoped, principal, principal_id)


@router.post("/admin/people/{principal_id}/removal", dependencies=[Depends(requires("role.grant"))])
def remove_person(principal_id: uuid.UUID, body: RemovalIn, scoped: TenantSession = Depends(get_scoped),
                  principal: Principal = Depends(get_principal),
                  caps: CapabilitiesClient = Depends(get_capabilities)) -> dict[str, Any]:
    return remove(scoped, principal, caps, principal_id, body)


# ----------------------------------------------------------------------------- deactivate and activate
_ADMIN_ROLES = ("super_admin", "workspace_admin")


def _org_level(actor: Principal) -> bool:
    return any(len([x for x in (s or "").split(".") if x]) <= 2 for s in actor.scope_paths or ())


@router.post("/admin/people/{principal_id}/deactivation", dependencies=[Depends(requires("role.grant"))])
def deactivate_person(principal_id: uuid.UUID, body: RemovalIn, scoped: TenantSession = Depends(get_scoped),
                      principal: Principal = Depends(get_principal),
                      caps: CapabilitiesClient = Depends(get_capabilities)) -> dict[str, Any]:
    """Hand over (or delete) their Helix work and switch them off everywhere, roles kept. The preview is
    `GET .../removal`."""
    if any(r.app == "helix" and r.role in _ADMIN_ROLES for r in _roles(scoped, principal_id)) and not _org_level(principal):
        raise _refuse("Only a super admin can deactivate an admin.")
    return remove(scoped, principal, caps, principal_id, body, deactivate=True)


@router.post("/admin/people/{principal_id}/activation", dependencies=[Depends(requires("role.grant"))])
def activate_person(principal_id: uuid.UUID, scoped: TenantSession = Depends(get_scoped),
                    principal: Principal = Depends(get_principal)) -> dict[str, Any]:
    """Switch a deactivated or removed person back on; a removed one gets back the Helix roles the removal took. Their
    work stays with its new owner."""
    from .. import ledger  # noqa: PLC0415

    if str(principal_id) == str(principal.user_id):
        raise _refuse("You can't activate yourself.", 400)
    _person(scoped, principal_id)
    held = _all(scoped, """
        SELECT r.key AS role, b.scope_path::text AS scope FROM platform_role_bindings b
          JOIN platform_roles r ON r.id = b.role_id
         WHERE b.subject_id = :p AND r.app = 'helix' AND (b.revoked_at IS NULL OR b.revoked_reason = 'removed')""",
                p=principal_id)
    if any(r.role in _ADMIN_ROLES for r in held) and not _org_level(principal):
        raise _refuse("Only a super admin can activate an admin.")
    uncovered = sorted({r.scope for r in held if not _covers(tuple(principal.scope_paths or ()), r.scope)})
    if uncovered:
        raise _refuse("They hold Helix roles outside your workspaces (" + ", ".join(uncovered) + "). A super admin "
                      "can activate them.")
    cp = _remove_in_control_plane(principal, principal_id, ":activate")
    ledger.write(scoped, event_type="person.activated", actor=ledger.Actor.user(principal.user_id),
                 subject_kind="principal", subject_id=principal_id, payload={"given_back": cp.get("given_back", [])})
    return {"activated": bool(cp.get("activated")), "given_back": cp.get("given_back", []),
            "not_given_back": cp.get("not_given_back", [])}
