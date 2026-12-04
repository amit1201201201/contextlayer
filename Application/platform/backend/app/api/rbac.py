"""/platform/v1/rbac — roles and their actions, for BOTH products.

This is the read/write side of the thing that already made the control plane
worth building. `platform_roles` carries an `app` column and
`platform_action_catalogue` a `plane`, so one table answers "what may a Helix
reviewer do" and "what may an AgentCore developer do" without either product
owning the other's answer:

    platform_roles             11 rows   6 agentcore + 5 helix
    platform_action_catalogue  52        41 agentcore + 11 helix
    platform_role_actions     186 mappings

None of those tables carries an org_id -- a role definition is a property of
the PRODUCT, not of a tenant. So every query here runs in operator_tx, and
`WHERE org_id = ...` would be a mistake rather than a safety measure.

WHAT EDITING THESE ROWS DOES. It changes what AgentCore enforces. That was not
always true -- AgentCore used to read its own agentcore_role_permission matrix
until a flag was flipped, and this module reported an `enforcement_live` field
so the console could warn that an edit would silently have no effect. The flag
is gone, AgentCore resolves every permission from here, and the field went with
the warning it existed for.
"""
from __future__ import annotations

import os
import uuid
from typing import Any, Literal

from fastapi import APIRouter, Depends, Request, status
from pydantic import BaseModel, Field
from sqlalchemy import text

from app.api.tenancy import _engine, fail
from app.db.session import operator_tx
from app.deps.auth import require_operator, require_service_or_operator

router = APIRouter(prefix="/platform/v1/rbac", tags=["rbac"])

App = Literal["agentcore", "helix"]


class RoleOut(BaseModel):
    id: uuid.UUID
    app: str
    key: str
    display_name: str | None = None
    is_bundle: bool | None = None
    is_read_only: bool | None = None
    can_approve: bool | None = None
    min_scope_type: str | None = None
    action_count: int = 0


class ActionOut(BaseModel):
    key: str
    plane: str
    description: str | None = None
    risk_class: str | None = None
    requires_mfa_freshness: bool | None = None


class RoleIn(BaseModel):
    app: App
    key: str = Field(min_length=1, max_length=64, pattern=r"^[a-z][a-z0-9_]*$")
    display_name: str | None = None
    min_scope_type: str | None = None


class ActionSetIn(BaseModel):
    action_keys: list[str]


@router.get("/apps")
async def list_apps(request: Request,
                    operator: dict = Depends(require_operator)) -> Any:
    """The products this catalogue covers, with their counts.

    Driven from the data rather than a hardcoded list, so a third product
    appears here the moment it has roles instead of when someone remembers to
    edit a constant.
    """
    async with operator_tx(_engine(request)) as conn:
        rows = (await conn.execute(text("""
            SELECT r.app,
                   COUNT(DISTINCT r.id) AS roles,
                   (SELECT COUNT(*) FROM platform_action_catalogue c
                     WHERE c.plane = r.app AND c.deprecated_at IS NULL) AS actions
              FROM platform_roles r
             GROUP BY r.app ORDER BY r.app
        """))).mappings().all()
    return [dict(r)
            for r in rows]


@router.get("/roles", response_model=list[RoleOut])
async def list_roles(request: Request, app: App | None = None,
                     operator: dict = Depends(require_operator)) -> Any:
    async with operator_tx(_engine(request)) as conn:
        rows = (await conn.execute(text("""
            SELECT r.id, r.app, r.key, r.display_name, r.is_bundle,
                   r.is_read_only, r.can_approve, r.min_scope_type,
                   COUNT(ra.action_key) AS action_count
              FROM platform_roles r
              LEFT JOIN platform_role_actions ra ON ra.role_id = r.id
             WHERE (CAST(:app AS text) IS NULL OR r.app = CAST(:app AS text))
             GROUP BY r.id, r.app, r.key, r.display_name, r.is_bundle,
                      r.is_read_only, r.can_approve, r.min_scope_type
             ORDER BY r.app, r.key
        """), {"app": app})).mappings().all()
    return [dict(r) for r in rows]


@router.get("/actions", response_model=list[ActionOut])
async def list_actions(request: Request, app: App | None = None,
                       operator: dict = Depends(require_operator)) -> Any:
    """The catalogue, filtered to one product.

    Deprecated actions are excluded: they exist so an old binding still
    resolves, not so somebody can grant one afresh from a checkbox.
    """
    async with operator_tx(_engine(request)) as conn:
        rows = (await conn.execute(text("""
            SELECT key, plane, description, risk_class, requires_mfa_freshness
              FROM platform_action_catalogue
             WHERE deprecated_at IS NULL
               AND (CAST(:app AS text) IS NULL OR plane = CAST(:app AS text))
             ORDER BY plane, key
        """), {"app": app})).mappings().all()
    return [dict(r) for r in rows]


@router.get("/matrix")
async def matrix(request: Request, app: App = "helix",
                 caller: dict = Depends(require_service_or_operator)) -> Any:
    """The whole role/action matrix for one product, in one call.

    HELIX-RBAC-PLAN Part 5, Phase 4 items 11 and 12. The console needed to
    show "who may do what" and had no way to ask: `/roles` and `/actions`
    exist, but stitching them meant one call per role, and both are
    `require_operator` -- a HUMAN session. Helix reaches the control plane with
    a service key, so a product-side page could not have called them at all.

    That is the same defect `/orgs/{id}/bindings` had, where the guard admitted
    only operators and every service got a 401 forever, so every department
    resolved to "no admin". `require_service_or_operator` is the fix in both
    places.

    READ-ONLY, AND DELIBERATELY SO. The console shows the matrix; it does not
    edit it. `PUT /roles/{id}/actions` already exists for that and carries its
    own guard. A page that could edit the matrix from the product side would
    let a workspace admin widen their own role.

    THE DESCRIPTIONS COME FROM THE CATALOGUE, which is item 12: "document the
    five personas in product language". A hand-written page describing the
    roles is a second copy of the model -- it is D3 again, in prose, and it
    goes stale silently because nothing compares it to anything.
    """
    async with operator_tx(_engine(request)) as conn:
        roles = (await conn.execute(text("""
            SELECT id, key, display_name, min_scope_type, can_approve, is_read_only
              FROM platform_roles WHERE app = CAST(:app AS text) ORDER BY key
        """), {"app": app})).mappings().all()
        actions = (await conn.execute(text("""
            SELECT key, description, risk_class, requires_mfa_freshness
              FROM platform_action_catalogue
             WHERE plane = CAST(:app AS text) AND deprecated_at IS NULL
             ORDER BY key
        """), {"app": app})).mappings().all()
        held = (await conn.execute(text("""
            SELECT r.key AS role_key, ra.action_key
              FROM platform_role_actions ra
              JOIN platform_roles r ON r.id = ra.role_id
             WHERE r.app = CAST(:app AS text)
        """), {"app": app})).mappings().all()

    by_role: dict[str, list[str]] = {r["key"]: [] for r in roles}
    for row in held:
        by_role.setdefault(row["role_key"], []).append(row["action_key"])

    return {
        "app": app,
        "roles": [
            {**{k: (str(v) if k == "id" else v) for k, v in dict(r).items()},
             "action_keys": sorted(by_role.get(r["key"], []))}
            for r in roles
        ],
        "actions": [dict(a) for a in actions],
        "note": (
            "Read-only. Roles are edited in the control plane, never from a "
            "product surface -- a page that could widen a role would let its "
            "holder widen their own."
        ),
    }


@router.get("/roles/{role_id}/actions")
async def role_actions(role_id: uuid.UUID, request: Request,
                       operator: dict = Depends(require_operator)) -> Any:
    async with operator_tx(_engine(request)) as conn:
        role = (await conn.execute(
            text("SELECT id, app, key FROM platform_roles WHERE id = :i"),
            {"i": role_id})).mappings().first()
        if role is None:
            raise fail(404, "not_found", "role_not_found", "No such role.")
        keys = (await conn.execute(
            text("SELECT action_key FROM platform_role_actions"
                 " WHERE role_id = :i ORDER BY action_key"),
            {"i": role_id})).scalars().all()
    return {"role_id": str(role_id), "app": role["app"], "key": role["key"],
            "action_keys": list(keys)}


@router.put("/roles/{role_id}/actions")
async def set_role_actions(role_id: uuid.UUID, body: ActionSetIn, request: Request,
                           operator: dict = Depends(require_operator)) -> Any:
    """Replace a role's action set. The whole set, in one transaction.

    REPLACE, not merge, because that is what the screen does: the operator
    sees every checkbox and saves the state they are looking at. A merge would
    make unticking a box do nothing, which reads as the save having failed.

    Every key is checked against the catalogue AND against the role's own
    product. Without the second check a Helix action can be granted to an
    AgentCore role -- the row inserts happily, resolves nowhere, and looks
    correct on the screen that created it.
    """
    async with operator_tx(_engine(request)) as conn:
        role = (await conn.execute(
            text("SELECT id, app FROM platform_roles WHERE id = :i"),
            {"i": role_id})).mappings().first()
        if role is None:
            raise fail(404, "not_found", "role_not_found", "No such role.")

        wanted = sorted(set(body.action_keys))
        if wanted:
            valid = set((await conn.execute(text("""
                SELECT key FROM platform_action_catalogue
                 WHERE key = ANY(:keys) AND plane = :app
                   AND deprecated_at IS NULL
            """), {"keys": wanted, "app": role["app"]})).scalars().all())
            unknown = [k for k in wanted if k not in valid]
            if unknown:
                raise fail(422, "unprocessable", "unknown_actions",
                           f"Not actions of {role['app']}, or deprecated: "
                           f"{', '.join(unknown[:8])}")

        await conn.execute(
            text("DELETE FROM platform_role_actions WHERE role_id = :i"),
            {"i": role_id})
        if wanted:
            await conn.execute(text("""
                INSERT INTO platform_role_actions (role_id, action_key)
                SELECT :i, unnest(CAST(:keys AS text[]))
            """), {"i": role_id, "keys": wanted})

        # THE SAVE HAD NO EFFECT ANYBODY COULD SEE.
        #
        # A role's effective action set just changed, and every product caches
        # capabilities against `platform_principals.capabilities_epoch`. Every
        # MIGRATION that touches these rows bumps it — 0023 and 0032 both do,
        # both saying why — and this, the one path an operator actually uses,
        # did not. So Access Control wrote the rows correctly and the product
        # went on serving the old set until a session happened to refresh:
        # revoking a page in the console left it on the rail, which reads as
        # the editor being decorative.
        #
        # In the SAME transaction as the write. Bumped afterwards, a failure
        # between the two leaves the rows changed and every cache still keyed
        # to the set they replaced — the same invisibility, harder to spot.
        await conn.execute(text("""
            UPDATE platform_principals p
               SET capabilities_epoch = COALESCE(capabilities_epoch, 0) + 1,
                   updated_at = now()
             WHERE EXISTS (
                 SELECT 1 FROM platform_role_bindings b
                  WHERE b.subject_id = p.id
                    AND b.role_id = :i
                    AND b.revoked_at IS NULL
                    AND (b.valid_to IS NULL OR b.valid_to > now()))
        """), {"i": role_id})

    return {"role_id": str(role_id), "action_keys": wanted}


@router.post("/roles", response_model=RoleOut,
             status_code=status.HTTP_201_CREATED)
async def create_role(body: RoleIn, request: Request,
                      operator: dict = Depends(require_operator)) -> Any:
    """A new role, with no actions. Granting them is the next call.

    Deliberately born empty rather than copied from a similar role: a new role
    that silently arrives with 35 permissions is how privilege spreads without
    anyone deciding to spread it.
    """
    async with operator_tx(_engine(request)) as conn:
        dupe = (await conn.execute(
            text("SELECT 1 FROM platform_roles WHERE app = :a AND key = :k"),
            {"a": body.app, "k": body.key})).scalar()
        if dupe:
            raise fail(409, "conflict", "role_exists",
                       f"{body.app} already has a role keyed '{body.key}'.")
        row = (await conn.execute(text("""
            INSERT INTO platform_roles (app, key, display_name, min_scope_type)
            VALUES (:a, :k, :d, :m)
            RETURNING id, app, key, display_name, is_bundle, is_read_only,
                      can_approve, min_scope_type
        """), {"a": body.app, "k": body.key,
               "d": body.display_name or body.key.replace("_", " ").title(),
               "m": body.min_scope_type})).mappings().one()
    return {**dict(row), "action_count": 0}
