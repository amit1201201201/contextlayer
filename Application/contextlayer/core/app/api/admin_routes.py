"""The Helix admin page: who holds which role, where, and how to grant one.

The AgentCore equivalent is `api/users.py` behind the console's Admin Page --
a list of people with their organisation, department, role and who created
them, plus a New User form. Helix had no such screen at all: bindings could be
made from the control-plane console and from nowhere inside the product.

WHY THIS PROXIES RATHER THAN QUERIES. `helix_app_rw` holds NO privilege on
`platform_role_bindings`, `platform_principals` or `platform_org_units` -- none
at all, deliberately, and `agentcore_app` is the same. So Helix asks the
control plane over HTTP with its service key, exactly as `approver.py` does for
routing an approval. There is no second copy of the binding table here and
there must never be one: a product that keeps its own list of who may do what
is the split truth this whole workstream removed.

WHAT THE CONTROL PLANE NEEDED FOR THIS. `GET /orgs/{id}/bindings/all` and
`POST /orgs/{id}/bindings` were guarded by `require_operator` -- a HUMAN guard
-- so a service could not call either. They now take
`require_service_or_operator`, and the create route accepts `acting_person_id`
because `granted_by` is NOT NULL and a service has no session to read a person
from. An unattributed grant is refused rather than written with a NULL.

THE GUARD HERE IS `role.grant`, which `super_admin` and `workspace_admin` hold
and `reviewer` does not. Granting a role is not the same act as approving
somebody else's work: a reviewer judges content, an admin decides who may act.
That is the same split AgentCore draws between `department_admin` and the rest.
"""

from __future__ import annotations

import logging
from datetime import datetime
import os
import re
from typing import Any

from fastapi import APIRouter, Body, Depends
from pydantic import BaseModel, Field

from ..db.session import Principal
from ..errors import HelixError, capability_denied
from .deps import get_principal, requires

log = logging.getLogger("helix.api.admin")

router = APIRouter(prefix="/helix/api/v1", tags=["admin"])

#: The five personas a Helix binding can carry. Refused here rather than
#: forwarded, so a typo is a named error from the product the operator is
#: looking at instead of a 422 from a service they have never heard of.
HELIX_ROLES = ("super_admin", "workspace_admin", "reviewer", "creator", "consumer")

#: How much authority each role carries. LOWER IS MORE.
#:
#: Separate from `HELIX_ROLES`, which is display order. `reviewer` and
#: `creator` share a rank because they are peers -- the checker and the maker
#: of the same workspace, neither senior to the other -- and reading a ceiling
#: off tuple position would have made `reviewer` able to grant `creator` the
#: day somebody sorted the tuple alphabetically.
_GRANT_RANK = {
    "super_admin": 0,
    "workspace_admin": 1,
    "reviewer": 2,
    "creator": 2,
    "consumer": 3,
}


def _acting_role(principal: Principal) -> str | None:
    """This caller's Helix role, from their BINDING.

    `_dev_role` is badly named -- it is not dev-only. `get_principal` stamps it
    from `roles_by_app["helix"]`, which the control plane answers from the role
    binding, and the session path stamps it from the session row. `deps` calls
    it "a label" because authorisation everywhere else in Helix is decided from
    ACTIONS, not from a role name.

    HERE IT IS LOAD-BEARING, and that is deliberate: a grant ceiling is a
    statement about roles, and comparing action sets instead would mean
    fetching the catalogue on every grant and inventing a subset rule for two
    roles that hold overlapping-but-unequal actions.

    IT FAILS CLOSED. An unresolved role grants nothing rather than defaulting
    to something workable -- `capabilities_for` defaults this to "consumer" for
    display, and a ceiling that quietly assumed a role would be a ceiling that
    guesses. A refused grant is a support ticket; a guessed one is an
    escalation.
    """
    return getattr(principal, "_dev_role", None)


def grantable_roles(acting_role: str | None) -> list[str]:
    """The roles this caller may hand out: strictly beneath their own.

    NOT every role. Until this existed, `/admin/people` returned all five to
    everybody and the page offered `super_admin` in the dropdown to a Workspace
    Admin -- who could then grant it, because nothing on the write path
    disagreed. Granting your own rank is ordinary delegation and stays allowed;
    granting ABOVE it is minting authority you do not hold.

    An unknown or absent role grants nothing. A caller whose role could not be
    resolved is not a caller who should be handing out roles.
    """
    mine = _GRANT_RANK.get(acting_role or "")
    if mine is None:
        return []
    # STRICTLY BELOW, not "at or below".
    #
    # Peer appointment is how one compromised holder becomes two, and the
    # holder who would notice is the one doing it. A Workspace Admin staffs
    # their workspace with reviewers and creators; a second Workspace Admin is
    # the Super Admin's decision, one level up, exactly as a second Super Admin
    # is the control plane's.
    #
    # `super_admin` therefore needs no special case any more: nothing outranks
    # it, so no caller can ever offer it. It remains grantable in the
    # control-plane console, which is the surface that owns roles.
    return [r for r in HELIX_ROLES if _GRANT_RANK[r] > mine]


def _guard_grant(
    acting_role: str | None,
    scopes: tuple[str, ...],
    role: str,
    scope_path: str,
) -> None:
    """The two ceilings, in ONE place, for BOTH write paths.

    They were written inline on `add_helix_person` and simply absent from
    `grant_helix_role`, which is how the scope rule came to be documented as
    universal while one of the two endpoints ignored it. A shared guard cannot
    be half-applied.
    """
    if not _covers(scopes, scope_path):
        raise capability_denied(
            details={"scope_path": scope_path, "held": list(scopes)},
            message=(
                f"You may not grant at {scope_path}. Your own binding does "
                f"not cover it."
            ),
        )
    allowed = grantable_roles(acting_role)
    if role not in allowed:
        raise capability_denied(
            details={"role": role, "your_role": acting_role, "you_may_grant": allowed},
            message=(
                f"You may not grant {role.replace('_', ' ')}. As "
                f"{(acting_role or 'an unresolved role').replace('_', ' ')} "
                f"you may grant: {', '.join(allowed) or 'nothing'}."
            ),
        )



class GrantIn(BaseModel):
    subject_id: str = Field(min_length=1)
    role: str = Field(min_length=1)
    scope_path: str = Field(min_length=1)
    reason: str | None = None


def _settings():
    from ..config import get_settings

    return get_settings()


def _base_url() -> str:
    """The control plane's origin, from SETTINGS -- not from os.getenv.

    `.env` is loaded by pydantic settings, NOT into `os.environ`, so an
    `os.getenv` here returns empty on a correctly configured deployment and the
    call falls back to localhost with no credential. That is exactly how this
    surfaced: the admin page rendered "no_credential" while
    `HELIX_PLATFORM_SERVICE_KEY` was set in `.env` the whole time.
    """
    base = (_settings().platform_base_url or "http://127.0.0.1:8007").rstrip("/")
    if base.endswith("/platform/v1"):
        base = base[: -len("/platform/v1")]
    return base


def _service_key() -> str:
    return (_settings().platform_service_key or "").strip()


def _headers() -> dict[str, str]:
    """The service credential, on every call.

    Helix is a SERVICE on these routes -- there is no operator session to
    forward -- so the control plane authorises it by key. Without this header
    every call is `no_credential` and the admin page shows an empty list that
    looks like an empty estate.
    """
    h = {"X-Platform-Contract-Version": "1"}
    key = _service_key()
    if key:
        h["X-Service-Key"] = key
    return h


def _client():
    from .deps import _http

    return _http


def _upstream_error(exc: Exception, doing: str) -> HelixError:
    """Turn a control-plane failure into something an operator can act on.

    A raw 502 tells them the product is broken. Naming the control plane tells
    them WHICH thing is unreachable, which is the difference between raising a
    Helix bug and checking a deployment.
    """
    detail = getattr(getattr(exc, "response", None), "text", "")[:200]
    status = getattr(getattr(exc, "response", None), "status_code", 502)
    log.warning("Control plane refused while %s: %s: %s", doing,
                type(exc).__name__, detail or exc)
    return HelixError(
        code="admin.control_plane_unavailable",
        status=status if status in (400, 401, 403, 404, 409, 422) else 502,
        message=f"The control plane could not complete this: {doing}.",
        remediation=(detail or "Check that the control plane is reachable and "
                     "that Helix's service key is configured."),
    )


@router.get("/admin/bindings", dependencies=[Depends(requires("role.grant"))])
def list_helix_bindings(
    principal: Principal = Depends(get_principal),
    include_revoked: bool = False,
) -> dict[str, Any]:
    """Everyone holding a Helix role in this organisation.

    Filtered to `app = 'helix'` HERE rather than asking the control plane to do
    it: the same organisation's AgentCore bindings are none of this screen's
    business, and a product that lists another product's grants invites
    somebody to revoke one from the wrong place.
    """
    try:
        res = _client().get(
            f"{_base_url()}/platform/v1/orgs/{principal.org_id}/bindings/all",
            headers=_headers(),
            params={"include_revoked": include_revoked},
            timeout=float(os.getenv("HELIX_ADMIN_TIMEOUT", "5.0")),
        )
        res.raise_for_status()
    except Exception as exc:  # noqa: BLE001
        raise _upstream_error(exc, "listing role bindings") from exc

    rows = [b for b in res.json() if b.get("app") == "helix"]
    rows.sort(key=lambda b: (b.get("scope_path") or "", b.get("role") or ""))
    return {"bindings": rows, "total": len(rows), "roles": list(HELIX_ROLES)}


def _covers(scope_paths, path: str | None) -> bool:
    """Does one of `scope_paths` sit at or above `path`? ltree ancestry, in Python.

    IN PYTHON HERE, AND ONLY HERE. `scope_clause` pushes this into SQL for
    Helix's own tables, which is right -- filtering after the database answered
    means it already returned rows the caller may not see. This list does not
    come from a database Helix owns; it arrives over HTTP from the control
    plane, so there is no query to push a predicate into. Narrowing what has
    already crossed the wire is the only option available, and pretending
    otherwise by naming it like the SQL helper would hide that.
    """
    if not scope_paths:
        return True
    if path is None:
        return False
    for held in scope_paths:
        if not held:
            continue
        if path == held or path.startswith(held + "."):
            return True
    return False


@router.get("/admin/people", dependencies=[Depends(requires("role.grant"))])
def list_helix_people(
    principal: Principal = Depends(get_principal),
    include_unbound: bool = True,
) -> dict[str, Any]:
    """Everyone an administrator may grant a Helix role to. **The directory.**

    WHY THIS EXISTS. `/admin/bindings` answers "who holds a role", and the
    admin page was built on it alone -- so granting a role meant typing a
    principal UUID into a free-text box. Nobody knows a UUID by heart, which
    made the one action the page exists for effectively unusable. AgentCore's
    admin page has listed PEOPLE since it shipped; this is the same idea with
    Helix's vocabulary.

    A PERSON WITH NO BINDING IS THE POINT. They are invisible to
    `/admin/bindings` by definition, and they are exactly who an administrator
    opened this page to find -- granting them something is the reason to be
    here.

    SCOPE NARROWING, and the conservative direction where it is ambiguous. A
    Workspace Admin at `org.acme.hr` sees people bound at or beneath that
    scope. An UNBOUND person has no scope to compare, so they are shown only to
    a caller whose own binding is org-level: listing every unattached person in
    the organisation to a workspace-scoped administrator hands them the
    company directory, which is not what `role.grant` at one workspace is for.
    Under-showing is a support ticket; over-showing is a disclosure.

    A Workspace Admin who genuinely needs to grant to somebody outside that set
    can still do it -- `POST /admin/bindings` takes a principal id, and the
    refusal to LIST somebody is not a refusal to grant to them.
    """
    try:
        res = _client().get(
            f"{_base_url()}/platform/v1/orgs/{principal.org_id}/principals",
            headers=_headers(),
            # INACTIVE PEOPLE ARE LISTED. The control plane defaults this
            # off, so a person added with Active unticked was written and then
            # did not appear in the table at all -- no error, no row, and no
            # way to switch them on again from the page that created them. The
            # Active column exists precisely to show the difference.
            params={"app": "helix", "include_inactive": "true"},
            timeout=float(os.getenv("HELIX_ADMIN_TIMEOUT", "5.0")),
        )
        res.raise_for_status()
    except Exception as exc:  # noqa: BLE001
        raise _upstream_error(exc, "listing people") from exc

    scopes = tuple(principal.scope_paths or ())
    acting_role = _acting_role(principal)
    org_scoped = any(len([x for x in (s or "").split(".") if x]) <= 2 for s in scopes)

    # THE SAME CEILING, APPLIED TO PEOPLE. An administrator lists those they
    # could act on, which is those strictly beneath them -- so a Super Admin's
    # page shows workspace admins and down, and a Workspace Admin's shows
    # reviewers, creators and consumers. Nobody sees their own row.
    #
    # A person's rank is their STRONGEST visible binding: holding creator
    # somewhere does not make somebody junior if they also hold workspace admin
    # here. Somebody with no binding at all outranks nobody and is always
    # listed -- they are precisely who this page was opened to find.
    #
    # Fails closed with the grant list: an unresolved role hands out nothing
    # and sees nobody, rather than guessing in the direction of showing more.
    mine = _GRANT_RANK.get(acting_role or "")

    people = []
    for row in res.json():
        # DELETED PEOPLE STAY LISTED, as "Removed", so Activate can bring them back with their roles. With no live
        # role they count as unbound below: listed to an organisation-level administrator only.
        bindings = row.get("bindings") or []
        if bindings:
            visible = [b for b in bindings if _covers(scopes, b.get("scope_path"))]
            if not visible:
                continue
            if mine is None:
                continue
            strongest = min(
                (_GRANT_RANK.get(b.get("role") or "", 99) for b in visible),
                default=99)
            if strongest <= mine:
                continue
            row = {**row, "bindings": visible}
        elif not (include_unbound and (org_scoped or not scopes)):
            continue
        people.append(row)

    people.sort(key=lambda r: ((r.get("display_name") or r.get("email") or "").lower()))
    return {
        "people": people,
        "total": len(people),
        # WHAT THIS CALLER MAY GRANT, not every role that exists. The page
        # builds its dropdown from this, and offering an option the write path
        # then refuses is the "controls written but never read" shape: the UI
        # teaches a rule the API disagrees with. `acting_role` is returned too
        # so the page can say WHY the list is short.
        "roles": grantable_roles(acting_role),
        "acting_role": acting_role,
        "all_roles": list(HELIX_ROLES),
        "scope_paths": list(scopes),
        "note": (
            "Breadth comes from the scope a binding sits at. People you cannot "
            "see here are outside your scope, not absent."
        ),
    }


#: The Agent Fabric role a Helix role becomes when an operator ticks "also
#: create in Agent Fabric".
#:
#: STATED, NOT INFERRED. `platform/backend/app/api/users.py` maps only the two
#: admin roles across and falls everything else to a read-only floor, and its
#: comment is right about why: guessing that a creator is a developer would
#: grant write access in a product nobody asked about. This map is reached only
#: from an explicit tick, which is the case that comment excludes.
#:
#: `reviewer` is absent deliberately — Agent Fabric has no reviewer, and the
#: nearest role would either over-grant or under-grant. It stays a Helix role
#: until somebody decides what it means over there.
#:
#: `consumer` maps to Agent Fabric's OWN `consumer`, not `business_user`.
#: Both products already have a role that means the same thing under the
#: same word; routing to `business_user` instead would mix a name match
#: (`consumer`/`consumer`) with an unrelated 22-permission role that a
#: mere consumer never asked for. `business_user` has no Helix twin, same
#: as `reviewer` has none here — see `HELIX_MEMBER_ROLE` on the AgentCore
#: side.
AGENTCORE_EQUIVALENT = {
    "workspace_admin": "department_admin",
    "creator": "developer",
    "consumer": "consumer",
}


class NewPersonIn(BaseModel):
    """Somebody to add to this organisation, and the Helix role they start with."""

    email: str
    display_name: str | None = None
    first_name: str | None = None
    last_name: str | None = None
    role: str = "consumer"
    scope_path: str
    #: When the role lapses. Null means it does not.
    expires_at: datetime | None = None
    #: Whether the principal is usable straight away. AgentCore's dialog has
    #: had this checkbox since it shipped; Helix created everybody active with
    #: no way to say otherwise.
    active: bool = True
    #: Which products the appointment covers. Read only when a SUPER ADMIN
    #: appoints a `workspace_admin`: `["helix","agentcore"]` also binds the
    #: person as `agentcore.department_admin` at the same scope — the
    #: workspace and the department are one org-unit row, so this mints a
    #: second role binding, never a second workspace. Declared explicitly or
    #: Pydantic drops it (the model-registry `products` lesson, ee6ad4b7).
    products: list[str] | None = None


@router.post("/admin/people", status_code=201,
             dependencies=[Depends(requires("role.grant"))])
def add_helix_person(
    body: NewPersonIn,
    principal: Principal = Depends(get_principal),
) -> dict[str, Any]:
    """Add a person to Helix. **The other half of the admin page.**

    Until now the page could only hand a role to somebody the platform already
    knew. Anybody else -- a new joiner, a colleague who has never opened either
    product -- could not be added at all, which is the first thing an
    administrator wants to do and the reason AgentCore's admin page has had a
    New User button since it shipped.

    WHO MAY DO THIS is `role.grant`, which in Helix is held by `super_admin`
    and `workspace_admin`. That is deliberately the SAME guard as granting a
    role, because it is the same act: creating a person who holds nothing
    would be pointless, and creating one who holds something IS a grant. A
    separate permission would let somebody create people they could not then
    give access to.

    THE SCOPE IS CHECKED HERE, and it is the part worth getting right. A
    Workspace Admin holds `role.grant` at their workspace, so without this a
    workspace-scoped administrator could add somebody as `super_admin` at
    `org.acme` -- minting authority above their own, which is privilege
    escalation wearing an ordinary form. They may only place a person at or
    beneath the scope they themselves hold.

    THE ROLE IS CHECKED TOO, now. A Workspace Admin may still appoint another
    Workspace Admin within their workspace -- ordinary delegation -- but may
    not appoint a Super Admin anywhere, including at their own scope. Scope
    alone was not a ceiling: `super_admin` holds six dangerous actions that
    `workspace_admin` does not, so minting one at your own workspace is
    granting yourself what your role withholds. Both ceilings now live in
    `_guard_grant`, which the sibling grant endpoint calls as well.
    """
    _guard_grant(
        _acting_role(principal),
        tuple(principal.scope_paths or ()),
        body.role,
        body.scope_path,
    )

    try:
        res = _client().post(
            f"{_base_url()}/platform/v1/orgs/{principal.org_id}/principals",
            headers=_headers(),
            json={
                "email": body.email,
                "display_name": body.display_name,
                "first_name": body.first_name,
                "last_name": body.last_name,
                "app": "helix",
                "role": body.role,
                "scope_path": body.scope_path,
                "valid_to": body.expires_at.isoformat() if body.expires_at else None,
                # SUSPENDED, not deprovisioned or revoked. Unticking Active
                # on a form is "not yet" -- the account exists and is meant to
                # be switched on later. The other two are terminal states an
                # administrator should have to ask for explicitly.
                "status": "active" if body.active else "suspended",
                # The control plane authenticates Helix, not the person behind
                # the request, and refuses an unattributed creation rather than
                # writing a NULL. Same rule as the grant and the revoke.
                "acting_person_id": str(principal.user_id) if principal.user_id else None,
            },
            timeout=float(os.getenv("HELIX_ADMIN_TIMEOUT", "5.0")),
        )
        res.raise_for_status()
    except Exception as exc:  # noqa: BLE001
        raise _upstream_error(exc, "adding a person") from exc

    out = res.json()

    # "CREATE IN BOTH PRODUCTS." The workspace and the AgentCore department
    # are one org-unit row; ticked, this mints the SECOND role binding —
    # agentcore.department_admin, same person, same scope. SUPER ADMIN ONLY,
    # enforced here and not merely hidden in the UI: the control plane
    # authenticates Helix as a service and re-checks nothing, and a Workspace
    # Admin must not appoint admins in a product they may not govern.
    # The endpoint is idempotent on email, so the person just created is
    # adopted rather than duplicated. Create-only by product decision — a
    # later revoke in either product is never mirrored.
    mirror_role = AGENTCORE_EQUIVALENT.get(body.role)
    if mirror_role and "agentcore" in (body.products or []):
        # WHO MAY MIRROR WHAT. Appointing the unit's ADMIN in the other
        # product is a Super Admin's act, as it is on the Agent Fabric side.
        # Adding a MEMBER to a unit is the unit administrator's own business,
        # and they may already grant the equivalent role here — so requiring a
        # Super Admin for that would make the tick useless to the person who
        # actually staffs the workspace.
        if mirror_role == "department_admin" and _acting_role(principal) != "super_admin":
            raise capability_denied(
                details={"role": _acting_role(principal)},
                message=(
                    "Only a Super Admin may create the department in both "
                    "products. The Helix appointment above was made."
                ),
            )
        try:
            res2 = _client().post(
                f"{_base_url()}/platform/v1/orgs/{principal.org_id}/principals",
                headers=_headers(),
                json={
                    "email": body.email,
                    "display_name": body.display_name,
                    "first_name": body.first_name,
                    "last_name": body.last_name,
                    "app": "agentcore",
                    "role": mirror_role,
                    "scope_path": body.scope_path,
                    "valid_to": body.expires_at.isoformat() if body.expires_at else None,
                    "status": "active" if body.active else "suspended",
                    "acting_person_id": str(principal.user_id) if principal.user_id else None,
                },
                timeout=float(os.getenv("HELIX_ADMIN_TIMEOUT", "5.0")),
            )
            res2.raise_for_status()
        except Exception as exc:  # noqa: BLE001
            # The Helix half is already committed upstream — say so, rather
            # than reporting a failure that reads as "nothing happened".
            raise _upstream_error(
                exc,
                f"adding the AgentCore {mirror_role} (the Helix {body.role} "
                f"WAS created; retry the AgentCore half from AgentCore's own "
                f"admin page)",
            ) from exc
        out["agentcore"] = res2.json()

    return out


@router.get("/admin/workspaces", dependencies=[Depends(requires("role.grant"))])
def list_helix_workspaces(
    principal: Principal = Depends(get_principal),
) -> dict[str, Any]:
    """The departments a person may be placed in. **The Department dropdown.**

    AgentCore's New User dialog picks a department from a list. Helix asked for
    an ltree path typed by hand -- `org.acme.hr` -- which is a machine key
    offered to a human, and a typo there does not fail loudly: the control
    plane refuses a scope that does not exist, so the whole add fails with a
    message about a path rather than about the department.

    NARROWED TO WHAT THE CALLER COVERS, by the same `_covers` the directory
    uses. A Workspace Admin may only place somebody at or beneath their own
    scope, so offering them departments they cannot use would be a dropdown
    whose options are refused on submit.

    The org root is included when the caller holds it: placing somebody at the
    whole organisation is a legitimate choice and is exactly what a Super Admin
    granting another Super Admin is doing.
    """
    try:
        res = _client().get(
            f"{_base_url()}/platform/v1/orgs/{principal.org_id}/workspaces",
            headers=_headers(),
            timeout=float(os.getenv("HELIX_ADMIN_TIMEOUT", "5.0")),
        )
        res.raise_for_status()
    except Exception as exc:  # noqa: BLE001
        raise _upstream_error(exc, "listing departments") from exc

    scopes = tuple(principal.scope_paths or ())
    units = [
        {
            "id": u.get("id"),
            "key": u.get("key"),
            "name": u.get("name"),
            "kind": u.get("kind"),
            "scope_path": u.get("scope_path"),
        }
        for u in res.json()
        if u.get("status") in (None, "active") and _covers(scopes, u.get("scope_path"))
    ]
    # THE CALLER'S OWN SCOPES, when no unit row carries them.
    #
    # `platform_org_units` can be legitimately empty -- an organisation that
    # has not yet been divided into departments has no rows, and
    # `create_binding` handles that by deriving `scope_type = 'org'` with a
    # NULL `scope_id`. Without this the dropdown would be empty on exactly the
    # estate where somebody is trying to add their first people, and the form
    # could not be submitted at all.
    #
    # Every added entry is a scope the caller HOLDS, so it is a placement they
    # may certainly make -- the same test `_covers` applies to the rest.
    known = {u["scope_path"] for u in units}
    for sp in scopes:
        if sp and sp not in known:
            units.append({
                "id": sp, "key": sp.split(".")[-1],
                "name": sp, "kind": "domain" if sp.count(".") <= 1 else "workspace",
                "scope_path": sp,
            })

    units.sort(key=lambda u: (u["scope_path"] or ""))
    return {"workspaces": units, "total": len(units)}


class NewWorkspaceIn(BaseModel):
    """A workspace to create, named the way a person would name it."""

    name: str = Field(min_length=1, max_length=256)
    #: Where it hangs. Defaults to the caller's own scope, which is the org
    #: root for a Super Admin -- the only sensible parent for a new workspace.
    parent_scope: str | None = None


@router.post("/admin/workspaces", status_code=201,
             dependencies=[Depends(requires("role.grant"))])
def create_helix_workspace(
    body: NewWorkspaceIn,
    principal: Principal = Depends(get_principal),
) -> dict[str, Any]:
    """Create a workspace. **The other half of appointing a Workspace Admin.**

    Guarded by `role.grant` and not by a permission of its own, deliberately:
    the only reason this exists is that somebody is being made the admin of the
    thing it creates, and a caller who may not grant that role has no use for a
    workspace they cannot then staff.

    THE SCOPE CEILING APPLIES. A workspace is created beneath a scope the
    caller holds, so a Workspace Admin cannot mint a sibling workspace outside
    their own -- which would be creating authority next to their own rather
    than beneath it.

    THE KEY IS DERIVED FROM THE NAME, because ltree labels admit `[A-Za-z0-9_]`
    only and a person types "Human Resources". The control plane normalises
    hyphens; spaces and everything else are dealt with here so the caller sees
    a name it refused rather than a path it could not parse.
    """
    scopes = tuple(principal.scope_paths or ())
    parent = body.parent_scope or (scopes[0] if scopes else None)
    if not parent:
        raise capability_denied(
            details={"held": list(scopes)},
            message="You hold no scope to create a workspace beneath.",
        )
    if not _covers(scopes, parent):
        raise capability_denied(
            details={"parent_scope": parent, "held": list(scopes)},
            message=(
                f"You may not create a workspace under {parent}. Your own "
                f"binding does not cover it."
            ),
        )

    key = re.sub(r"[^A-Za-z0-9_]+", "_", body.name.strip()).strip("_").lower()
    if not key:
        raise HelixError(
            code="admin.bad_workspace_name", status=422,
            message=f"{body.name!r} has no letters or digits to make a name from.",
            remediation="Use a name containing at least one letter or digit.")

    try:
        res = _client().post(
            f"{_base_url()}/platform/v1/orgs/{principal.org_id}/workspaces",
            headers=_headers(),
            json={"kind": "workspace", "key": key, "name": body.name.strip()},
            timeout=float(os.getenv("HELIX_ADMIN_TIMEOUT", "5.0")),
        )
        if res.status_code == 409:
            raise HelixError(
                code="admin.workspace_exists", status=409,
                message=f"A workspace named {body.name.strip()!r} already exists here.",
                remediation="Pick a different name, or choose the existing "
                            "workspace from the Department list.")
        res.raise_for_status()
    except HelixError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise _upstream_error(exc, f"creating the workspace {body.name!r}") from exc

    return res.json()


@router.get("/admin/matrix", dependencies=[Depends(requires("role.grant"))])
def helix_role_matrix() -> dict[str, Any]:
    """Who may do what, **read from the catalogue** -- Phase 4 items 11 and 12.

    NOT A CONSTANT IN THIS FILE, and not a table in the page. Either would be a
    second copy of the model that nothing compares to the first, which is D3:
    the hand-kept `_AREA_MATRIX` drifted in both directions and nothing failed.
    A page describing the personas in prose drifts the same way and is harder
    to notice, because prose never throws.

    Read-only. Roles are edited in the control plane; a product surface that
    could widen a role would let its holder widen their own.
    """
    try:
        res = _client().get(
            f"{_base_url()}/platform/v1/rbac/matrix",
            headers=_headers(),
            params={"app": "helix"},
            timeout=float(os.getenv("HELIX_ADMIN_TIMEOUT", "5.0")),
        )
        res.raise_for_status()
    except Exception as exc:  # noqa: BLE001
        raise _upstream_error(exc, "reading the role matrix") from exc

    return res.json()


@router.post("/admin/bindings", dependencies=[Depends(requires("role.grant"))],
             status_code=201)
def grant_helix_role(
    body: GrantIn = Body(...),
    principal: Principal = Depends(get_principal),
) -> dict[str, Any]:
    """Grant a Helix role to somebody, at a scope.

    `acting_person_id` IS THIS CALLER. The control plane cannot know who is
    behind a service call, and `granted_by` is NOT NULL precisely so that an
    access review can ask "who granted this?" later. Passing the acting
    principal is what keeps that answerable.

    BOTH CEILINGS APPLY, via the same `_guard_grant` the add-person path uses.
    They were absent here entirely, which is the more dangerous of the two
    write paths to leave open: it grants to somebody who already exists, so it
    needs no email and leaves no new person behind to notice.
    """
    if body.role not in HELIX_ROLES:
        raise HelixError(
            code="admin.unknown_role", status=422,
            message=f"{body.role!r} is not a Helix role.",
            remediation=f"One of: {', '.join(HELIX_ROLES)}.")

    # THIS ENDPOINT HAD NO CEILING AT ALL. `role.grant` was the whole check, so
    # a Workspace Admin bound at one workspace could grant any role at any
    # scope in the organisation -- including `super_admin` at the org root, and
    # including to themselves. The control plane does not catch it: it
    # authenticates Helix as a service and validates only that the role exists,
    # the subject is in the org, and a grantor is named.
    _guard_grant(
        _acting_role(principal),
        tuple(principal.scope_paths or ()),
        body.role,
        body.scope_path,
    )

    try:
        res = _client().post(
            f"{_base_url()}/platform/v1/orgs/{principal.org_id}/bindings",
            headers=_headers(),
            json={
                "subject_id": body.subject_id,
                "app": "helix",
                "role": body.role,
                "scope_path": body.scope_path,
                "grant_reason": body.reason or "granted from the Helix admin page",
                "acting_person_id": str(principal.user_id) if principal.user_id else None,
            },
            timeout=float(os.getenv("HELIX_ADMIN_TIMEOUT", "5.0")),
        )
        res.raise_for_status()
    except HelixError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise _upstream_error(exc, f"granting {body.role} at {body.scope_path}") from exc

    return res.json()


@router.delete("/admin/bindings/{binding_id}",
               dependencies=[Depends(requires("role.grant"))])
def revoke_helix_role(
    binding_id: str,
    principal: Principal = Depends(get_principal),
) -> dict[str, Any]:
    """Revoke a binding. A SOFT revoke on the control-plane side.

    It sets `revoked_at` rather than deleting the row, so the evidence that
    the access was once held survives -- which is the one question an access
    review exists to answer.

    THIS RETURNED 401 ON EVERY CALL until 2026-08-22. The control plane guarded
    the DELETE with `require_operator` -- a human session -- while the matching
    POST had already been widened to `require_service_or_operator`. So Helix
    could grant a role and never take it back, and the Revoke button in the
    admin page failed every time it was pressed. Found by pressing it; no test
    covered it, because the surface it was reached through did not exist yet.

    `acting_person_id` IS THIS CALLER, for the same reason it is on the grant:
    the control plane authenticates Helix, not the person behind the request,
    and `revoked_by` is the half of the record an access review reads. The
    control plane REFUSES an unattributed revocation rather than writing a
    NULL, so omitting this is a 422 and not a silently anonymous act.
    """
    try:
        res = _client().delete(
            f"{_base_url()}/platform/v1/orgs/{principal.org_id}/bindings/{binding_id}",
            headers=_headers(),
            params={"acting_person_id": str(principal.user_id)} if principal.user_id else {},
            timeout=float(os.getenv("HELIX_ADMIN_TIMEOUT", "5.0")),
        )
        res.raise_for_status()
    except Exception as exc:  # noqa: BLE001
        raise _upstream_error(exc, "revoking a role binding") from exc

    return res.json() if res.content else {"revoked": True}
