"""Deleting a context product, or some of its released versions (docs/agent-product-deletion-plan.md, phase D2).

**Who.** The product's owner, a workspace admin whose scope covers the product's workspace, or a super admin -- each
holding `product.delete` (catalogue `helix.product.delete`, platform migration 0039). Root is refused by
`governance.resolve` like everywhere else. The owner deletes UAT versions directly; whatever they ask to delete in
Prod waits on the approval spine (`subject_type = 'product_deletion'`) for a workspace admin or super admin, and the
person who asked can never be the one who decides. Anything touching Prod needs the product's name typed in.

**What "delete" is.** Nothing a product produced is erased -- concepts, edges, revisions and the ledger are kept by
design (`RETAINED_TABLES`). So:

* a VERSION is RETIRED: it stops serving (the suspension `pep.authorise` already honours), every grant and share
  pinned to it is revoked, a pending release request on it is withdrawn, and if its stage pointed at it the stage
  falls back to the newest other version already released there -- or to none. Nothing is re-activated, and unlike a
  stop it cannot be undone: start, the release gates and rollback refuse a retired version (migration 0084).
* the PRODUCT is TOMBSTONED: every version retired, every grant and share of the product revoked, its refresh
  policies switched off, both stage pointers cleared, `deleted_at` set (every listing and by-id read filters it) and
  its key rewritten so the name can be used again.

A version in Helix is one row that moves from UAT to Prod, so each version appears once, under the stage it is at.
Every step is written to the ledger before it is made.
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
from .deps import CapabilitiesClient, get_capabilities, get_principal, get_scoped, requires
from .release_routes import _scope_covered, _version_scope

router = APIRouter(prefix="/helix/api/v1", tags=["product deletion"])

CAPABILITY = {"product.delete", "helix.product.delete", "*"}
ADMIN_ROLES = ("workspace_admin", "super_admin")


def _one(scoped: TenantSession, sql: str, **params: Any):
    return scoped.session.execute(sqltext(sql), params).first()


# A principal may carry no display name while the person behind it does (as `/operations/products` resolves it).
_NAME = "COALESCE(own.display_name, ownp.display_name, own.email)"
_PEOPLE = "FROM platform_principals own LEFT JOIN platform_persons ownp ON ownp.id = own.person_id"


def _all(scoped: TenantSession, sql: str, **params: Any):
    return scoped.session.execute(sqltext(sql), params).all()


# ----------------------------------------------------------------------------- who may delete
def _rights(scoped: TenantSession, principal: Principal, caps: CapabilitiesClient, product) -> dict[str, Any]:
    from ..autopilot import governance  # noqa: PLC0415

    acting = governance.resolve(principal, capabilities_client=caps)   # refuses root and service accounts
    if not CAPABILITY & set(acting.capabilities):
        return {"can_delete": False, "prod_direct": False, "acting_as": None,
                "reason": "Your role does not have the product.delete permission."}
    scope = _version_scope(scoped, product.id)
    if acting.role in ADMIN_ROLES and _scope_covered(tuple(principal.scope_paths or ()), scope):
        return {"can_delete": True, "prod_direct": True, "acting_as": acting.role, "reason": None}
    if product.owner_user_id and str(product.owner_user_id) == str(principal.user_id):
        return {"can_delete": True, "prod_direct": False, "acting_as": "owner", "reason": None}
    return {"can_delete": False, "prod_direct": False, "acting_as": None,
            "reason": "Only the product's owner, its workspace admin or the organisation's super admin can delete it."}


def _product(scoped: TenantSession, product_id: uuid.UUID):
    row = _one(scoped, """
        SELECT id, name, key, lake_id, workspace_id, owner_user_id, current_uat_version_id, current_prod_version_id
          FROM helix_context_products WHERE id = :p AND deleted_at IS NULL""", p=product_id)
    if row is None:
        raise not_found(message="No such context product.")
    return row


# ----------------------------------------------------------------------------- what is released
def _versions(scoped: TenantSession, product) -> list[dict[str, Any]]:
    """Every version not yet retired, Prod first, newest first, with what serves and what is tied to it."""
    rows = _all(scoped, """
        SELECT v.id, v.version, v.stage, v.approved_at, v.promoted_at, v.serving_suspended,
               (SELECT count(*) FROM helix_consumption_grants g
                 WHERE g.product_version_id = v.id AND g.revoked_at IS NULL AND g.service_account_id IS NULL) AS grants,
               (SELECT count(*) FROM helix_consumption_grants g
                 WHERE g.product_version_id = v.id AND g.revoked_at IS NULL AND g.service_account_id IS NOT NULL) AS shares
          FROM helix_product_versions v
         WHERE v.product_id = :p AND v.retired_at IS NULL
         ORDER BY (v.stage = 'prod') DESC, COALESCE(v.promoted_at, v.approved_at, v.created_at) DESC""", p=product.id)
    out = []
    for r in rows:
        released = r.promoted_at is not None if r.stage == "prod" else r.approved_at is not None
        pointer = product.current_prod_version_id if r.stage == "prod" else product.current_uat_version_id
        out.append({"id": str(r.id), "version": r.version, "stage": r.stage, "released": released,
                    "candidate": r.stage == "uat" and r.approved_at is None,
                    "live": pointer is not None and str(pointer) == str(r.id), "stopped": bool(r.serving_suspended),
                    "grants": r.grants, "shares": r.shares,
                    "released_at": (r.promoted_at or r.approved_at).isoformat() if (r.promoted_at or r.approved_at) else None})
    return out


def after(rows: list[dict[str, Any]], removed: set[str]) -> dict[str, str | None]:
    """{stage: the version that serves it afterwards, or None}, only for stages whose live version is removed: the
    newest other version already released there. Nothing un-released or retired is ever brought back."""
    out: dict[str, str | None] = {}
    for stage in ("prod", "uat"):
        live = next((v for v in rows if v["stage"] == stage and v["live"]), None)
        if live and live["id"] in removed:
            left = [v for v in rows if v["stage"] == stage and v["released"] and v["id"] not in removed]
            newest = max(left, key=lambda v: v["released_at"] or "", default=None)
            out[stage] = newest["version"] if newest else None
    return out


def _approver(scoped: TenantSession, product) -> tuple[uuid.UUID | None, str | None]:
    from .approver import resolve_approver  # noqa: PLC0415

    approver = resolve_approver(scoped.principal.org_id, _version_scope(scoped, product.id),
                                exclude_principal_id=scoped.principal.user_id)
    if approver is None:
        return None, None
    who = _one(scoped, f"SELECT {_NAME} AS name {_PEOPLE} WHERE own.id = :i", i=approver)
    return approver, who.name if who else None


# ----------------------------------------------------------------------------- doing it
def _revoke(scoped: TenantSession, where: str, params: dict[str, Any], why: str) -> int:
    """Revoke the live grants matching `where`, withdraw any request still waiting on one, and suspend a share's
    service account when nothing else uses it."""
    from ..gateway import identity  # noqa: PLC0415

    rows = _all(scoped, f"""
        UPDATE helix_consumption_grants
           SET state = 'revoked', revoked_at = now(), revoked_by = :by, revoked_reason = :why
         WHERE revoked_at IS NULL AND {where}
        RETURNING id, service_account_id""", by=scoped.principal.user_id, why=why, **params)
    if rows:
        scoped.session.execute(sqltext("""
            UPDATE helix_approval_request SET decision = 'withdrawn', reviewed_by = :by, reviewed_at = now(), updated_at = now()
             WHERE subject_type = 'consumption_grant' AND decision = 'pending' AND subject_id = ANY(:ids)"""),
                               {"by": scoped.principal.user_id, "ids": [r.id for r in rows]})
    for account in {r.service_account_id for r in rows if r.service_account_id}:
        still_used = _one(scoped, "SELECT 1 FROM helix_consumption_grants WHERE service_account_id = :a "
                                  "AND revoked_at IS NULL LIMIT 1", a=account)
        if still_used is None:
            identity.revoke_service_account(scoped, account_id=account, reason=why,
                                            revoked_by=scoped.principal.user_id)
    return len(rows)


def _retire(scoped: TenantSession, product, v: dict[str, Any], rows: list[dict[str, Any]], *, why: str,
            via: str) -> None:
    from .. import ledger  # noqa: PLC0415

    fallback_label = after(rows, {v["id"]}).get(v["stage"], "unchanged")
    ledger.write(scoped, event_type="product.version.retired", actor=ledger.Actor.user(scoped.principal.user_id),
                 subject_kind="product_version", subject_id=uuid.UUID(v["id"]), lake_id=product.lake_id,
                 product_version_id=uuid.UUID(v["id"]),
                 payload={"product_id": str(product.id), "version": v["version"], "stage": v["stage"],
                          "was_live": v["live"], "falls_back_to": fallback_label, "reason": why, "via": via})
    scoped.session.execute(sqltext("""
        UPDATE helix_product_versions
           SET retired_at = now(), retired_by = :by, retired_reason = :why,
               serving_suspended = true, suspended_at = COALESCE(suspended_at, now()),
               suspended_by = COALESCE(suspended_by, :by), suspended_reason = COALESCE(suspended_reason, :why)
         WHERE id = :v AND retired_at IS NULL"""), {"v": v["id"], "by": scoped.principal.user_id, "why": why})
    _revoke(scoped, "product_version_id = :v", {"v": v["id"]}, why)
    scoped.session.execute(sqltext("""
        UPDATE helix_approval_request SET decision = 'withdrawn', reviewed_by = :by, reviewed_at = now(), updated_at = now()
         WHERE subject_type = 'product_version' AND subject_id = :v AND decision = 'pending'"""),
                           {"v": v["id"], "by": scoped.principal.user_id})
    if v["live"]:   # the stage falls back to the newest other version already released there, or to none
        column = "current_prod_version_id" if v["stage"] == "prod" else "current_uat_version_id"
        remaining = [r for r in rows if r["id"] != v["id"]]
        left = [r for r in remaining if r["stage"] == v["stage"] and r["released"]]
        newest = max(left, key=lambda r: r["released_at"] or "", default=None)
        scoped.session.execute(sqltext(f"UPDATE helix_context_products SET {column} = :n WHERE id = :p"),
                               {"n": newest["id"] if newest else None, "p": product.id})
        if newest:
            newest["live"] = True
        v["live"] = False
    v["retired"] = True


def _tombstone(scoped: TenantSession, product, *, why: str, via: str) -> int:
    from .. import ledger  # noqa: PLC0415

    ledger.write(scoped, event_type="product.deleted", actor=ledger.Actor.user(scoped.principal.user_id),
                 subject_kind="context_product", subject_id=product.id, lake_id=product.lake_id,
                 payload={"name": product.name, "key": product.key, "reason": why, "via": via})
    revoked = _revoke(scoped, "product_id = :p", {"p": product.id}, why)
    scoped.session.execute(sqltext("UPDATE helix_pulse_policies SET enabled = false WHERE product_id = :p"),
                           {"p": product.id})
    scoped.session.execute(sqltext("""
        UPDATE helix_approval_request SET decision = 'withdrawn', reviewed_by = :by, reviewed_at = now(), updated_at = now()
         WHERE subject_type = 'product_deletion' AND subject_id = :p AND decision = 'pending'"""),
                           {"p": product.id, "by": scoped.principal.user_id})
    scoped.session.execute(sqltext("""
        UPDATE helix_context_products
           SET deleted_at = now(), deleted_by = :by, current_uat_version_id = NULL, current_prod_version_id = NULL,
               listing_state = 'archived', key = key || '__deleted_' || substr(id::text, 1, 8), updated_at = now()
         WHERE id = :p AND deleted_at IS NULL"""), {"p": product.id, "by": scoped.principal.user_id})
    return revoked


def _label(rows: list[dict[str, Any]]) -> str:
    return ", ".join(f"{r['stage'].upper()} {r['version']}" for r in rows)


# ----------------------------------------------------------------------------- API
@router.get("/products/{product_id}/deletion")
def deletion_preview(product_id: uuid.UUID, scoped: TenantSession = Depends(get_scoped),
                     principal: Principal = Depends(get_principal),
                     caps: CapabilitiesClient = Depends(get_capabilities)) -> dict[str, Any]:
    """What deleting this product involves, for the delete dialog."""
    product = _product(scoped, product_id)
    rights = _rights(scoped, principal, caps, product)
    is_owner = bool(product.owner_user_id) and str(product.owner_user_id) == str(principal.user_id)
    if not rights["can_delete"] and not is_owner:
        raise HelixError(code="product.delete_refused", status=403, message=rights["reason"])
    rows = _versions(scoped, product)
    pending = _one(scoped, """
        SELECT id, payload, requested_at FROM helix_approval_request
         WHERE subject_type = 'product_deletion' AND subject_id = :p AND decision = 'pending'""", p=product.id)
    approver_name = None
    if rights["can_delete"] and not rights["prod_direct"] and any(r["stage"] == "prod" for r in rows):
        approver_name = _approver(scoped, product)[1]
    live_readers = _one(scoped, """
        SELECT count(*) AS n FROM helix_consumption_grants
         WHERE product_id = :p AND revoked_at IS NULL AND product_version_id IS NULL""", p=product.id).n
    return {"product": {"id": str(product.id), "name": product.name, "owner_user_id": str(product.owner_user_id)
                        if product.owner_user_id else None},
            "rights": rights, "versions": rows, "live_readers": live_readers,
            "approver": {"name": approver_name} if approver_name else None,
            "pending_request": {"id": str(pending.id), **(pending.payload or {}),
                                "requested_at": pending.requested_at.isoformat()} if pending else None}


class DeletionIn(BaseModel):
    version_ids: list[uuid.UUID] = Field(default_factory=list)
    delete_product: bool = False                    # every version, then the product itself
    confirm_name: str | None = None                 # required when Prod is involved
    reason: str | None = Field(default=None, max_length=2000)


@router.post("/products/{product_id}/deletion", dependencies=[Depends(requires("product.delete"))])
def delete_versions(product_id: uuid.UUID, body: DeletionIn, scoped: TenantSession = Depends(get_scoped),
                    principal: Principal = Depends(get_principal),
                    caps: CapabilitiesClient = Depends(get_capabilities)) -> dict[str, Any]:
    """Delete the chosen versions, or the whole product. An owner's Prod part waits for approval."""
    product = _product(scoped, product_id)
    rights = _rights(scoped, principal, caps, product)
    if not rights["can_delete"]:
        raise HelixError(code="product.delete_refused", status=403, message=rights["reason"])
    rows = _versions(scoped, product)
    by_id = {r["id"]: r for r in rows}
    unknown = [str(v) for v in body.version_ids if str(v) not in by_id]
    if unknown:
        raise invalid_action(message=f"These are not versions of {product.name}: {', '.join(unknown)}")
    chosen = rows if body.delete_product else [by_id[str(v)] for v in dict.fromkeys(body.version_ids)]
    if not chosen and not body.delete_product:
        raise invalid_action(message="Choose the versions to delete, or delete the product completely.")
    prod = [r for r in chosen if r["stage"] == "prod"]
    if prod and (body.confirm_name or "").strip() != product.name:
        raise invalid_action(message=f"Prod is involved: type the product's name ({product.name}) to confirm.")
    to_request = prod if prod and not rights["prod_direct"] else []
    why = (body.reason or "").strip() or "deleted"
    request_id = None
    if to_request:
        if _one(scoped, "SELECT 1 FROM helix_approval_request WHERE subject_type = 'product_deletion' "
                        "AND subject_id = :p AND decision = 'pending'", p=product.id):
            raise HelixError(code="product.delete_pending", status=409,
                             message="A request to delete this product's Prod versions is already waiting for approval.")
        approver, approver_name = _approver(scoped, product)
        payload = {"versions": [{"id": r["id"], "version": r["version"]} for r in to_request],
                   "delete_product": body.delete_product, "product_name": product.name}
        request_id = _one(scoped, """
            INSERT INTO helix_approval_request (org_id, subject_type, subject_id, scope_path, requested_by, request_to,
                                                decision, self_approved, justification, payload)
            VALUES (helix_current_org(), 'product_deletion', :p, :sp, :by, :to, 'pending', false, :why,
                    CAST(:payload AS jsonb))
            RETURNING id""", p=product.id, sp=_version_scope(scoped, product.id), by=principal.user_id,
                          to=approver, why=body.reason, payload=json.dumps(payload)).id
        from .approver import resolve_approvers  # noqa: PLC0415
        from .notify import notify_many  # noqa: PLC0415

        notify_many(scoped, resolve_approvers(scoped.principal.org_id, _version_scope(scoped, product.id),
                                              exclude_principal_id=principal.user_id),
                    kind="product.deletion_requested", subject_type="product_deletion", subject_id=product.id,
                    title=f'Delete {_label(to_request)} of "{product.name}"'
                          + (" and the product itself" if body.delete_product else "") + "?", link="/work")
    now_rows = [r for r in chosen if r not in to_request]
    takeover = after(rows, {r["id"] for r in now_rows})   # before retiring: `_retire` moves `live` as it goes
    for r in now_rows:
        _retire(scoped, product, r, rows, why=why, via="direct" if rights["prod_direct"] or r["stage"] != "prod"
                else "owner")
    deleted = body.delete_product and not to_request
    if deleted:
        _tombstone(scoped, product, why=why, via="direct")
    scoped.session.commit()
    return {"removed": [{"stage": r["stage"], "version": r["version"]} for r in now_rows],
            "product_deleted": deleted, "after": takeover if not deleted else {},
            "requested": {"id": str(request_id), "versions": [{"stage": "prod", "version": r["version"]}
                                                              for r in to_request],
                          "delete_product": body.delete_product, "approver_name": approver_name}
            if request_id else None}


# ----------------------------------------------------------------------------- the approval spine
@router.get("/deletion-requests", dependencies=[Depends(requires("product.delete"))])
def list_deletion_requests(status: str = "pending", scoped: TenantSession = Depends(get_scoped)) -> dict[str, Any]:
    """Product and lake deletion requests (D2, D4) this person may decide (their scope covers it), or raised."""
    rows = _all(scoped, f"""
        SELECT r.id, r.subject_type, r.subject_id, r.scope_path, r.requested_by, r.requested_at, r.decision,
               r.reviewed_at, r.justification, r.payload, p.name AS product, p.lake_id,
               (SELECT {_NAME} {_PEOPLE} WHERE own.id = r.requested_by) AS requester
          FROM helix_approval_request r
          LEFT JOIN helix_context_products p ON r.subject_type = 'product_deletion' AND p.id = r.subject_id
         WHERE r.subject_type IN ('product_deletion', 'lake_deletion') AND (:all_ OR r.decision = :status)
         ORDER BY r.requested_at DESC LIMIT 200""", all_=status == "all", status=status)
    scopes = tuple(getattr(scoped.principal, "scope_paths", ()) or ())
    mine = str(scoped.principal.user_id)
    # A lake request names its lake in `product`/`lake_id` too, and lists its products in Prod in `prod`.
    items = [{"request_id": str(r.id), "kind": "lake" if r.subject_type == "lake_deletion" else "product",
              "product_id": str(r.subject_id), "product": (r.payload or {}).get("product_name")
              or (r.payload or {}).get("lake_name") or r.product,
              "lake_id": str(r.subject_id if r.subject_type == "lake_deletion" else r.lake_id),
              "prod": (r.payload or {}).get("prod", []), "products": (r.payload or {}).get("products", []),
              "versions": (r.payload or {}).get("versions", []),
              "delete_product": bool((r.payload or {}).get("delete_product")), "reason": r.justification,
              "requested_by": str(r.requested_by), "requester": r.requester, "requested_at": r.requested_at.isoformat(),
              "decision": r.decision, "decision_reason": (r.payload or {}).get("decision_reason"),
              "mine": str(r.requested_by) == mine}
             for r in rows if _scope_covered(scopes, r.scope_path) or str(r.requested_by) == mine]
    return {"requests": items, "count": len(items)}


class DecisionIn(BaseModel):
    reason: str = Field(min_length=8, max_length=4000)


def _decide(request_id: uuid.UUID, approve: bool, body: DecisionIn, scoped: TenantSession, principal: Principal,
            caps: CapabilitiesClient) -> dict[str, Any]:
    from .. import ledger  # noqa: PLC0415
    from .notify import notify  # noqa: PLC0415

    req = _one(scoped, """
        SELECT id, subject_type, subject_id, scope_path, requested_by, decision, payload FROM helix_approval_request
         WHERE id = :r AND subject_type IN ('product_deletion', 'lake_deletion')""", r=request_id)
    if req is None or not _scope_covered(tuple(principal.scope_paths or ()), req.scope_path):
        raise not_found(message="No such deletion request.")
    if req.decision != "pending":
        raise invalid_action(message="That request has already been decided.", details={"decision": req.decision})
    if str(req.requested_by) == str(principal.user_id):
        raise invalid_action(message="You asked for this deletion; a second person decides it.",
                             reason_code="MAKER_IS_NOT_CHECKER",
                             remediation="Ask a Workspace Admin or Super Admin to review it.")
    if req.subject_type == "lake_deletion":   # D4: the same checks above, then the lake's own decision
        from .lake_deletion_routes import decide as decide_lake  # noqa: PLC0415

        return decide_lake(req, approve, body.reason, scoped, principal, caps)
    product = _product(scoped, req.subject_id)
    if not _rights(scoped, principal, caps, product)["prod_direct"]:
        raise HelixError(code="product.delete_refused", status=403,
                         message="Only a workspace admin or super admin over this product can decide this request.")
    payload = req.payload or {}
    ledger.write(scoped, event_type="product.deletion.approved" if approve else "product.deletion.rejected",
                 actor=ledger.Actor.user(principal.user_id), subject_kind="context_product", subject_id=product.id,
                 lake_id=product.lake_id, payload={"request_id": str(req.id), "reason": body.reason, **payload})
    scoped.session.execute(sqltext("""
        UPDATE helix_approval_request
           SET decision = :d, reviewed_by = :by, reviewed_at = now(), updated_at = now(),
               payload = COALESCE(payload, '{}'::jsonb) || jsonb_build_object('decision_reason', CAST(:why AS text))
         WHERE id = :r"""), {"d": "approved" if approve else "rejected", "by": principal.user_id, "r": req.id,
                              "why": body.reason})
    removed: list[dict[str, Any]] = []
    deleted = False
    if approve:
        rows = _versions(scoped, product)
        by_id = {r["id"]: r for r in rows}
        for v in payload.get("versions", []):
            if v["id"] in by_id:
                _retire(scoped, product, by_id[v["id"]], rows, why=body.reason, via=f"request {req.id}")
                removed.append(by_id[v["id"]])
        if payload.get("delete_product"):
            for r in [r for r in rows if not r.get("retired")]:   # anything released since the request
                _retire(scoped, product, r, rows, why=body.reason, via=f"request {req.id}")
                removed.append(r)
            _tombstone(scoped, product, why=body.reason, via=f"request {req.id}")
            deleted = True
    notify(scoped, recipient=req.requested_by, kind="product.deletion_decided", subject_type="product_deletion",
           subject_id=product.id, link="/work",
           title=f'Deleting {", ".join("PROD " + v["version"] for v in payload.get("versions", []))} of '
                 f'"{product.name}" was {"approved" if approve else "rejected"}.')
    scoped.session.commit()
    return {"request_id": str(req.id), "decision": "approved" if approve else "rejected",
            "removed": [{"stage": r["stage"], "version": r["version"]} for r in removed], "product_deleted": deleted}


@router.post("/deletion-requests/{request_id}:approve", dependencies=[Depends(requires("product.delete"))])
def approve_deletion(request_id: uuid.UUID, body: DecisionIn, scoped: TenantSession = Depends(get_scoped),
                     principal: Principal = Depends(get_principal),
                     caps: CapabilitiesClient = Depends(get_capabilities)) -> dict[str, Any]:
    return _decide(request_id, True, body, scoped, principal, caps)


@router.post("/deletion-requests/{request_id}:reject", dependencies=[Depends(requires("product.delete"))])
def reject_deletion(request_id: uuid.UUID, body: DecisionIn, scoped: TenantSession = Depends(get_scoped),
                    principal: Principal = Depends(get_principal),
                    caps: CapabilitiesClient = Depends(get_capabilities)) -> dict[str, Any]:
    return _decide(request_id, False, body, scoped, principal, caps)
