"""Deleting a lake with every product in it (docs/agent-product-deletion-plan.md, phase D4).

ALL OR NOTHING: the lake goes with all its products and all their versions, or nothing happens. Deleting a single
product or version stays in the product's own dialog (D2).

WHO: the lake's owner, a workspace admin whose scope covers the lake's workspace, or a super admin -- with
`lake.delete`. The same person must also be allowed to delete every product in it under D2's rules, so nobody deletes
a colleague's product by deleting the lake around it. Root is refused by `governance.resolve`.

PROD: any product in Prod needs the lake's name typed in. If the caller may not delete some product's Prod versions
directly (an owner), the whole deletion becomes ONE request on the approval spine (`subject_type = 'lake_deletion'`)
and nothing is deleted until a workspace admin or super admin approves it -- a lake is never left half deleted.

WHAT "DELETE" IS. Every product is tombstoned the D2 way (versions retired, grants and shares revoked, refresh
switched off); the lake's unfinished jobs are failed; then the lake itself is tombstoned. Its concepts, edges and
ledger are kept by design, and its connections belong to the workspace, so they stay. Migration 0085 makes the
row-level policy hide a deleted lake, `deps.get_scoped` refuses every route that names one, and the lists that show
lakes filter `deleted_at` themselves (a role that bypasses row-level security -- a local superuser -- still sees the
row). The lake update is the LAST statement here: under the policy, the lake is invisible after it.
"""
from __future__ import annotations

import json
import uuid
from typing import Any

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy import text as sqltext

from ..db.session import Principal, TenantSession
from ..errors import HelixError, invalid_action, not_found
from . import product_deletion_routes as pd
from .deps import CapabilitiesClient, get_capabilities, get_principal, get_scoped, requires
from .release_routes import _scope_covered

router = APIRouter(prefix="/helix/api/v1", tags=["lake deletion"])

CAPABILITY = {"lake.delete", "helix.lake.delete", "*"}


def _lake(scoped: TenantSession, lake_id: uuid.UUID):
    row = pd._one(scoped, "SELECT id, name, key, workspace_id, owner_user_id FROM helix_lakes "
                          "WHERE id = :l AND deleted_at IS NULL", l=lake_id)
    if row is None:
        raise not_found(message="No such lake.")
    return row


def _scope(scoped: TenantSession, lake) -> str | None:
    row = pd._one(scoped, "SELECT scope_path::text AS s FROM platform_org_units WHERE id = :w", w=lake.workspace_id)
    return row.s if row else None


# ----------------------------------------------------------------------------- who may delete
def _rights(scoped: TenantSession, principal: Principal, caps: CapabilitiesClient, lake) -> dict[str, Any]:
    from ..autopilot import governance  # noqa: PLC0415

    acting = governance.resolve(principal, capabilities_client=caps)   # refuses root and service accounts
    if not CAPABILITY & set(acting.capabilities):
        return {"can_delete": False, "prod_direct": False, "acting_as": None,
                "reason": "Your role does not have the lake.delete permission."}
    if acting.role in pd.ADMIN_ROLES and _scope_covered(tuple(principal.scope_paths or ()), _scope(scoped, lake)):
        return {"can_delete": True, "prod_direct": True, "acting_as": acting.role, "reason": None}
    if lake.owner_user_id and str(lake.owner_user_id) == str(principal.user_id):
        return {"can_delete": True, "prod_direct": False, "acting_as": "owner", "reason": None}
    return {"can_delete": False, "prod_direct": False, "acting_as": None,
            "reason": "Only the lake's owner, its workspace admin or the organisation's super admin can delete it."}


# ----------------------------------------------------------------------------- what is in it
def _contents(scoped: TenantSession, principal: Principal, caps: CapabilitiesClient, lake) -> list[dict[str, Any]]:
    """Every product in the lake, with its versions and whether this person may delete it (D2's rules)."""
    out = []
    for r in pd._all(scoped, "SELECT id FROM helix_context_products WHERE lake_id = :l AND deleted_at IS NULL "
                             "ORDER BY name", l=lake.id):
        product = pd._product(scoped, r.id)
        may = pd._rights(scoped, principal, caps, product)
        owner = pd._one(scoped, f"SELECT {pd._NAME} AS n {pd._PEOPLE} WHERE own.id = :o",
                        o=product.owner_user_id) if product.owner_user_id else None
        out.append({"product": product, "id": str(product.id), "name": product.name,
                    "owner_name": owner.n if owner else None, "versions": pd._versions(scoped, product),
                    "may_delete": may["can_delete"], "prod_direct": may["prod_direct"], "reason": may["reason"]})
    return out


def _blocked(items: list[dict[str, Any]]) -> list[str]:
    return [f"{i['name']}: {i['reason']}" for i in items if not i["may_delete"]]


def _prod(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The products with something in Prod: [{"id", "name", "versions": [{"id", "version"}]}]."""
    return [{"id": i["id"], "name": i["name"],
             "versions": [{"id": v["id"], "version": v["version"]} for v in i["versions"] if v["stage"] == "prod"]}
            for i in items if any(v["stage"] == "prod" for v in i["versions"])]


def _needs_approval(items: list[dict[str, Any]]) -> bool:
    return any(not i["prod_direct"] for i in items if any(v["stage"] == "prod" for v in i["versions"]))


def _prod_label(prod: list[dict[str, Any]]) -> str:
    return "; ".join(f"{p['name']} " + ", ".join(f"PROD {v['version']}" for v in p["versions"]) for p in prod)


def _pending(scoped: TenantSession, lake_id) :
    return pd._one(scoped, "SELECT id, requested_at FROM helix_approval_request WHERE subject_type = 'lake_deletion' "
                           "AND subject_id = :l AND decision = 'pending'", l=lake_id)


def _approver(scoped: TenantSession, lake) -> tuple[uuid.UUID | None, str | None]:
    from .approver import resolve_approver  # noqa: PLC0415

    approver = resolve_approver(scoped.principal.org_id, _scope(scoped, lake), exclude_principal_id=scoped.principal.user_id)
    if approver is None:
        return None, None
    who = pd._one(scoped, f"SELECT {pd._NAME} AS name {pd._PEOPLE} WHERE own.id = :i", i=approver)
    return approver, who.name if who else None


# ----------------------------------------------------------------------------- doing it
def _delete_lake(scoped: TenantSession, lake, items: list[dict[str, Any]], *, why: str, via: str,
                 keep_request: uuid.UUID | None = None) -> int:
    """Every product (D2), the lake's unfinished jobs, then the lake. The caller commits. Returns versions retired."""
    from .. import ledger  # noqa: PLC0415

    ledger.write(scoped, event_type="lake.deleted", actor=ledger.Actor.user(scoped.principal.user_id),
                 subject_kind="lake", subject_id=lake.id, lake_id=lake.id,
                 payload={"name": lake.name, "key": lake.key, "reason": why, "via": via,
                          "products": [i["name"] for i in items]})
    retired = 0
    for i in items:
        rows = i["versions"]
        for v in list(rows):
            pd._retire(scoped, i["product"], v, rows, why=why, via=via)
            retired += 1
        pd._tombstone(scoped, i["product"], why=why, via=via)
    # Work queued for the lake has nothing left to work on.
    scoped.session.execute(sqltext("""
        UPDATE helix_jobs SET state = 'failed', error = :why, error_class = 'LakeDeleted', finished_at = now(),
                              updated_at = now()
         WHERE lake_id = :l AND state IN ('queued', 'leased', 'running', 'blocked')"""),
                           {"l": lake.id, "why": f"the lake was deleted: {why}"[:500]})
    scoped.session.execute(sqltext("""
        UPDATE helix_approval_request SET decision = 'withdrawn', reviewed_by = :by, reviewed_at = now(), updated_at = now()
         WHERE subject_type = 'lake_deletion' AND subject_id = :l AND decision = 'pending'
           AND id IS DISTINCT FROM :keep"""), {"l": lake.id, "by": scoped.principal.user_id, "keep": keep_request})
    # LAST: after this the row-level policy hides the lake, even from this transaction.
    scoped.session.execute(sqltext("""
        UPDATE helix_lakes
           SET deleted_at = now(), deleted_by = :by, status = 'archived', archived_at = COALESCE(archived_at, now()),
               key = key || '__deleted_' || substr(id::text, 1, 8), updated_at = now()
         WHERE id = :l AND deleted_at IS NULL"""), {"l": lake.id, "by": scoped.principal.user_id})
    return retired


# ----------------------------------------------------------------------------- API
def _public(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [{k: v for k, v in i.items() if k != "product"} for i in items]


@router.get("/lakes/{lake_id}/deletion")
def lake_deletion_preview(lake_id: uuid.UUID, scoped: TenantSession = Depends(get_scoped),
                          principal: Principal = Depends(get_principal),
                          caps: CapabilitiesClient = Depends(get_capabilities)) -> dict[str, Any]:
    """What deleting this lake involves, for the delete dialog."""
    lake = _lake(scoped, lake_id)
    rights = _rights(scoped, principal, caps, lake)
    if not rights["can_delete"]:
        raise HelixError(code="lake.delete_refused", status=403, message=rights["reason"])
    items = _contents(scoped, principal, caps, lake)
    needs = _needs_approval(items)
    approver_name = _approver(scoped, lake)[1] if needs else None
    pending = _pending(scoped, lake.id)
    return {"lake": {"id": str(lake.id), "name": lake.name}, "rights": rights, "products": _public(items),
            "blocked": _blocked(items), "prod": _prod(items), "needs_approval": needs,
            "approver": {"name": approver_name} if approver_name else None,
            "pending_request": {"id": str(pending.id), "requested_at": pending.requested_at.isoformat()} if pending else None}


class LakeDeletionIn(BaseModel):
    confirm_name: str | None = None                 # required when any product is in Prod
    reason: str | None = Field(default=None, max_length=2000)


@router.post("/lakes/{lake_id}/deletion", dependencies=[Depends(requires("lake.delete"))])
def delete_lake(lake_id: uuid.UUID, body: LakeDeletionIn, scoped: TenantSession = Depends(get_scoped),
                principal: Principal = Depends(get_principal),
                caps: CapabilitiesClient = Depends(get_capabilities)) -> dict[str, Any]:
    """Delete the lake with every product in it -- or, when an owner's products are in Prod, ask for approval and
    delete nothing yet."""
    lake = _lake(scoped, lake_id)
    rights = _rights(scoped, principal, caps, lake)
    if not rights["can_delete"]:
        raise HelixError(code="lake.delete_refused", status=403, message=rights["reason"])
    items = _contents(scoped, principal, caps, lake)
    if blocked := _blocked(items):
        raise HelixError(code="lake.delete_blocked", status=409,
                         message="These products keep the lake from being deleted. Ask their owner or an admin. "
                                 + " ".join(blocked))
    prod = _prod(items)
    if prod and (body.confirm_name or "").strip() != lake.name:
        raise invalid_action(message=f"Prod is involved: type the lake's name ({lake.name}) to confirm.")
    if _needs_approval(items):
        if _pending(scoped, lake.id):
            raise HelixError(code="lake.delete_pending", status=409,
                             message="A request to delete this lake is already waiting for approval.")
        approver, approver_name = _approver(scoped, lake)
        payload = {"lake_name": lake.name, "products": [{"id": i["id"], "name": i["name"]} for i in items],
                   "prod": prod}
        request_id = pd._one(scoped, """
            INSERT INTO helix_approval_request (org_id, subject_type, subject_id, scope_path, requested_by, request_to,
                                                decision, self_approved, justification, payload)
            VALUES (helix_current_org(), 'lake_deletion', :l, :sp, :by, :to, 'pending', false, :why,
                    CAST(:payload AS jsonb))
            RETURNING id""", l=lake.id, sp=_scope(scoped, lake), by=principal.user_id, to=approver, why=body.reason,
                                 payload=json.dumps(payload)).id
        from .approver import resolve_approvers  # noqa: PLC0415
        from .notify import notify_many  # noqa: PLC0415

        notify_many(scoped, resolve_approvers(scoped.principal.org_id, _scope(scoped, lake),
                                              exclude_principal_id=principal.user_id),
                    kind="lake.deletion_requested", subject_type="lake_deletion", subject_id=lake.id,
                    title=f'Delete the lake "{lake.name}" ({_prod_label(prod)})?', link="/work")
        scoped.session.commit()
        return {"lake_deleted": False, "products_deleted": 0,
                "requested": {"id": str(request_id), "approver_name": approver_name}}
    retired = _delete_lake(scoped, lake, items, why=(body.reason or "").strip() or "deleted", via="direct")
    scoped.session.commit()
    return {"lake_deleted": True, "products_deleted": len(items), "versions_retired": retired, "requested": None}


def decide(req, approve: bool, reason: str, scoped: TenantSession, principal: Principal,
           caps: CapabilitiesClient) -> dict[str, Any]:
    """A 'lake_deletion' request, approved or rejected. `product_deletion_routes._decide` has already checked it is
    pending, in the decider's scope, and not their own."""
    from .. import ledger  # noqa: PLC0415
    from .notify import notify  # noqa: PLC0415

    payload = req.payload or {}
    lake = pd._one(scoped, "SELECT id, name, key, workspace_id, owner_user_id FROM helix_lakes "
                           "WHERE id = :l AND deleted_at IS NULL", l=req.subject_id)
    if lake is None:   # deleted some other way since
        scoped.session.execute(sqltext("""
            UPDATE helix_approval_request SET decision = 'withdrawn', reviewed_by = :by, reviewed_at = now(),
                   updated_at = now() WHERE id = :r"""), {"by": principal.user_id, "r": req.id})
        scoped.session.commit()
        raise invalid_action(message="That lake no longer exists; the request was closed.")
    if not _rights(scoped, principal, caps, lake)["prod_direct"]:
        raise HelixError(code="lake.delete_refused", status=403,
                         message="Only a workspace admin or super admin over this lake can decide this request.")
    items = _contents(scoped, principal, caps, lake)
    if approve and (blocked := _blocked(items) + [f"{i['name']}: you cannot delete its Prod versions."
                                                  for i in items if i["may_delete"] and not i["prod_direct"]
                                                  and any(v["stage"] == "prod" for v in i["versions"])]):
        raise HelixError(code="lake.delete_blocked", status=409,
                         message="You cannot delete everything in this lake: " + " ".join(blocked))
    ledger.write(scoped, event_type="lake.deletion.approved" if approve else "lake.deletion.rejected",
                 actor=ledger.Actor.user(principal.user_id), subject_kind="lake", subject_id=lake.id, lake_id=lake.id,
                 payload={"request_id": str(req.id), "reason": reason, **payload})
    scoped.session.execute(sqltext("""
        UPDATE helix_approval_request
           SET decision = :d, reviewed_by = :by, reviewed_at = now(), updated_at = now(),
               payload = COALESCE(payload, '{}'::jsonb) || jsonb_build_object('decision_reason', CAST(:why AS text))
         WHERE id = :r"""), {"d": "approved" if approve else "rejected", "by": principal.user_id, "r": req.id,
                              "why": reason})
    name = lake.name
    if approve:
        _delete_lake(scoped, lake, items, why=reason, via=f"request {req.id}", keep_request=req.id)
    notify(scoped, recipient=req.requested_by, kind="lake.deletion_decided", subject_type="lake_deletion",
           subject_id=req.subject_id, link="/work",
           title=f'Deleting the lake "{name}" was {"approved" if approve else "rejected"}.')
    scoped.session.commit()
    return {"request_id": str(req.id), "decision": "approved" if approve else "rejected", "lake_deleted": approve,
            "products_deleted": len(items) if approve else 0}
