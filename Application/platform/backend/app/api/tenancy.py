"""/platform/v1 — tenancy and capabilities.

Leadership §6 tasks 3 (tenancy) and 4 (RBAC), the endpoints 07 §4.3 and §4.2
specify. Identity (task 2) and the approval engine (task 5) build on these.

THE ONE GENUINELY NEW CAPABILITY IS HERE. 07 §4.3, beside
`POST /orgs/{id}/workspaces`:

    "AgentCore has never had a create-department API. This is not a
     replacement of an AgentCore capability; it is the first time the
     capability exists, and it is the most demonstrable win of the whole
     programme."

Verified: `api/organizations.py` and `api/departments.py` each expose exactly
one route, a DELETE. An organisation appears today as a side effect of
`POST /users/` (users.py:1299, :2364) — if the named org does not exist, one is
created with the new user as owner. There is no endpoint for a department at
all.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, Field
from sqlalchemy import text

from app.db.session import operator_tx, tenant_tx
from app.deps.auth import require_operator, require_service_or_operator

router = APIRouter(prefix="/platform/v1", tags=["tenancy"])

App = Literal["agentcore", "helix"]


# --------------------------------------------------------------------------
# The error envelope. 07 §4.1: the SAME object on every non-2xx, always.
# "Never a bare 500, never a silent empty list."
# --------------------------------------------------------------------------
ErrorCode = Literal[
    "bad_request", "unauthenticated", "forbidden", "not_found", "conflict",
    "precondition_failed", "unprocessable", "rate_limited",
    "control_plane_unavailable", "internal",
]


def fail(status_code: int, code: ErrorCode, reason: str, message: str) -> HTTPException:
    return HTTPException(
        status_code=status_code,
        detail={"error": {"code": code, "reason_code": reason, "message": message}},
    )


def _engine(request: Request):
    engine = getattr(request.app.state, "engine", None)
    if engine is None:
        raise fail(503, "control_plane_unavailable", "engine_not_initialised",
                   "The control plane is starting or shutting down.")
    return engine


# --------------------------------------------------------------------------
# Organisations
# --------------------------------------------------------------------------
class OrgIn(BaseModel):
    name: str = Field(min_length=1, max_length=256)
    description: str | None = None
    tier: str = "standard"
    # Which product(s) this organisation is being set up for. Defaults to
    # AgentCore alone rather than both: adding an org to Helix is a decision,
    # and defaulting to both would silently make every org a Helix org.
    products: list[Literal["agentcore", "helix"]] = ["agentcore"]


class OrgOut(BaseModel):
    id: uuid.UUID
    name: str
    description: str | None = None
    tier: str
    status: str
    products: list[str] = []
    created_at: Any = None


def org_slug_from_name(name: str) -> str:
    """The ltree label for an organisation, derived rather than stored.

    `slug` WAS A COLUMN and is not any more. It was never only a display
    value: scope paths are built as `org.<slug>.<label>` and the whole RBAC
    scope tree -- workspaces, role bindings, /me/capabilities -- resolves
    against them, and /oidc/authorize takes it as the parameter that identifies
    which organisation is signing in. Dropping it without a replacement would
    have broken SSO and every scope lookup.

    ltree labels accept only [A-Za-z0-9_], so everything else collapses to an
    underscore. Truncated to 48 characters because an ltree label is bounded at
    256 bytes and a path is several labels deep.
    """
    label = "".join(c if c.isalnum() else "_" for c in name.strip().lower())
    label = "_".join(part for part in label.split("_") if part)
    return (label[:48] or "org")


#: MUST equal `_WORKSPACE_NS` in contextlayer `build_routes.py` and in platform
#: migration 0025. Helix derived workspace ids from it for as long as nothing
#: created them, so those ids are already stored in ten Helix tables; an
#: organisation's default workspace has to keep answering to the same value.
_WORKSPACE_NS = uuid.UUID("6f1b6a2e-0d3a-5a9f-9c1e-3b7d5a2f4c88")


def _derived_workspace_id(org_id) -> uuid.UUID:
    return uuid.uuid5(_WORKSPACE_NS, f"helix:workspace:{org_id}")


@router.post("/orgs", response_model=OrgOut, status_code=status.HTTP_201_CREATED)
async def create_org(body: OrgIn, request: Request,
                     operator: dict = Depends(require_operator)) -> Any:
    """Create an organisation. Platform operator only.

    This is the call that replaces AgentCore's side effect. The org lands in
    `platform_orgs`, which BOTH products read — so it is created once and both
    see it. That sentence is the entire reason the control plane exists.

    Runs in operator_tx (no tenant context) because platform_orgs is
    allowlisted global: it DEFINES tenancy and so cannot be tenant-owned.
    """
    async with operator_tx(_engine(request)) as conn:
        # Uniqueness is on the DERIVED label, not on the name. Two orgs whose
        # names differ only in punctuation ("Acme, Inc." and "Acme Inc")
        # collapse to the same ltree label, and two scope trees rooted at the
        # same path is a silent authorisation merge.
        label = org_slug_from_name(body.name)
        dupe = (await conn.execute(text(
            "SELECT name FROM platform_organizations"))).scalars().all()
        clash = next((n for n in dupe if org_slug_from_name(n) == label), None)
        if clash is not None:
            raise fail(409, "conflict", "name_taken",
                       f"'{clash}' already resolves to the scope label "
                       f"'{label}'. Choose a more distinct name.")
        row = (await conn.execute(text("""
            INSERT INTO platform_organizations
                   (name, description, tier, products, status, created_by)
            VALUES (:name, :description, :tier, CAST(:products AS text[]),
                    'active', CAST(:actor AS uuid))
            RETURNING id, name, description, tier, status, products, created_at
        """), {**body.model_dump(exclude={"products"}),
               "products": list(dict.fromkeys(body.products)) or ["agentcore"],
               "actor": operator.get("person_id")})).mappings().one()

        # EVERY ORGANISATION GETS A WORKSPACE, in the same transaction.
        #
        # A workspace is where product work hangs, and until this existed
        # nothing created one: Helix DERIVED an id (`bootstrap_workspace`)
        # because an organisation with no workspace could not hold a lake, and
        # that derived id named a row the control plane had never recorded.
        #
        # Creating it here is what lets the derivation be removed and the
        # foreign key on `helix_*.workspace_id` be added -- with no workspace,
        # a brand-new organisation would be unable to create anything and the
        # constraint would be the thing that told them.
        #
        # For every org, not only Helix ones. An organisation that adds Helix
        # later would otherwise have no workspace at the moment it needs one,
        # and the alternative -- letting the product create its own -- is the
        # cross-product write this whole design removes. One row is cheaper
        # than that.
        await conn.execute(text("""
            INSERT INTO platform_org_units
                   (id, org_id, kind, parent_id, key, name, scope_path, status,
                    created_by, updated_by)
            VALUES (:id, :org, 'workspace', NULL, 'default',
                    'Default workspace', text2ltree(:path), 'active',
                    CAST(:actor AS uuid), CAST(:actor AS uuid))
            ON CONFLICT (id) DO NOTHING
        """), {
            # THE ID HELIX WOULD HAVE DERIVED. Platform migration 0025 used the
            # same uuid5, so an estate migrated before this change and an
            # organisation created after it end up with the same id for the
            # same organisation -- and any Helix row written during the
            # fallback window already points at it.
            "id": str(_derived_workspace_id(row["id"])),
            "org": str(row["id"]),
            "path": f"org.{label}.default",
            "actor": operator.get("person_id"),
        })
    return dict(row)


@router.get("/orgs", response_model=list[OrgOut])
async def list_orgs(request: Request, app: App | None = None,
                    operator: dict = Depends(require_operator)) -> Any:
    async with operator_tx(_engine(request)) as conn:
        rows = (await conn.execute(text(
            "SELECT id, name, description, tier, status, products, created_at "
            "  FROM platform_organizations"
            " WHERE (CAST(:app AS text) IS NULL"
            "        OR CAST(:app AS text) = ANY(products))"
            " ORDER BY name"), {"app": app})).mappings().all()
    return [dict(r) for r in rows]


class OrgDeleteIn(BaseModel):
    confirm_name: str


@router.post("/orgs/{org_id}:delete")
async def delete_org(org_id: uuid.UUID, body: OrgDeleteIn, request: Request,
                     operator: dict = Depends(require_operator)) -> Any:
    """Delete an organisation -- RESTORABLY (deletion plan U3). Platform operator (root) only, with its name typed.

    Nothing is erased: the status becomes `soft_deleted`, which is what both products ask before running anything
    for it (the run API, triggers, Teams, agent-to-agent, Helix tokens and serving, Helix background work), and what
    sign-in, refresh and `/me/orgs` now refuse. Everyone in it is signed out here. Agent Fabric's own sweep then stops
    the deployments and triggers that were running and remembers them, so `:restore` brings back exactly those.
    """
    engine = _engine(request)
    async with operator_tx(engine) as conn:
        org = (await conn.execute(text("SELECT id, name, status FROM platform_organizations WHERE id = :o"),
                                  {"o": org_id})).mappings().first()
        if org is None:
            raise fail(404, "not_found", "org_not_found", "No such organisation.")
        if body.confirm_name.strip() != org["name"]:
            raise fail(422, "unprocessable", "confirm_name", f"Type {org['name']} to delete it.")
        await conn.execute(text("""
            UPDATE platform_organizations SET status = 'soft_deleted', soft_delete_at = COALESCE(soft_delete_at, now()),
                   updated_at = now()
             WHERE id = :o"""), {"o": org_id})
    # EXPLICIT org_id ON EVERY STATEMENT, not only the tenant context: a connection whose role bypasses row-level
    # security (the local superuser) would otherwise sign out every organisation -- which it did, once.
    async with tenant_tx(engine, org_id) as conn:
        persons = (await conn.execute(text(
            "SELECT DISTINCT person_id FROM platform_principals WHERE org_id = :o AND person_id IS NOT NULL"),
            {"o": org_id})).scalars().all()
        await conn.execute(text(
            "UPDATE platform_principals SET capabilities_epoch = capabilities_epoch + 1 WHERE org_id = :o"), {"o": org_id})
        await conn.execute(text(
            "UPDATE platform_sessions SET revoked_at = now() WHERE org_id = :o AND revoked_at IS NULL"), {"o": org_id})
    signed_out = 0
    from app import redis_support
    if redis_support.is_enabled():
        async with operator_tx(engine) as conn:
            from app.api.auth import _revocation_ttl
            ttl = await _revocation_ttl(conn)
        for person in persons:
            signed_out += bool(await redis_support.revoke_person(person, ttl))
    return {"id": str(org_id), "name": org["name"], "status": "soft_deleted", "people_signed_out": signed_out}


@router.post("/orgs/{org_id}:restore")
async def restore_org(org_id: uuid.UUID, request: Request, operator: dict = Depends(require_operator)) -> Any:
    """Bring a deleted organisation back. Its people can sign in again, and Agent Fabric's sweep restarts the
    deployments and triggers that were running when it was deleted -- and only those."""
    async with operator_tx(_engine(request)) as conn:
        row = (await conn.execute(text("""
            UPDATE platform_organizations SET status = 'active', soft_delete_at = NULL, updated_at = now()
             WHERE id = :o AND status = 'soft_deleted' RETURNING name"""), {"o": org_id})).first()
        if row is None:
            exists = (await conn.execute(text("SELECT status FROM platform_organizations WHERE id = :o"),
                                         {"o": org_id})).scalar()
            if exists is None:
                raise fail(404, "not_found", "org_not_found", "No such organisation.")
            raise fail(409, "conflict", "not_deleted", f"That organisation is {exists}, not deleted.")
    return {"id": str(org_id), "name": row[0], "status": "active"}


# --------------------------------------------------------------------------
# The scope tree — domains and workspaces are ONE table (decision 009 R3)
# --------------------------------------------------------------------------
class OrgUnitIn(BaseModel):
    kind: Literal["domain", "workspace"]
    key: str = Field(min_length=1, max_length=64)
    name: str = Field(min_length=1, max_length=256)
    parent_id: uuid.UUID | None = None


class OrgUnitOut(BaseModel):
    id: uuid.UUID
    kind: str
    key: str
    name: str
    scope_path: str
    status: str | None


async def _org_slug(conn, org_id: uuid.UUID) -> str:
    slug = (await conn.execute(
        text("SELECT name FROM platform_organizations WHERE id = :o"),
        {"o": org_id})).scalar()
    if not slug:
        # 07 §4.1.c: a valid-but-foreign id returns not_found, NEVER forbidden.
        # Existence must not leak through the choice of status code.
        raise fail(404, "not_found", "org_not_found", "No such organisation.")
    # DERIVED, because `slug` is no longer a column. Both callers feed this
    # straight into an ltree path, so it has to be the label form, not the
    # display name -- returning "Acme, Inc." here would build an invalid path.
    return org_slug_from_name(slug)


@router.post("/orgs/{org_id}/workspaces", response_model=OrgUnitOut,
             status_code=status.HTTP_201_CREATED)
async def create_workspace(org_id: uuid.UUID, body: OrgUnitIn, request: Request,
                           caller: dict = Depends(require_service_or_operator)) -> Any:
    """NET-NEW CAPABILITY. AgentCore has never had this endpoint.

    A SERVICE MAY CALL IT, not only an operator. Helix appoints a Workspace
    Admin from its admin page, and appointing one is how a workspace comes into
    existence -- the same way AgentCore's Department Admin creates a
    department. Operator-only meant the role that RUNS a workspace could only
    ever be granted over a workspace somebody had already made in the control
    plane console. The product calling this is the product that already holds
    the organisation's principals and bindings.

    A workspace may sit under a domain (`parent_id`) or directly under the org.
    A domain is always a root — enforced by `org_units_domain_is_root`, so a
    bad parent is refused by the database rather than by this handler.
    """
    engine = _engine(request)
    async with operator_tx(engine) as conn:
        slug = await _org_slug(conn, org_id)

    async with tenant_tx(engine, org_id) as conn:
        parent_path = None
        if body.parent_id:
            parent_path = (await conn.execute(text(
                "SELECT scope_path::text FROM platform_org_units "
                "WHERE id = :p AND kind = 'domain' "
                "  AND org_id = app_current_org()"), {"p": body.parent_id})).scalar()
            if parent_path is None:
                raise fail(422, "unprocessable", "parent_scope_not_found",
                           "parent_id must name a domain in this organisation.")
        # ltree labels admit [A-Za-z0-9_] only, so a key with a hyphen -- which
        # the slug pattern allows -- would make an invalid path. Normalise here
        # rather than let PostgreSQL reject it with a syntax error.
        label = body.key.replace("-", "_")
        scope_path = f"{parent_path}.{label}" if parent_path else f"org.{slug.replace('-', '_')}.{label}"

        try:
            row = (await conn.execute(text("""
                INSERT INTO platform_org_units
                  (org_id, kind, parent_id, key, name, scope_path, status)
                VALUES (:org, :kind, :parent, :key, :name, :path,
                        CASE WHEN :kind = 'workspace' THEN 'active' ELSE NULL END)
                RETURNING id, kind, key, name, scope_path::text AS scope_path, status
            """), {"org": org_id, "kind": body.kind, "parent": body.parent_id,
                   "key": body.key, "name": body.name,
                   "path": scope_path})).mappings().one()
        except Exception as exc:  # noqa: BLE001
            if "unique" in str(exc).lower() or "duplicate" in str(exc).lower():
                raise fail(409, "conflict", "key_taken",
                           f"A {body.kind} keyed '{body.key}' already exists here.") from exc
            raise
    return dict(row)


class ArchiveWorkspaceIn(BaseModel):
    #: Where the people whose only workspace this is go, keeping their role (an admin role becomes the plain one:
    #: they ran the department that is going, not the one they join). None: their roles here are just revoked.
    move_people_to: uuid.UUID | None = None
    acting_person_id: uuid.UUID | None = None


_KEY_OF_DEFAULT = ("default", "default_workspace")
_PLAIN_ROLE = {("agentcore", "department_admin"): "developer", ("helix", "workspace_admin"): "creator"}


@router.post("/orgs/{org_id}/workspaces/{unit_id}:archive")
async def archive_workspace(org_id: uuid.UUID, unit_id: uuid.UUID, body: ArchiveWorkspaceIn, request: Request,
                            caller: dict = Depends(require_service_or_operator)) -> Any:
    """Deleting a department / workspace (deletion plan U2) -- the last step, after each product emptied it.

    ARCHIVED, NOT DELETED: chat history, costs and audit rows still name the unit, so the row stays and every list
    already hides a unit that is not active. Every role held at or under it is soft-revoked; with `move_people_to`,
    the people whose ONLY workspace this was get the same role there first. The Default workspace is refused: it is
    where a new organisation's work goes and the fallback every product resolves to.
    """
    actor = caller.get("person_id") or body.acting_person_id
    if not actor:
        raise fail(422, "unprocessable", "no_revoker",
                   "Archiving must name who did it. A service caller must send acting_person_id.")
    async with tenant_tx(_engine(request), org_id) as conn:
        unit = (await conn.execute(text("""
            SELECT id, key, name, scope_path::text AS path, status FROM platform_org_units
             WHERE id = :u AND kind = 'workspace'"""), {"u": unit_id})).mappings().first()
        if unit is None:
            raise fail(404, "not_found", "workspace_not_found", "No such department or workspace.")
        if unit["key"] in _KEY_OF_DEFAULT:
            raise fail(409, "conflict", "default_workspace", f"The {unit['name']} can't be deleted.")
        target = None
        if body.move_people_to:
            target = (await conn.execute(text("""
                SELECT id, scope_path::text AS path FROM platform_org_units
                 WHERE id = :t AND kind = 'workspace' AND status = 'active' AND id <> :u"""),
                {"t": body.move_people_to, "u": unit_id})).mappings().first()
            if target is None:
                raise fail(422, "unprocessable", "bad_target", "Move people to another active department.")
        live = (await conn.execute(text("""
            SELECT b.id, b.subject_id, b.scope_path::text AS path, r.app, r.key
              FROM platform_role_bindings b JOIN platform_roles r ON r.id = b.role_id
             WHERE b.revoked_at IS NULL AND b.scope_path <@ CAST(:p AS ltree)"""), {"p": unit["path"]})).mappings().all()
        moved = 0
        if target:
            # Decided ONCE, before anything moves: otherwise the first role moved makes the person look like they
            # already work in the target, and their other product's role is left behind.
            elsewhere = set((await conn.execute(text("""
                SELECT DISTINCT x.subject_id FROM platform_role_bindings x
                 WHERE x.revoked_at IS NULL AND x.scope_type = 'workspace'
                   AND NOT x.scope_path <@ CAST(:p AS ltree)"""), {"p": unit["path"]})).scalars().all())
            for b in [b for b in live if b["path"] == unit["path"]]:
                if b["subject_id"] in elsewhere:
                    continue
                role = _PLAIN_ROLE.get((b["app"], b["key"]), b["key"])
                moved += (await conn.execute(text("""
                    INSERT INTO platform_role_bindings (org_id, kind, subject_type, subject_id, role_id, scope_type,
                                                        scope_id, scope_path, granted_by, grant_reason, source)
                    SELECT app_current_org(), 'binding', 'user', :s, r.id, 'workspace', :t, CAST(:tp AS ltree), :by,
                           'moved when their department was deleted', 'manual'
                      FROM platform_roles r
                     WHERE r.app = :app AND r.key = :role
                       AND NOT EXISTS (SELECT 1 FROM platform_role_bindings x WHERE x.subject_id = :s
                                          AND x.role_id = r.id AND x.scope_path = CAST(:tp AS ltree)
                                          AND x.revoked_at IS NULL)"""),
                    {"s": b["subject_id"], "t": target["id"], "tp": target["path"], "by": actor, "app": b["app"],
                     "role": role})).rowcount
        revoked = (await conn.execute(text("""
            UPDATE platform_role_bindings SET revoked_at = now(), revoked_by = :by
             WHERE revoked_at IS NULL AND scope_path <@ CAST(:p AS ltree)"""), {"by": actor, "p": unit["path"]})).rowcount
        await conn.execute(text("""
            UPDATE platform_org_units SET status = 'archived', archived_at = COALESCE(archived_at, now()),
                   updated_at = now()
             WHERE id = :u"""), {"u": unit_id})
    return {"id": str(unit_id), "name": unit["name"], "archived": True, "roles_revoked": revoked,
            "people_moved": moved}


@router.get("/orgs/{org_id}/workspaces", response_model=list[OrgUnitOut])
async def list_workspaces(org_id: uuid.UUID, request: Request,
                          scope_path_prefix: str | None = None,
                          caller: dict = Depends(require_service_or_operator)) -> Any:
    """List the scope tree. `scope_path_prefix` filters by ltree containment.

    A SERVICE MAY READ THIS, not only an operator. It was operator-only, so
    Helix -- which calls the control plane by service key, there being no
    operator session on a product request -- could not populate the Department
    dropdown on its New User dialog and had to ask for a scope path typed by
    hand. A product that already holds the organisation's principals is not
    learning anything new from the list of its departments.

    One GiST index serves this, which is why decision 009 R3 merged domains and
    workspaces into one table: two tables would need a UNION here, on the query
    that runs behind every capability resolution.
    """
    async with tenant_tx(_engine(request), org_id) as conn:
        if scope_path_prefix:
            rows = (await conn.execute(text(
                "SELECT id, kind, key, name, scope_path::text AS scope_path, status "
                "FROM platform_org_units WHERE org_id = app_current_org() "
                "  AND scope_path <@ CAST(:p AS ltree) "
                "ORDER BY scope_path"), {"p": scope_path_prefix})).mappings().all()
        else:
            rows = (await conn.execute(text(
                "SELECT id, kind, key, name, scope_path::text AS scope_path, status "
                "FROM platform_org_units WHERE org_id = app_current_org() "
                "ORDER BY scope_path"))).mappings().all()
    return [dict(r) for r in rows]


# --------------------------------------------------------------------------
# Capabilities — the RBAC hot path
# --------------------------------------------------------------------------
class Capabilities(BaseModel):
    cap_epoch: int
    scope_path: str
    product: str
    actions: list[str]
    degraded: bool = False


class PersonOrg(BaseModel):
    org_id: uuid.UUID
    org_name: str | None = None
    principal_id: uuid.UUID
    cap_epoch: int = 1
    scope_paths: list[str] = []
    apps: list[str] = []
    #: Who this principal is, for a product that needs to RENDER them.
    #: The access token carries `email` but no display name, and a product
    #: showing "Signing in…" against a live session reads as broken.
    display_name: str | None = None
    email: str | None = None
    #: The unit the binding SCOPES TO -- "HR" for a binding at `org.pwc.hr`.
    #:
    #: The same fact AgentCore prints as "Department"; Helix calls it a
    #: workspace. `users.py` already resolves it this way for the admin table
    #: (`bind.unit_name`), and this is that resolution offered to a product
    #: rendering its own account menu, so the two cannot disagree.
    #:
    #: NULL is meaningful, and is the whole gate: `platform_roles.min_scope_type`
    #: puts `creator`, `reviewer` and `workspace_admin` at a workspace and
    #: `super_admin` at the org, and only a workspace scope has a unit row. So a
    #: Super Admin resolves NULL here and the product hides the line without
    #: needing a role allowlist that drifts from the role table.
    workspace_name: str | None = None
    #: The binding's role KEY per app -- `{"helix": "super_admin"}`.
    #:
    #: Deliberately NOT part of `/me/capabilities`, which answers "what may be
    #: done" in action keys and must stay that way: authorisation decisions are
    #: made from actions, never from a role name. This is the other question --
    #: "what is this person CALLED here" -- and it exists because the product
    #: chrome has to print something next to their name. A product that
    #: gates on this rather than on `actions` is misusing it.
    roles_by_app: dict[str, str] = {}


@router.get("/me/orgs", response_model=list[PersonOrg])
async def orgs_for_person(request: Request, person_id: uuid.UUID,
                          product: Literal["agentcore", "helix"] | None = None,
                          caller: dict = Depends(require_service_or_operator)) -> Any:
    """Which organisations does this PERSON belong to, and at what scopes?

    THE MISSING LINK, and its absence is why one product still had its own
    sign-in. The access token this platform issues carries `sub, email, aud,
    iss, sid, typ, iat, exp` -- a PERSON and no organisation. Every other
    route here already needs the org to do its work: `/me/capabilities` and
    `/me` both take `org_id` as a parameter, and `/orgs` is operator-only and
    unfiltered. So a product holding a valid platform token had no way to get
    from "this names person X" to "X acts in org Y".

    ContextLayer feels that hardest because it deliberately stores no user at
    all -- 73 tables and not one holds a person -- so it had nothing local to
    fall back on and grew its own session instead. AgentFabric only avoids the
    problem by keeping `agentcore_user.org_id`, which is the same coupling this
    programme is removing.

    WHY NOT LET THE PRODUCT READ platform_principals DIRECTLY. The architecture
    says both products READ the platform tables, but the GRANTS do not: the
    assertion in `020_revokes.sql` raises if any `helix_*` role holds any
    privilege on a `platform_%` table. Enforcement wins over prose, so this
    crosses the boundary as an HTTP call, which is the shape every other
    cross-product question already takes.

    NOT TENANT-SCOPED, and it cannot be: resolving which tenant to scope TO is
    the entire question. It runs on an operator connection and returns only
    what the caller already proved -- the organisations of one person named by
    a token this platform itself signed. It reveals no other person's anything.
    """
    async with operator_tx(_engine(request)) as conn:
        rows = (await conn.execute(text("""
            SELECT pr.org_id, o.name AS org_name, pr.id AS principal_id,
                   pr.display_name, pr.email, ws.unit_name AS workspace_name,
                   COALESCE(pr.capabilities_epoch, 1) AS cap_epoch,
                   -- SCOPED TO THE PRODUCT ASKED FOR, and it was not.
                   --
                   -- `product` filtered which ORGS came back and nothing else,
                   -- so this array still aggregated EVERY binding the person
                   -- held in that org, both products at once. Helix takes
                   -- `scope_paths[0]` as the scope to resolve its capabilities
                   -- at, and `array_agg(DISTINCT ...)` sorts, so `[0]` is the
                   -- shallowest scope from EITHER product.
                   --
                   -- For anyone whose Helix binding sits deeper than their
                   -- AgentCore one that is the wrong scope, and the answer is
                   -- not an error: the control plane correctly reports that
                   -- they hold no Helix actions at `org.pwc`, `_areas_for`
                   -- turns an empty action list into `none` for every area,
                   -- and the navigation rail renders EMPTY. A Workspace Admin
                   -- of `org.pwc.finance` who is also an AgentCore Department
                   -- Admin at `org.pwc` signed in to a product with no
                   -- navigation at all, while a Super Admin -- whose Helix
                   -- binding happens to sit at the shallowest scope they hold
                   -- -- saw everything. Nothing raised anywhere.
                   --
                   -- Narrowing this also TIGHTENS the grant ceiling in Helix's
                   -- admin routes, which take their scopes from here: an
                   -- AgentCore scope could never authorise a Helix grant, and
                   -- now it cannot be read as one.
                   COALESCE(array_agg(DISTINCT b.scope_path::text)
                            FILTER (WHERE b.scope_path IS NOT NULL
                                      AND (CAST(:product AS text) IS NULL
                                           OR r.app = CAST(:product AS text))),
                            '{}') AS scope_paths,
                   COALESCE(array_agg(DISTINCT r.app)
                            FILTER (WHERE r.app IS NOT NULL), '{}') AS apps,
                   -- One entry per app. `jsonb_object_agg` keeps the last value
                   -- for a repeated key, which is well-defined here because the
                   -- model is one live binding per person per app; a second one
                   -- is a data error, not a case to merge.
                   COALESCE(jsonb_object_agg(r.app, r.key)
                            FILTER (WHERE r.app IS NOT NULL), '{}'::jsonb) AS roles_by_app
              FROM platform_principals pr
              LEFT JOIN platform_organizations o ON o.id = pr.org_id
              LEFT JOIN platform_role_bindings b
                     ON b.subject_id = pr.id AND b.kind = 'binding'
                    AND b.revoked_at IS NULL
                    AND (b.valid_to IS NULL OR b.valid_to > now())
              LEFT JOIN platform_roles r ON r.id = b.role_id
              -- THE UNIT THIS PERSON'S BINDING SITS IN, resolved for the SAME
              -- scope the product will use. `scope_paths` is built by
              -- `array_agg(DISTINCT ...)`, which sorts, and Helix reads
              -- `scope_paths[0]` -- so ordering by `scope_path::text` here
              -- picks that identical row. Resolving any other binding's unit
              -- would name a workspace the product is not acting in.
              LEFT JOIN LATERAL (
                  SELECT (SELECT ou.name FROM platform_org_units ou
                           WHERE ou.org_id = pr.org_id
                             AND ou.scope_path = b2.scope_path) AS unit_name
                    FROM platform_role_bindings b2
                    JOIN platform_roles r2 ON r2.id = b2.role_id
                   WHERE b2.subject_id = pr.id AND b2.kind = 'binding'
                     AND b2.revoked_at IS NULL
                     AND (b2.valid_to IS NULL OR b2.valid_to > now())
                     AND (CAST(:product AS text) IS NULL
                          OR r2.app = CAST(:product AS text))
                   ORDER BY b2.scope_path::text
                   LIMIT 1
              ) ws ON true
             WHERE pr.person_id = :p
               AND pr.deprovisioned_at IS NULL
               -- A DELETED ORGANISATION IS NOBODY'S (deletion plan U3): both products ask this on every request.
               AND COALESCE(o.status, 'active') IN ('active', 'provisioning')
             GROUP BY pr.org_id, o.name, pr.id, pr.capabilities_epoch,
                      pr.display_name, pr.email, ws.unit_name
             ORDER BY o.name NULLS LAST
        """), {"p": person_id, "product": product})).mappings().all()

    out = [dict(r) for r in rows]
    if product:
        # A person may hold a principal in an org and no binding for THIS
        # product there. Returning it anyway would land them in a product they
        # cannot act in, which reads as a broken screen rather than as a
        # missing grant -- so filter, and let an empty list mean "not entitled
        # here" rather than "no such person".
        out = [r for r in out if product in (r.get("apps") or [])]
    return out


@router.get("/orgs/{org_id}/bindings")
async def bindings_at_scope(org_id: uuid.UUID, request: Request,
                            app: Literal["agentcore", "helix"],
                            role: str, scope_path: str,
                            caller: dict = Depends(require_service_or_operator),
                            ) -> Any:
    """WHO holds this role, at this scope? DECO-04.

    The inverse of /me/capabilities: that answers "what may this person do",
    this answers "who may do this here". AgentCore needs it to resolve a
    department's admin from bindings instead of from
    `department.admin_user_id`.

    EXACT scope, not prefix. A department admin is bound AT the department, and
    `@>` would also return the org-level Super Admin -- who is not the
    department's admin and must not be routed a departmental approval. That is
    the one place inheritance is wrong for this question.

    Ordered by granted_at so the answer is stable across calls: two admins are
    now possible (that is the point of making admin_user_id nullable), and a
    caller that needs one must always get the SAME one.
    """
    async with tenant_tx(_engine(request), org_id) as conn:
        rows = (await conn.execute(text("""
            SELECT b.subject_id, b.valid_from AS granted_at,
                   p.email, p.display_name
              FROM platform_role_bindings b
              JOIN platform_roles      r ON r.id = b.role_id
              LEFT JOIN platform_principals p ON p.id = b.subject_id
             WHERE b.org_id = app_current_org()
               AND b.kind = 'binding'
               AND r.app  = :app
               AND r.key  = :role
               AND b.scope_path = CAST(:scope AS ltree)
               AND b.revoked_at IS NULL
               AND (b.valid_to IS NULL OR b.valid_to > now())
             ORDER BY b.valid_from, b.subject_id
        """), {"app": app, "role": role, "scope": scope_path})).mappings().all()
    return {"app": app, "role": role, "scope_path": scope_path,
            "holders": [{"subject_id": str(r["subject_id"]),
                         "email": r["email"],
                         "display_name": r["display_name"]} for r in rows]}


class NewPrincipalIn(BaseModel):
    """A person to add to an organisation, and optionally the role they start with."""

    email: str
    display_name: str | None = None
    first_name: str | None = None
    last_name: str | None = None
    #: Grant a role in the same transaction. Both or neither.
    app: App | None = None
    role: str | None = None
    scope_path: str | None = None
    #: Who is adding them. Required of a service caller -- see create_binding.
    acting_person_id: uuid.UUID | None = None
    #: When the ROLE lapses. Null means it does not. The column has always
    #: existed and neither write path accepted it, so a dialog offering an
    #: expiry set a field nothing read.
    valid_to: datetime | None = None
    #: The principal's status. Was hard-coded 'active' on insert, which left
    #: an Active checkbox with nothing to set.
    #:
    #: THE VOCABULARY IS THE DATABASE'S, not one invented here. The first cut
    #: offered "inactive", which no column accepts:
    #: `ck_platform_principals_platform_principals_status_check` admits
    #: active | suspended | deprovisioned | revoked, so every add with the box
    #: unticked failed on a CheckViolation the caller saw as a generic 422.
    status: Literal["active", "suspended", "deprovisioned", "revoked"] = "active"


@router.post("/orgs/{org_id}/principals", status_code=status.HTTP_201_CREATED)
async def create_principal(org_id: uuid.UUID, body: NewPrincipalIn, request: Request,
                           caller: dict = Depends(require_service_or_operator),
                           ) -> Any:
    """Add a person to an organisation. **Product-neutral, unlike /identities.**

    WHY NOT `POST /platform/v1/identities`. That endpoint creates an
    `agentcore_user` row carrying an AgentCore role, a department and an
    expiry, because it exists to serve AgentCore's New User dialog. Using it to
    add somebody to Helix would mint an AgentCore account for a person who has
    no business in that product -- a role in a product they were never meant to
    enter, which is the opposite of what an access review wants to find.

    So this writes only what every product shares: the PERSON (who they are,
    across the estate) and the PRINCIPAL (who they are inside this
    organisation). Product membership is then exactly one thing -- a role
    binding -- rather than a row in a product's own user table.

    THREE ROWS, ONE TRANSACTION, and the role is part of it. `users.py` already
    learned this the hard way: "A partial run would leave a person with no
    role, who can sign in and do nothing, and no error anywhere saying why."
    Passing `app`, `role` and `scope_path` binds them in the same transaction,
    so either the person exists WITH their access or nothing was written.

    IDEMPOTENT ON EMAIL, and an existing person is adopted rather than refused.
    Somebody who signed up for themselves, or who already holds a role in the
    other product, is already a person and possibly already a principal here.
    Answering 409 would make this form useless for precisely the people an
    administrator most often needs to grant something to. The email is the
    identity; the operator's other fields fill blanks and never overwrite a
    name the person chose for themselves.

    NO PASSWORD, deliberately -- the same rule `users.py` states. They arrive
    through sign-up, which adopts an existing account by email, or through SSO.
    An administrator typing a colleague's first password into a form is how
    shared credentials start.
    """
    email = (body.email or "").strip().lower()
    if not email or "@" not in email:
        raise fail(422, "unprocessable", "bad_email",
                   "A person is identified by their email address.")

    actor = caller.get("person_id") or body.acting_person_id
    if not actor:
        raise fail(422, "unprocessable", "no_creator",
                   "Adding a person must name who did it. A service caller "
                   "must send acting_person_id.")

    # Both or neither: a role without a scope cannot be placed, and a scope
    # without a role grants nothing. Silently ignoring half would create the
    # unbound person this endpoint exists to avoid.
    wants_role = any((body.app, body.role, body.scope_path))
    if wants_role and not all((body.app, body.role, body.scope_path)):
        raise fail(422, "unprocessable", "incomplete_grant",
                   "To grant a role, send app, role and scope_path together.")

    first = (body.first_name or "").strip() or None
    last = (body.last_name or "").strip() or None
    display = ((body.display_name or "").strip()
               or " ".join(x for x in (first, last) if x)
               # NULL, never the email address. `users.py` records what happens
               # otherwise: the list showed the same address twice, once as who
               # they are and once as how to reach them, and the identities
               # table rendered an empty cell rather than print an address as a
               # name. NULL is "not set", which every screen already renders.
               or None)

    async with tenant_tx(_engine(request), org_id) as conn:
        person_id = (await conn.execute(text(
            "SELECT id FROM platform_persons WHERE lower(contact_email) = :e"),
            {"e": email})).scalar()
        if person_id is None:
            person_id = (await conn.execute(text("""
                INSERT INTO platform_persons
                       (primary_idp_subject, display_name, contact_email,
                        first_name, last_name, status)
                -- CAST BOTH, because they are DIFFERENT TYPES.
                -- `primary_idp_subject` is text and `contact_email` is citext,
                -- so binding one parameter to both makes Postgres deduce two
                -- types for $1 and refuse the statement outright:
                -- "AmbiguousParameter: inconsistent types deduced for
                -- parameter $1". The casts say which is which.
                VALUES (CAST(:e AS text), :name, CAST(:e AS citext),
                        :first, :last, 'active')
                RETURNING id
            """), {"e": email, "name": display,
                   "first": first, "last": last})).scalar()
        elif display or first or last:
            # FILL BLANKS ONLY. An administrator adding somebody who already
            # exists must not rename them: the person may have set their own
            # display name, and an admin form is not the place it gets
            # overwritten by whatever was typed to find them.
            await conn.execute(text("""
                UPDATE platform_persons
                   SET display_name = COALESCE(display_name, :name),
                       first_name   = COALESCE(first_name, :first),
                       last_name    = COALESCE(last_name, :last)
                 WHERE id = :id
            """), {"id": person_id, "name": display, "first": first, "last": last})

        principal_id = (await conn.execute(text("""
            SELECT id FROM platform_principals
             WHERE org_id = app_current_org() AND type = 'human' AND lower(email) = :e
        """), {"e": email})).scalar()
        created = principal_id is None
        if created:
            principal_id = (await conn.execute(text("""
                INSERT INTO platform_principals
                       (org_id, type, email, display_name, person_id, status)
                VALUES (app_current_org(), 'human', :e, :name, :pid,
                        CAST(:pstatus AS text))
                RETURNING id
            """), {"e": email, "name": display, "pid": person_id,
                 "pstatus": body.status})).scalar()
        elif body.status == "active":
            # ADDED BACK after a removal (`:remove`): switch them on again, password included. Nothing they owned
            # comes back -- it was handed over or deleted when they left.
            if (await conn.execute(text("""
                UPDATE platform_principals SET status = 'active', deprovisioned_at = NULL, updated_at = now()
                 WHERE id = :p AND status = 'deprovisioned' RETURNING id
            """), {"p": principal_id})).first():
                await conn.execute(text(
                    "UPDATE platform_credentials SET is_active = true, updated_at = now() WHERE person_id = :pe"),
                    {"pe": person_id})

        binding = None
        if wants_role:
            role_id = (await conn.execute(text(
                "SELECT id FROM platform_roles WHERE app = :app AND key = :role"),
                {"app": body.app, "role": body.role})).scalar()
            if role_id is None:
                raise fail(422, "unprocessable", "unknown_role",
                           f"'{body.role}' is not a {body.app} role.")

            unit = (await conn.execute(text(
                "SELECT id, kind FROM platform_org_units"
                " WHERE org_id = app_current_org()"
                "   AND scope_path = CAST(:s AS ltree)"),
                {"s": body.scope_path})).mappings().first()
            # scope_id is NULL only when scope_type is 'org' -- the
            # rb_scoped_kinds_name_a_scope constraint.
            kind, scope_id = (("org", None) if unit is None
                              else (unit["kind"], unit["id"]))

            try:
                binding = (await conn.execute(text("""
                    INSERT INTO platform_role_bindings
                      (org_id, kind, subject_type, subject_id, role_id,
                       scope_type, scope_id, scope_path, granted_by,
                       grant_reason, source, valid_to)
                    VALUES (app_current_org(), 'binding', 'user', :subject, :role,
                            :scope_type, :scope_id, CAST(:scope AS ltree), :by,
                            'granted when the person was added', 'manual',
                            CAST(:valid_to AS timestamptz))
                    RETURNING id, scope_path::text AS scope_path,
                              valid_from AS granted_at, valid_to AS expires_at
                """), {"subject": principal_id, "role": role_id,
                       "scope_type": kind, "scope_id": scope_id,
                       "scope": body.scope_path, "by": actor,
                       "valid_to": body.valid_to})).mappings().one()
            except Exception as exc:  # noqa: BLE001
                # By SQLSTATE, never by searching the message -- the message
                # embeds the statement, which contains the word "ltree".
                state = getattr(getattr(exc, "orig", None), "sqlstate", None)
                if state in ("22P02", "42804"):
                    raise fail(422, "unprocessable", "bad_scope_path",
                               "scope_path must be an ltree path such as "
                               "'org.acme.engineering'.") from exc
                if state == "23505":
                    raise fail(409, "conflict", "binding_exists",
                               "That person already holds this role here.") from exc
                raise

    return {
        "id": str(principal_id),
        "person_id": str(person_id),
        "email": email,
        "display_name": display,
        # So a console can say "added" or "already here, role granted" rather
        # than claiming it created somebody it found.
        "created": created,
        "binding": ({"id": str(binding["id"]),
                     "app": body.app, "role": body.role,
                     "scope_path": binding["scope_path"],
                     "granted_at": binding["granted_at"].isoformat()
                     if binding["granted_at"] else None,
                     "expires_at": binding["expires_at"].isoformat()
                     if binding["expires_at"] else None}
                    if binding is not None else None),
    }


@router.get("/orgs/{org_id}/principals")
async def list_principals(org_id: uuid.UUID, request: Request,
                          app: Literal["agentcore", "helix"] | None = None,
                          include_inactive: bool = False,
                          caller: dict = Depends(require_service_or_operator),
                          ) -> Any:
    """Everyone in the organisation, with the roles they hold. **The directory.**

    THE HOLE THIS FILLS. `/bindings/all` answers "who holds a role", which is
    not the same question as "who is here". A person with no binding is
    invisible to it -- and that person is precisely the one an administrator is
    looking for, because granting them something is the reason they opened the
    page. Without this, a console can only offer a free-text box for a
    principal UUID, which nobody knows by heart.

    THE NAME COMES FROM `platform_persons`. `platform_principals.display_name`
    is null for almost every real row -- it is set when a principal is minted
    directly, and the sign-up path writes the name to the PERSON. Reading only
    the principal produced a directory of blank names beside email addresses.

    BINDINGS ARE A LIST, not a column. Two live bindings at different scopes
    are possible and present in real data (a department admin bound at both
    `org.acme` and `org.acme.hr`), so a shape with one `role` field would
    silently drop one and show an administrator less authority than the person
    actually holds.

    `app` FILTERS THE BINDINGS, NOT THE PEOPLE. Passing `helix` must still list
    somebody who holds only an AgentCore role, with an empty binding list --
    they are in the organisation and they are exactly who a Helix administrator
    wants to grant something to.
    """
    async with tenant_tx(_engine(request), org_id) as conn:
        rows = (await conn.execute(text("""
            SELECT p.id, p.type, p.status, p.created_at, p.updated_at,
                   COALESCE(NULLIF(p.display_name, ''), per.display_name) AS display_name,
                   p.email, p.person_id
              FROM platform_principals p
              LEFT JOIN platform_persons per ON per.id = p.person_id
             WHERE p.org_id = app_current_org()
               AND (CAST(:include_inactive AS boolean) OR p.status = 'active')
             ORDER BY COALESCE(NULLIF(p.display_name, ''), per.display_name, p.email), p.id
        """), {"include_inactive": include_inactive})).mappings().all()

        held = (await conn.execute(text("""
            SELECT b.id, b.subject_id, r.app, r.key AS role,
                   b.scope_path::text AS scope_path, b.valid_from AS granted_at,
                   b.valid_to AS expires_at,
                   b.granted_by,
                   -- WHO GRANTED IT, as a name. `granted_by` carries no foreign
                   -- key -- it had to span AgentCore user ids and platform
                   -- person ids across the identity cutover -- so this is a
                   -- LEFT join and the caller falls back to the raw id. A grant
                   -- written before the cutover names an `agentcore_user`, and
                   -- an id is more honest than an empty cell in the column an
                   -- access review actually reads.
                   COALESCE(NULLIF(gp.display_name, ''), gp.contact_email,
                            NULLIF(gpr.display_name, ''), gpr.email) AS granted_by_name
              FROM platform_role_bindings b
              JOIN platform_roles r ON r.id = b.role_id
              LEFT JOIN platform_persons    gp  ON gp.id  = b.granted_by
              LEFT JOIN platform_principals gpr ON gpr.id = b.granted_by
             WHERE b.org_id = app_current_org()
               AND b.kind = 'binding'
               AND b.revoked_at IS NULL
               AND (b.valid_to IS NULL OR b.valid_to > now())
               AND (CAST(:app AS text) IS NULL OR r.app = CAST(:app AS text))
             ORDER BY b.scope_path, b.valid_from
        """), {"app": app})).mappings().all()

    by_subject: dict[Any, list] = {}
    for b in held:
        by_subject.setdefault(b["subject_id"], []).append({
            "id": str(b["id"]), "app": b["app"], "role": b["role"],
            "scope_path": b["scope_path"],
            "granted_at": b["granted_at"].isoformat() if b["granted_at"] else None,
            "expires_at": b["expires_at"].isoformat() if b["expires_at"] else None,
            "granted_by": str(b["granted_by"]) if b["granted_by"] else None,
            "granted_by_name": b["granted_by_name"],
        })

    return [
        {
            "id": str(r["id"]),
            "person_id": str(r["person_id"]) if r["person_id"] else None,
            "display_name": r["display_name"],
            "email": r["email"],
            "type": r["type"],
            "status": r["status"],
            "created_at": r["created_at"].isoformat() if r["created_at"] else None,
            "updated_at": r["updated_at"].isoformat() if r["updated_at"] else None,
            "bindings": by_subject.get(r["id"], []),
        }
        for r in rows
    ]


@router.get("/roles/{app}/{key}/actions")
async def role_actions(app: Literal["agentcore", "helix"], key: str,
                       request: Request,
                       caller: dict = Depends(require_service_or_operator)) -> Any:
    """Which action keys does ONE ROLE grant? DECO-03.

    SERVICE OR OPERATOR, not operator alone. This route exists for exactly one
    caller -- AgentCore's permission resolver, which reads its answer from
    this one -- and that caller is a SERVICE with no human session. Guarded on
    `require_operator` it answered 401 every time, `resolve()` caught the
    failure by design and served the legacy answer, and the flag was inert:
    `shadow` compared nothing and `control_plane` would have fallen back on
    every request while appearing to work.

    Same reasoning that already applies to /me/capabilities and /access:check,
    which are the other two routes both products call machine-to-machine.
    Widening this one leaks nothing further: it reveals what a ROLE means, never
    who holds it, and it is not tenant-scoped because a role definition is a
    property of the product rather than of a customer.

    Exists so AgentCore's shadow mode can compare like with like. AgentCore's
    resolver answers "what may this ROLE do" from its own role_permission
    table; /me/capabilities answers "what may this PERSON do at this SCOPE"
    from bindings. Comparing those two would diff a role against a person and
    report a mismatch on every request — the shadow counter would be noise and
    Gate G1 could never read zero.

    Deliberately NOT tenant-scoped: platform_roles and platform_role_actions
    are global catalogue tables with no org_id (they are the definition of a
    role, not a grant of one), so this runs on an operator connection. It
    reveals what a role means, never who holds it.
    """
    async with operator_tx(_engine(request)) as conn:
        rows = (await conn.execute(text("""
            SELECT a.action_key
              FROM platform_roles        r
              JOIN platform_role_actions a ON a.role_id = r.id
             WHERE r.app = :app AND r.key = :key
             ORDER BY a.action_key
        """), {"app": app, "key": key})).scalars().all()
    if not rows:
        raise fail(404, "not_found", "role_not_found",
                   f"No actions are granted to '{key}' in {app}. Either the "
                   f"role does not exist or its action set was never seeded.")
    return {"app": app, "key": key, "actions": list(rows)}


@router.get("/me/capabilities", response_model=Capabilities)
async def my_capabilities(request: Request, org_id: uuid.UUID, subject_id: uuid.UUID,
                          product: Literal["agentcore", "helix"],
                          scope_path: str,
                          caller: dict = Depends(require_service_or_operator)) -> Any:
    """What may this subject do, in THIS product, at THIS scope?

    The query that makes two vocabularies work in one table (decision 010).
    `r.app = :product` is the whole isolation: AgentCore never sees the string
    `workspace_admin`, Helix never sees `department_admin`, and neither needs a
    translation table because a product consumes ACTION KEYS, not role names.

    `b.scope_path @> :scope` is the inheritance model: a binding applies when
    its path is a PREFIX of the resource's. One column, one GiST index.

    NOTE: subject_id is a parameter here because identity (Leadership task 2)
    is not built yet — it comes from the token's `sub` claim once it is. The
    shape of the answer does not change.
    """
    async with tenant_tx(_engine(request), org_id) as conn:
        rows = (await conn.execute(text("""
            SELECT DISTINCT a.action_key
              FROM platform_role_bindings b
              JOIN platform_roles        r ON r.id = b.role_id
              JOIN platform_role_actions a ON a.role_id = r.id
             WHERE b.org_id = app_current_org()
               AND b.subject_id = :subject
               AND b.kind       = 'binding'
               AND r.app        = :product
               AND b.scope_path @> CAST(:scope AS ltree)
               AND b.revoked_at IS NULL
               AND (b.valid_to IS NULL OR b.valid_to > now())
             ORDER BY a.action_key
        """), {"subject": subject_id, "product": product,
               "scope": scope_path})).scalars().all()

        epoch = (await conn.execute(text(
            "SELECT capabilities_epoch FROM platform_principals "
            " WHERE id = :s AND org_id = app_current_org()"),
            {"s": subject_id})).scalar() or 1

    return {"cap_epoch": epoch, "scope_path": scope_path,
            "product": product, "actions": list(rows), "degraded": False}


class AccessCheckIn(BaseModel):
    """Batch. 07 §4.2: one call per SCREEN, not per control."""
    org_id: uuid.UUID
    subject_id: uuid.UUID
    product: Literal["agentcore", "helix"]
    checks: list[dict[str, str]] = Field(
        description="[{action_key, scope_path}, ...]", max_length=200)


@router.post("/access:check")
async def access_check(body: AccessCheckIn, request: Request,
                       caller: dict = Depends(require_service_or_operator)) -> dict[str, Any]:
    """Resolve many (action, scope) pairs in one round trip.

    Purely additive: `decide()` is the UNION of allows across applicable
    bindings, and a narrower binding never overrides a broader one. There are
    no deny rows anywhere in this model, which is why this can be a single
    EXISTS per pair rather than an ordered evaluation.
    """
    results: dict[str, bool] = {}
    async with tenant_tx(_engine(request), body.org_id) as conn:
        for chk in body.checks:
            allowed = (await conn.execute(text("""
                SELECT EXISTS (
                  SELECT 1
                    FROM platform_role_bindings b
                    JOIN platform_roles        r ON r.id = b.role_id
                    JOIN platform_role_actions a ON a.role_id = r.id
                   WHERE b.org_id = app_current_org()
               AND b.subject_id = :subject
                     AND b.kind       = 'binding'
                     AND r.app        = :product
                     AND a.action_key = :action
                     AND b.scope_path @> CAST(:scope AS ltree)
                     AND b.revoked_at IS NULL
                     AND (b.valid_to IS NULL OR b.valid_to > now()))
            """), {"subject": body.subject_id, "product": body.product,
                   "action": chk["action_key"], "scope": chk["scope_path"]})).scalar()
            results[f"{chk['action_key']}@{chk['scope_path']}"] = bool(allowed)
    return {"subject_id": str(body.subject_id), "product": body.product,
            "results": results}


# --------------------------------------------------------------------------
# Bindings — the write half. The read at GET /orgs/{id}/bindings answers "who
# holds THIS role HERE"; nothing until now could CREATE one, so every binding
# in the database had to be inserted by hand.
# --------------------------------------------------------------------------
def _own_app_only(caller: dict, apps: list[str]) -> None:
    """A product's scoped service key manages only that product's roles (G6). Operators and the shared key are unchanged."""
    mine = caller.get("caller")
    if mine in ("agentcore", "helix") and any(app != mine for app in apps):
        raise fail(403, "forbidden", "other_products_roles", f"The {mine} service key manages only {mine} roles.")


#: Roles that administer their product's roles at a scope. Helix roles may also do so by holding `helix.role.grant`.
ADMIN_ROLES = {"agentcore": ("super_admin", "department_admin"), "helix": ("super_admin", "workspace_admin")}

_ADMINISTERS = """
    SELECT EXISTS (
      SELECT 1 FROM platform_principals p
        JOIN platform_role_bindings b ON b.subject_id = p.id AND b.kind = 'binding' AND b.revoked_at IS NULL
                                     AND (b.valid_to IS NULL OR b.valid_to > now())
        JOIN platform_roles r ON r.id = b.role_id
       WHERE p.org_id = :org AND (p.id = CAST(:actor AS uuid) OR p.person_id = CAST(:actor AS uuid))
         AND p.deprovisioned_at IS NULL AND r.app = :app AND b.scope_path @> CAST(:scope AS ltree)
         AND (r.key = ANY(CAST(:admins AS text[]))
              OR EXISTS (SELECT 1 FROM platform_role_actions ra
                          WHERE ra.role_id = r.id AND ra.action_key = :grant_action)))
"""


async def _acting_administers(conn, org_id, actor, app: str, scopes: list[str]) -> bool:
    """Whether the person a service acts for -- named by person id (Agent Fabric) or principal id (Helix) -- may
    administer `app` roles at every one of `scopes` themselves, or is root (SDK plan, G6 -> Phase 4). Before this the
    control plane believed any name a service sent."""
    from app.deps.auth import _is_root_email

    email = (await conn.execute(text(
        "SELECT coalesce(p.email::text, pe.contact_email::text) FROM platform_principals p "
        "LEFT JOIN platform_persons pe ON pe.id = p.person_id "
        "WHERE p.org_id = :org AND (p.id = CAST(:actor AS uuid) OR p.person_id = CAST(:actor AS uuid)) LIMIT 1"),
        {"org": org_id, "actor": str(actor)})).scalar()
    if email and _is_root_email(email):
        return True
    for scope in scopes:
        if not (await conn.execute(text(_ADMINISTERS), {
                "org": org_id, "actor": str(actor), "app": app, "scope": scope,
                "admins": list(ADMIN_ROLES.get(app, ())), "grant_action": f"{app}.role.grant"})).scalar():
            return False
    return True


def _not_their_call() -> HTTPException:
    return fail(403, "forbidden", "acting_person_not_admin",
                "The person this service acts for does not administer that scope.")


class BindingIn(BaseModel):
    subject_id: uuid.UUID
    #: WHO IS GRANTING, when the caller is a SERVICE.
    #:
    #: An operator session carries its own person and this is ignored. A
    #: service -- AgentCore or Helix acting for a signed-in administrator --
    #: has no session to read it from, and `granted_by` is NOT NULL because an
    #: unattributed grant is the one an access review cannot resolve. So the
    #: calling product states who it is acting for, which is the only place
    #: that fact exists on a machine-to-machine call.
    acting_person_id: uuid.UUID | None = None
    app: Literal["agentcore", "helix"]
    role: str = Field(min_length=1, max_length=64)
    scope_path: str = Field(min_length=1, max_length=512)
    grant_reason: str | None = None
    #: When it lapses. Null means never -- which is what every binding written
    #: before this field existed already means.
    valid_to: datetime | None = None


class BindingOut(BaseModel):
    id: uuid.UUID
    subject_id: uuid.UUID
    app: str
    role: str
    scope_path: str
    granted_at: Any
    granted_by: uuid.UUID | None
    revoked_at: Any | None
    email: str | None = None
    display_name: str | None = None


@router.post("/orgs/{org_id}/bindings", response_model=BindingOut,
             status_code=status.HTTP_201_CREATED)
async def create_binding(org_id: uuid.UUID, body: BindingIn, request: Request,
                         caller: dict = Depends(require_service_or_operator)) -> Any:
    """Grant a role to a subject at a scope.

    `granted_by` records WHO granted it, and the table's
    rb_binding_has_role_and_grantor check refuses a binding without one -- an
    unattributed grant is exactly what an access review cannot resolve.

    That is the operator's platform person id. It was AgentCore's user id
    until identity moved here; the column carries no foreign key precisely
    because it had to span both, and grants written before the cutover still
    name an agentcore_user.
    """
    _own_app_only(caller, [body.app])
    engine = _engine(request)
    async with operator_tx(engine) as conn:
        role_id = (await conn.execute(
            text("SELECT id FROM platform_roles WHERE app = :a AND key = :k"),
            {"a": body.app, "k": body.role})).scalar()
        org_slug = await _org_slug(conn, org_id)
    if role_id is None:
        raise fail(422, "unprocessable", "unknown_role",
                   f"No role '{body.role}' is defined for {body.app}.")

    async with tenant_tx(engine, org_id) as conn:
        # The subject must be a principal in THIS org. Without this the insert
        # succeeds and the binding is invisible for ever: the read joins
        # platform_principals, so a binding for a subject that is not one shows
        # up nowhere and cannot be revoked through the console either.
        known = (await conn.execute(
            text("SELECT 1 FROM platform_principals "
                 " WHERE id = :s AND org_id = app_current_org()"),
            {"s": body.subject_id})).scalar()
        if not known:
            raise fail(422, "unprocessable", "unknown_subject",
                       "That subject is not an identity in this organisation.")

        # AN UNATTRIBUTED GRANT IS REFUSED, not written with a NULL.
        # `rb_binding_has_role_and_grantor` would reject it anyway; failing
        # here names the missing field instead of a constraint. A service that
        # omits `acting_person_id` is a product that has lost track of who
        # asked for the grant, which is exactly what must not be recorded.
        if not (caller.get("person_id") or body.acting_person_id):
            raise fail(422, "unprocessable", "no_grantor",
                       "A grant must name who made it. A service caller must "
                       "send acting_person_id.")
        if caller.get("kind") == "service" and not await _acting_administers(
                conn, org_id, body.acting_person_id, body.app, [body.scope_path]):
            raise _not_their_call()

        # scope_type is DERIVED, not taken from the caller. The column is the
        # domain scope_type_t, which admits org|domain|workspace|lake|product,
        # and a binding whose scope_type disagrees with the thing its
        # scope_path points at is a lie the database cannot catch. Looking the
        # path up also refuses a binding to a scope that does not exist -- the
        # kind of grant that silently never applies to anybody.
        try:
            unit = (await conn.execute(
                text("SELECT id, kind FROM platform_org_units"
                     " WHERE org_id = app_current_org()"
                     "   AND scope_path = CAST(:s AS ltree)"),
                {"s": body.scope_path})).mappings().first()
        except Exception as exc:  # noqa: BLE001
            # 22P02/42804 are the ltree CAST failures -- a genuinely malformed
            # path from the caller.
            #
            # 42601 IS DELIBERATELY NOT IN THIS LIST ANY MORE. syntax_error is
            # raised by the PARSER, about the statement above, and a caller
            # cannot cause one through a bound parameter -- `:s` is bound, not
            # interpolated. Treating it as "your scope_path is malformed" is
            # precisely the mistake the comment on the sibling handler below
            # warns about, and it hid one: this query carried TWO `WHERE`
            # clauses, so every binding attempt failed with 42601 and every
            # caller was told their perfectly valid path was wrong. Role
            # binding -- the whole RBAC mechanism -- could not be used at all.
            #
            # A 42601 now escapes as a 500, which is the honest answer: it is
            # our defect, not theirs.
            if getattr(getattr(exc, "orig", None), "sqlstate", None) in (
                    "22P02", "42804"):
                raise fail(422, "unprocessable", "bad_scope_path",
                           "scope_path must be an ltree path such as "
                           "'org.acme.engineering'. Labels admit letters, "
                           "digits and underscore only.") from exc
            raise

        org_root = f"org.{org_slug.replace('-', '_')}"
        if unit is None:
            if body.scope_path != org_root:
                raise fail(422, "unprocessable", "scope_not_found",
                           f"No domain or workspace at '{body.scope_path}'. "
                           f"Use '{org_root}' to bind at the organisation.")
            # rb_scoped_kinds_name_a_scope: scope_id may be NULL only when
            # scope_type is 'org'. Anything narrower must name the unit it is
            # scoped to, or the binding cannot be resolved back to a place.
            kind, scope_id = "org", None
        else:
            kind, scope_id = unit["kind"], unit["id"]

        try:
            row = (await conn.execute(text("""
                INSERT INTO platform_role_bindings
                  (org_id, kind, subject_type, subject_id, role_id,
                   scope_type, scope_id, scope_path, granted_by, grant_reason,
                   source)
                VALUES (:org, 'binding', 'user', :subject, :role,
                        :scope_type, :scope_id, CAST(:scope AS ltree), :by,
                        :reason, 'manual')
                RETURNING id, subject_id, scope_path::text AS scope_path,
                          valid_from AS granted_at, granted_by, revoked_at
            """), {"org": org_id, "subject": body.subject_id, "role": role_id,
                   "scope_type": kind, "scope_id": scope_id,
                   "scope": body.scope_path,
                   # An operator grants as themselves; a service grants as the
                   # person it names. Refused below when neither is available,
                   # rather than writing a binding nobody can be asked about.
                   "by": caller.get("person_id") or body.acting_person_id,
                   "reason": body.grant_reason})).mappings().one()
        except Exception as exc:  # noqa: BLE001
            # By SQLSTATE, never by searching the message. The message embeds
            # the whole statement, and this one contains the word "ltree", so
            # a substring test reported an UndefinedColumn -- a bug in this
            # handler -- to the caller as "your scope_path is malformed".
            state = getattr(getattr(exc, "orig", None), "sqlstate", None)
            if state in ("22P02", "42804"):        # invalid text / datatype mismatch
                raise fail(422, "unprocessable", "bad_scope_path",
                           "scope_path must be an ltree path such as "
                           "'org.acme.engineering'. Labels admit letters, "
                           "digits and underscore only.") from exc
            if state == "23505":                   # unique_violation
                raise fail(409, "conflict", "binding_exists",
                           "That subject already holds this role at this scope.") from exc
            raise
    return {**dict(row), "app": body.app, "role": body.role}


@router.delete("/orgs/{org_id}/bindings/{binding_id}",
               status_code=status.HTTP_200_OK)
async def revoke_binding(org_id: uuid.UUID, binding_id: uuid.UUID, request: Request,
                         acting_person_id: uuid.UUID | None = None,
                         caller: dict = Depends(require_service_or_operator)) -> Any:
    """Revoke a binding. A SOFT revoke, and deliberately so.

    The table models revocation explicitly (`revoked_at`, `revoked_by`) and
    every read already filters `revoked_at IS NULL`, so setting the column
    removes the access. A DELETE would remove the access AND the evidence that
    it was ever held -- which is the one question an access review exists to
    answer.

    Idempotent: revoking an already-revoked binding reports success without
    moving `revoked_at`, so the first revocation stays the one on record.

    A SERVICE MAY CALL THIS, and until now none could. The guard was
    `require_operator` -- a human session -- while its sibling
    `POST /orgs/{id}/bindings` had already been widened to
    `require_service_or_operator`. So a product could GRANT a role and never
    take it back: Helix's admin page offered a Revoke button that returned 401
    `no_credential` every time it was pressed, and the only way to remove
    access was the control-plane console. Found by pressing the button.

    That is the third instance of this exact defect -- `/orgs/{id}/bindings`
    where every department resolved to "no admin", `/rbac/matrix`, and now
    this. The pattern is a route whose only *intended* caller is a console,
    guarded accordingly, and later reached by a product.

    `acting_person_id` mirrors the grant side, for the same reason: a
    revocation is a governed act and `revoked_by` is the half of the record an
    access review reads. An unattributed revocation is REFUSED rather than
    written with a NULL -- a service that cannot say who asked for it is a
    product that has lost track, which is precisely what must not be recorded.
    A query parameter rather than a body because DELETE bodies are widely
    dropped by proxies.
    """
    if not (caller.get("person_id") or acting_person_id):
        raise fail(422, "unprocessable", "no_revoker",
                   "A revocation must name who made it. A service caller must "
                   "send acting_person_id.")
    async with tenant_tx(_engine(request), org_id) as conn:
        if caller.get("kind") == "service":
            # The product is the ROLE's: bindings carry role_id, not an app column.
            held = (await conn.execute(text("SELECT r.app, b.scope_path::text AS scope FROM platform_role_bindings b "
                                            "JOIN platform_roles r ON r.id = b.role_id WHERE b.id = :id"),
                                       {"id": binding_id})).mappings().first()
            if held and held["app"]:
                _own_app_only(caller, [held["app"]])
                if not await _acting_administers(conn, org_id, acting_person_id, held["app"], [held["scope"]]):
                    raise _not_their_call()
        row = (await conn.execute(text("""
            UPDATE platform_role_bindings
               SET revoked_at = now(), revoked_by = :by
             WHERE id = :id AND revoked_at IS NULL
         RETURNING id, revoked_at
        """), {"id": binding_id,
                "by": caller.get("person_id") or acting_person_id})).mappings().first()
        if row is None:
            existing = (await conn.execute(
                text("SELECT id, revoked_at FROM platform_role_bindings"
                     " WHERE id = :id AND org_id = app_current_org()"),
                {"id": binding_id})).mappings().first()
            if existing is None:
                raise fail(404, "not_found", "binding_not_found",
                           "No such binding in this organisation.")
            return {"id": str(existing["id"]), "revoked_at": existing["revoked_at"],
                    "already_revoked": True}
    return {"id": str(row["id"]), "revoked_at": row["revoked_at"],
            "already_revoked": False}


class RemovePrincipalIn(BaseModel):
    #: The products the person is removed from. Their roles in any other product stay.
    apps: list[Literal["agentcore", "helix"]] = Field(min_length=1)
    acting_person_id: uuid.UUID | None = None


@router.post("/orgs/{org_id}/principals/{principal_id}:remove")
async def remove_principal(org_id: uuid.UUID, principal_id: uuid.UUID, body: RemovePrincipalIn,
                           request: Request, caller: dict = Depends(require_service_or_operator)) -> Any:
    """Take a person out of some products of this organisation -- and out of the organisation once nothing is left.

    Deletion plan U1. Each product hands over or deletes its own work, then calls this for itself; whichever call
    removes the last live role also switches the person off here:
      * the principal becomes `deprovisioned`, which `/me/orgs` and the OIDC callback already refuse;
      * every platform session ends and the capability epoch moves, so issued tokens stop introspecting;
      * when the person is in no other organisation, their password stops working and every token they hold is
        revoked (the Redis `revoked_after` both products read).
    Roles are SOFT-revoked like `DELETE .../bindings/{id}`, so the access review still shows what they held.
    Idempotent: a repeat revokes nothing and reports the same end state.
    """
    _own_app_only(caller, body.apps)
    actor = caller.get("person_id") or body.acting_person_id
    if not actor:
        raise fail(422, "unprocessable", "no_revoker",
                   "A removal must name who made it. A service caller must send acting_person_id.")
    async with tenant_tx(_engine(request), org_id) as conn:
        person_id = (await conn.execute(text(
            "SELECT person_id FROM platform_principals WHERE id = :p AND type = 'human'"),
            {"p": principal_id})).scalar()
        if person_id is None:
            raise fail(404, "not_found", "principal_not_found", "No such person in this organisation.")
        if caller.get("kind") == "service":
            for app in body.apps:   # the actor must administer every scope the person holds a role at
                scopes = (await conn.execute(text(
                    "SELECT DISTINCT b.scope_path::text FROM platform_role_bindings b "
                    "JOIN platform_roles r ON r.id = b.role_id WHERE b.subject_id = :p AND r.app = :a "
                    "AND b.revoked_at IS NULL"), {"p": principal_id, "a": app})).scalars().all()
                if scopes and not await _acting_administers(conn, org_id, actor, app, list(scopes)):
                    raise _not_their_call()
        revoked = (await conn.execute(text("""
            UPDATE platform_role_bindings b SET revoked_at = now(), revoked_by = :by, revoked_reason = 'removed'
              FROM platform_roles r
             WHERE r.id = b.role_id AND r.app = ANY(:apps)
               AND b.subject_id = :p AND b.revoked_at IS NULL
        """), {"p": principal_id, "apps": list(body.apps), "by": actor})).rowcount
        left = (await conn.execute(text("""
            SELECT count(*) FROM platform_role_bindings
             WHERE subject_id = :p AND revoked_at IS NULL AND (valid_to IS NULL OR valid_to > now())
        """), {"p": principal_id})).scalar()
        deprovisioned = False
        if not left:
            deprovisioned = bool((await conn.execute(text("""
                UPDATE platform_principals
                   SET status = 'deprovisioned', deprovisioned_at = COALESCE(deprovisioned_at, now()),
                       capabilities_epoch = capabilities_epoch + 1, updated_at = now()
                 WHERE id = :p RETURNING id
            """), {"p": principal_id})).first())
            await conn.execute(text(
                "UPDATE platform_sessions SET revoked_at = now() WHERE user_id = :p AND revoked_at IS NULL"),
                {"p": principal_id})
        else:
            # Only the named products' sessions; the person keeps working in the others.
            await conn.execute(text("""
                UPDATE platform_sessions SET revoked_at = now()
                 WHERE user_id = :p AND revoked_at IS NULL AND audience = ANY(:apps)
            """), {"p": principal_id, "apps": list(body.apps)})

    signed_out = False
    if deprovisioned:
        async with operator_tx(_engine(request)) as conn:
            elsewhere = (await conn.execute(text(
                "SELECT count(*) FROM platform_principals WHERE person_id = :pe AND deprovisioned_at IS NULL"),
                {"pe": person_id})).scalar()
            if not elsewhere:
                await conn.execute(text(
                    "UPDATE platform_credentials SET is_active = false, updated_at = now() WHERE person_id = :pe"),
                    {"pe": person_id})
                ttl = await _person_revocation_ttl(conn)
        if not elsewhere:
            from app import redis_support

            signed_out = bool(redis_support.is_enabled() and await redis_support.revoke_person(person_id, ttl))
    return {"principal_id": str(principal_id), "revoked_roles": revoked, "roles_left": left,
            "deprovisioned": deprovisioned, "signed_out_everywhere": signed_out}


class SwitchIn(BaseModel):
    #: The products the caller speaks for: the actor must administer the person's roles in these, and Activate gives
    #: back the roles a removal took in these. The switch itself is the person's, in every product.
    apps: list[Literal["agentcore", "helix"]] = Field(min_length=1)
    acting_person_id: uuid.UUID | None = None


async def _switch_target(conn, principal_id: uuid.UUID):
    row = (await conn.execute(text(
        "SELECT person_id, status FROM platform_principals WHERE id = :p AND type = 'human'"),
        {"p": principal_id})).mappings().first()
    if row is None:
        raise fail(404, "not_found", "principal_not_found", "No such person in this organisation.")
    return row


async def _may_switch(conn, org_id, caller: dict, actor, principal_id, apps, extra_scopes=()) -> None:
    """A service acts for a person who must administer every scope, in its products, that the target holds a role
    at (and every scope a role is about to be given back at). An operator is root."""
    if caller.get("kind") != "service":
        return
    for app in apps:
        scopes = set((await conn.execute(text(
            "SELECT DISTINCT b.scope_path::text FROM platform_role_bindings b "
            "JOIN platform_roles r ON r.id = b.role_id WHERE b.subject_id = :p AND r.app = :a "
            "AND b.revoked_at IS NULL"), {"p": principal_id, "a": app})).scalars().all())
        scopes |= {s for a, s in extra_scopes if a == app}
        if scopes and not await _acting_administers(conn, org_id, actor, app, sorted(scopes)):
            raise _not_their_call()


@router.post("/orgs/{org_id}/principals/{principal_id}:suspend")
async def suspend_principal(org_id: uuid.UUID, principal_id: uuid.UUID, body: SwitchIn,
                            request: Request, caller: dict = Depends(require_service_or_operator)) -> Any:
    """Deactivate a person in this organisation: they keep every role and can use none of them, until `:activate`.

    The principal becomes `suspended` with `deprovisioned_at` set, which every check that admits a person already
    refuses (sign-in, refresh, `/me/orgs`, the OIDC callback, both products). Their sessions end and the capability
    epoch moves; when they are in no other organisation their password stops working and their tokens are revoked.
    A removed person stays removed. Idempotent.
    """
    _own_app_only(caller, body.apps)
    actor = caller.get("person_id") or body.acting_person_id
    if not actor:
        raise fail(422, "unprocessable", "no_actor",
                   "A deactivation must name who made it. A service caller must send acting_person_id.")
    async with tenant_tx(_engine(request), org_id) as conn:
        person_id = (await _switch_target(conn, principal_id))["person_id"]
        await _may_switch(conn, org_id, caller, actor, principal_id, body.apps)
        suspended = bool((await conn.execute(text("""
            UPDATE platform_principals
               SET status = 'suspended', deprovisioned_at = COALESCE(deprovisioned_at, now()),
                   capabilities_epoch = capabilities_epoch + 1, updated_at = now()
             WHERE id = :p AND status = 'active' RETURNING id
        """), {"p": principal_id})).first())
        await conn.execute(text(
            "UPDATE platform_sessions SET revoked_at = now() WHERE user_id = :p AND revoked_at IS NULL"),
            {"p": principal_id})

    signed_out = False
    if suspended:
        async with operator_tx(_engine(request)) as conn:
            elsewhere = (await conn.execute(text(
                "SELECT count(*) FROM platform_principals WHERE person_id = :pe AND deprovisioned_at IS NULL"),
                {"pe": person_id})).scalar()
            if not elsewhere:
                await conn.execute(text(
                    "UPDATE platform_credentials SET is_active = false, updated_at = now() WHERE person_id = :pe"),
                    {"pe": person_id})
                ttl = await _person_revocation_ttl(conn)
        if not elsewhere:
            from app import redis_support

            signed_out = bool(redis_support.is_enabled() and await redis_support.revoke_person(person_id, ttl))
    return {"principal_id": str(principal_id), "suspended": suspended, "signed_out_everywhere": signed_out}


@router.post("/orgs/{org_id}/principals/{principal_id}:activate")
async def activate_principal(org_id: uuid.UUID, principal_id: uuid.UUID, body: SwitchIn,
                             request: Request, caller: dict = Depends(require_service_or_operator)) -> Any:
    """Switch a deactivated or removed person back on in this organisation; their password works again.

      * Deactivated: they kept every role, so switching them on is all there is.
      * Removed: the roles the removal took in the named products (`revoked_reason = 'removed'`) are granted again,
        as new bindings by the actor -- the revoked ones stay as history -- except where the same role is already
        live or its department has since been archived. Roles granted while they were away are untouched.
    Their work does not come back: it stays with whoever it was handed to. Idempotent.
    """
    _own_app_only(caller, body.apps)
    actor = caller.get("person_id") or body.acting_person_id
    if not actor:
        raise fail(422, "unprocessable", "no_actor",
                   "An activation must name who made it. A service caller must send acting_person_id.")
    async with tenant_tx(_engine(request), org_id) as conn:
        person_id = (await _switch_target(conn, principal_id))["person_id"]
        taken = (await conn.execute(text("""
            SELECT DISTINCT ON (b.role_id, b.scope_path) b.id, b.role_id, r.app, r.key, b.scope_type, b.scope_id,
                   b.scope_path::text AS scope, b.valid_to,
                   (b.scope_id IS NOT NULL AND u.archived_at IS NOT NULL) AS archived
              FROM platform_role_bindings b
              JOIN platform_roles r ON r.id = b.role_id
              LEFT JOIN platform_org_units u ON u.id = b.scope_id
             WHERE b.subject_id = :p AND b.kind = 'binding' AND b.revoked_reason = 'removed'
               AND r.app = ANY(:apps) AND (b.valid_to IS NULL OR b.valid_to > now())
               AND NOT EXISTS (SELECT 1 FROM platform_role_bindings l
                                WHERE l.subject_id = b.subject_id AND l.role_id = b.role_id
                                  AND l.scope_path = b.scope_path AND l.revoked_at IS NULL)
             ORDER BY b.role_id, b.scope_path, b.revoked_at DESC
        """), {"p": principal_id, "apps": list(body.apps)})).mappings().all()
        back = [t for t in taken if not t["archived"]]
        await _may_switch(conn, org_id, caller, actor, principal_id, body.apps,
                          [(t["app"], t["scope"]) for t in back])
        for t in back:
            await conn.execute(text("""
                INSERT INTO platform_role_bindings
                  (org_id, kind, subject_type, subject_id, role_id, scope_type, scope_id, scope_path,
                   valid_to, granted_by, grant_reason, source)
                VALUES (:org, 'binding', 'user', :p, :role, :stype, :sid, CAST(:scope AS ltree),
                        :valid_to, :by, 'given back when the person was activated', 'manual')
            """), {"org": org_id, "p": principal_id, "role": t["role_id"], "stype": t["scope_type"],
                   "sid": t["scope_id"], "scope": t["scope"], "valid_to": t["valid_to"], "by": actor})
        for t in back:   # each removal gives a role back once
            await conn.execute(text(
                "UPDATE platform_role_bindings SET revoked_reason = 'removed; given back' "
                " WHERE subject_id = :p AND revoked_reason = 'removed' AND role_id = :role "
                "   AND scope_path = CAST(:scope AS ltree)"),
                {"p": principal_id, "role": t["role_id"], "scope": t["scope"]})
        activated = bool((await conn.execute(text("""
            UPDATE platform_principals
               SET status = 'active', deprovisioned_at = NULL,
                   capabilities_epoch = capabilities_epoch + 1, updated_at = now()
             WHERE id = :p AND status IN ('suspended', 'deprovisioned') RETURNING id
        """), {"p": principal_id})).first())

    async with operator_tx(_engine(request)) as conn:
        await conn.execute(text(
            "UPDATE platform_credentials SET is_active = true, updated_at = now() "
            " WHERE person_id = :pe AND NOT is_active"), {"pe": person_id})
    return {"principal_id": str(principal_id), "activated": activated,
            "given_back": [{"app": t["app"], "role": t["key"], "scope": t["scope"]} for t in back],
            "not_given_back": [{"app": t["app"], "role": t["key"], "scope": t["scope"],
                                "reason": "its department was archived"} for t in taken if t["archived"]]}


async def _person_revocation_ttl(conn) -> int:
    from app.api.auth import _revocation_ttl

    return await _revocation_ttl(conn)


@router.get("/orgs/{org_id}/bindings/all", response_model=list[BindingOut])
async def list_bindings(org_id: uuid.UUID, request: Request,
                        include_revoked: bool = False,
                        caller: dict = Depends(require_service_or_operator)) -> Any:
    """Every binding in the org — the console's list view.

    A separate route rather than optional parameters on
    GET /orgs/{id}/bindings, whose EXACT-scope semantics are load-bearing:
    that endpoint answers "who is this department's admin", and widening it to
    a prefix match would start returning the org-level Super Admin, who is not.
    """
    async with tenant_tx(_engine(request), org_id) as conn:
        rows = (await conn.execute(text("""
            SELECT b.id, b.subject_id, r.app, r.key AS role,
                   b.scope_path::text AS scope_path,
                   b.valid_from AS granted_at, b.granted_by,
                   b.revoked_at, p.email, p.display_name
              FROM platform_role_bindings b
              JOIN platform_roles r ON r.id = b.role_id
              LEFT JOIN platform_principals p ON p.id = b.subject_id
             WHERE b.org_id = app_current_org()
               AND b.kind = 'binding'
               AND (CAST(:include_revoked AS boolean) OR b.revoked_at IS NULL)
             ORDER BY b.valid_from DESC, b.id
        """), {"include_revoked": include_revoked})).mappings().all()
    return [dict(r) for r in rows]
