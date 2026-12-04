"""Who administers a department. ORG-UNITS PLAN, phase 6.

The control plane is the ONLY answer: `department_admin` is a role in
`platform_roles`, a department is a `platform_org_units` row, and who
administers it is a binding at that scope.

WHAT WAS HERE. A three-way arrangement -- `DEPT_ADMIN_FROM_BINDINGS`, default
off, returning `department.admin_user_id` and comparing it against the control
plane's answer while counting agreements -- so that the cutover could happen
without a flag day. It never ran: the comparison needs `department.scope_path`,
and that column was NULL on every row until the departments were projected onto
the tree. Once they were, there was nothing left to compare, because the same
change removed the column.

`None` IS A REAL ANSWER and the callers are written for it. Nobody bound, and a
control plane that cannot answer, both resolve to None rather than to a guess --
a wrong admin routes an approval to the wrong person, which is worse than a
refusal that says why.
"""

from __future__ import annotations

import os
from collections import Counter
from uuid import UUID

from loguru import logger

_counters: Counter[str] = Counter()

MISMATCH = "agentcore_dept_admin_mismatch"
UNAVAILABLE = "agentcore_dept_admin_unavailable"
AGREED = "agentcore_dept_admin_agreed"
NO_BINDING = "agentcore_dept_admin_no_binding"


def dept_admin_counters() -> dict[str, int]:
    return dict(_counters)


def reset_dept_admin_counters() -> None:
    _counters.clear()


async def control_plane_department_admin(org_id: UUID, scope_path: str) -> UUID | None:
    """Who is bound as agentcore.department_admin AT this scope.

    Exact scope, not prefix: an org-level Super Admin inherits authority over
    the department but is NOT its admin, and routing a departmental approval to
    them would be wrong. The control plane's endpoint enforces that; this is
    just the caller.

    Returns the FIRST holder by granted_at when there are several -- two admins
    are now possible, and a caller that needs one must get the same one every
    time.
    """
    from agentcore.services import http_client as _http

    base = os.getenv("PLATFORM_CONTROL_PLANE_URL", "http://localhost:8007")
    timeout = float(os.getenv("AUTHZ_CONTROL_PLANE_TIMEOUT", "2.0"))
    url = f"{base.rstrip('/')}/platform/v1/orgs/{org_id}/bindings"
    # THE SHARED CLIENT. `async with httpx.AsyncClient()` builds a whole
    # client per call -- 154.5 ms against the control plane on this
    # machine, of which about 3 ms was the request. See
    # agentcore/services/http_client.py.
    # THE CALL CARRIED NO CREDENTIAL, AND SO IT ALWAYS 401'd.
    #
    # `/orgs/{id}/bindings` was guarded by `require_operator` -- a HUMAN guard.
    # AgentCore is a service; it has no operator session to present. Every call
    # returned 401, `resolve()` turned that into None, and None is
    # indistinguishable from "this department has no admin". So the department
    # cutover looked like it worked while answering "nobody" for everyone.
    #
    # The route now takes `require_service_or_operator`, which is what the
    # sibling route on line 347 of the same module already used, and this sends
    # the key that /me/capabilities and /access:check already take.
    headers = {}
    service_key = os.getenv("PLATFORM_SERVICE_KEY", "").strip()
    if service_key:
        headers["X-Service-Key"] = service_key

    r = await _http.client().get(url, timeout=timeout, headers=headers,
                                 params={"app": "agentcore",
                                         "role": "department_admin",
                                         "scope_path": scope_path})
    r.raise_for_status()
    holders = r.json().get("holders", [])
    return UUID(holders[0]["subject_id"]) if holders else None


async def resolve(department) -> UUID | None:
    """The department's admin, under whichever source is configured.

    `department` is the AgentCore row -- it carries org_id and the scope_path
    projection column DECO-04 added, which is what makes asking the control
    plane possible without a second lookup.
    """
    # THE CONTROL PLANE IS THE ANSWER, unconditionally. This sat behind
    # DEPT_ADMIN_FROM_BINDINGS, default off, shadow-comparing against
    # `department.admin_user_id` -- and it could never do anything, because the
    # comparison needs `department.scope_path` and that column was NULL on every
    # row until the projection landed. The column is gone now, so there is
    # nothing left to fall back TO and nothing left to disagree with.
    scope_path = getattr(department, "scope_path", None)
    org_id = getattr(department, "org_id", None)
    if not scope_path or not org_id:
        # Not yet backfilled. Not an error and not a disagreement: this
        # department simply has no projection yet, and the column is correct.
        _counters[NO_BINDING] += 1
        return None

    try:
        from_cp = await control_plane_department_admin(org_id, scope_path)
    except Exception as exc:  # noqa: BLE001 -- ANY failure resolves to nobody
        _counters[UNAVAILABLE] += 1
        # THE MESSAGE USED TO SAY "Using department.admin_user_id." It does
        # not, and there is no such column any more. An operator reading that
        # line would go looking for a fallback that cannot exist and would
        # conclude the admin had been served from it.
        logger.warning(
            "Control plane unavailable resolving the admin of {}: {}: {}. "
            "Resolving to nobody -- AgentCore has no standby answer.",
            scope_path, type(exc).__name__, str(exc)[:160])
        return None

    if from_cp is None:
        # The scope exists but nobody is bound. The column still answers, so
        # nothing breaks -- but this is the gap a backfill has to close, and it
        # is counted separately from a disagreement.
        _counters[NO_BINDING] += 1
        return None

    _counters[AGREED] += 1

    # TRANSLATE THE PRINCIPAL BACK TO AN AGENTCORE USER, or every caller gets
    # an id that resolves to nobody.
    #
    # A binding's `subject_id` is a PRINCIPAL -- the control plane's org-scoped
    # identity. Every caller here treats the return value as an
    # `agentcore_user.id`: approvals.py names it `admin_user_id` and hands it
    # straight to `session.get(User, approver_id)`. That lookup returns None for
    # a principal id, so the approval would show no approver and nothing would
    # say why. The old `department.admin_user_id` column held an AgentCore user
    # id, and this function replaced it, so it has to answer in the same
    # currency.
    #
    # principal -> person -> agentcore_user is the whole chain, and the person
    # is the only stable link between the two products' identity tables.
    return await _agentcore_user_for_principal(from_cp)


async def _agentcore_user_for_principal(principal_id: UUID) -> UUID | None:
    """The AgentCore user behind a control-plane principal, or None.

    None rather than a raise: an unmapped principal is a real state -- somebody
    granted in the console who has never signed in to AgentFabric -- and the
    caller already handles "no admin" by refusing with a sentence a person can
    act on.
    """
    from sqlalchemy import text as _sqltext

    from agentcore.services.deps import session_scope

    async with session_scope() as session:
        return (await session.execute(
            _sqltext("""
                SELECT u.id
                  FROM platform_principals p
                  JOIN agentcore_user u ON u.platform_person_id = p.person_id
                 -- The LIVE account. A person removed and activated again has two rows: the deleted one keeps
                 -- the person id, and an approval routed to it reached nobody (2026-11-03).
                 WHERE p.id = :pid AND u.deleted_at IS NULL
                 LIMIT 1
            """), {"pid": str(principal_id)})).scalar()


async def scopes_administered_by(session, user_ids) -> list:
    """The org units these people are bound as `agentcore.department_admin` at.

    THIS REPLACES `select(Department.id).where(Department.admin_user_id == x)`.
    That query asked "which departments does this person administer", which is
    an AUTHORISATION question, and it was answered by a denormalised column on
    a table AgentCore happened to own. The control plane already answers it --
    `department_admin` is a role in `platform_role_actions`, and a department is
    a `platform_org_units` row -- so the binding is the record and the column
    was a second, drifting copy of it.

    It is also why an operator could not see a department admin in the console:
    the fact was written where only one product could read it.

    EXACT SCOPE, NOT PREFIX, matching `control_plane_department_admin` above.
    An org-level Super Admin inherits authority over every department but is not
    the ADMIN of any of them, and treating them as one would route departmental
    approvals to the wrong person and widen a delete cascade.

    ONLY WORKSPACES. `platform_org_units` holds domains as well; a domain is a
    root, not a department, and must not be returned where a department id is
    expected.

    Returns [] when nobody is bound. That is the honest answer after the
    cutover: bindings were NOT backfilled from the old column, deliberately, so
    a person administers what they have been granted and nothing else.
    """
    from sqlalchemy import text as _sqltext

    ids = [user_ids] if not isinstance(user_ids, (list, tuple, set)) else list(user_ids)
    ids = [str(u) for u in ids if u]
    if not ids:
        return []

    rows = (await session.execute(
        _sqltext("""
            SELECT DISTINCT u.id
              FROM platform_role_bindings b
              -- The role is a FOREIGN KEY, not a string on the binding:
              -- `platform_role_bindings` carries `role_id`, and the app and key
              -- live on `platform_roles`. Reading them off the binding is the
              -- shape this query first assumed and the database does not have.
              JOIN platform_roles r
                ON r.id = b.role_id
               AND r.app = 'agentcore'
               AND r.key = 'department_admin'
              JOIN platform_org_units u
                ON u.scope_path = b.scope_path
               AND u.org_id = b.org_id
             -- A binding's subject is a PRINCIPAL, and every caller passes an `agentcore_user.id`. Comparing the
             -- two matched nobody, so every department admin administered nothing: their control panel,
             -- dashboard, cost limits and the delete rights of plans D1/D3 all came back empty. Accept either.
             WHERE (b.subject_id = ANY(CAST(:ids AS uuid[]))
                    OR b.subject_id IN (SELECT p.id FROM platform_principals p
                                          JOIN agentcore_user au ON au.platform_person_id = p.person_id
                                         WHERE au.id = ANY(CAST(:ids AS uuid[])) AND p.org_id = b.org_id))
               AND u.kind = 'workspace'
               AND b.revoked_at IS NULL
               AND (b.valid_to IS NULL OR b.valid_to > now())
        """),
        {"ids": ids},
    )).all()
    return [r[0] for r in rows]


async def grant_role_binding(session, *, org_id, role_id, scope_type, scope_id,
                             scope_path, person_id, actor_id,
                             email=None, display_name=None,
                             reason="recorded by AgentFabric") -> None:
    """Record a role grant where the control plane can see it.

    THE GENERAL FORM OF `grant_department_admin`, which is now a wrapper. There
    are three places AgentCore writes a membership -- an organisation
    membership, a department membership, and the identity mirror -- and all
    three need the same binding written beside it, or the control plane's
    answer drifts from AgentCore's the moment anybody is added.

    A BINDING NEEDS A PRINCIPAL, and a principal is org-scoped: the same human
    working for two organisations is one person with two principals. One is
    created here if it is missing, exactly as the console's own user-creation
    path does.

    IDEMPOTENT. Matched on (subject, role, scope) with `revoked_at IS NULL`, so
    re-granting -- reactivating a member, running the backfill again, saving a
    form twice -- does not stack duplicates.

    SAME TRANSACTION AS THE MEMBERSHIP. The caller has not committed, so a
    membership whose binding cannot be written is a membership that is not
    created. The alternative is exactly the split truth this replaced.

    EVERY LITERAL BELOW IS CONSTRAINED, AND THE FIRST VERSION GOT FOUR WRONG.
    That version had never executed -- no AgentCore binding existed in any
    estate -- so nothing surfaced them. `platform_role_bindings` CHECKs:

        kind          IN ('binding','delegation','elevation')   -- was 'direct'
        subject_type  IN ('user','service_account')             -- was 'principal'
        source        IN ('manual','scim','temporary','recert','break_glass')
                                                                -- was 'product'
        rb_binding_has_role_and_grantor: kind='binding' requires granted_by
                                         NOT NULL -- actor_id was optional
        rb_scoped_kinds_name_a_scope:    a non-org scope_type requires
                                         scope_id NOT NULL -- was never passed

    `scope_id` and `actor_id` are therefore REQUIRED keyword arguments, not
    optional ones: a caller that cannot name the scope or the grantor cannot
    write a valid binding, and finding that out at the database is worse than
    finding it out at the call. `scope_id` may be None only when `scope_type`
    is 'org', which is exactly what the constraint itself allows.
    """
    from sqlalchemy import text as _sqltext

    if not person_id:
        # No platform person means nothing to bind. The caller decides whether
        # that is fatal; silently inventing a principal is not this function's
        # decision to make.
        return

    if actor_id is None:
        raise ValueError(
            "grant_role_binding needs an actor: platform_role_bindings "
            "requires granted_by on a binding, and a grant nobody made is a "
            "grant nobody can be asked about.")

    if scope_type != "org" and not scope_id:
        raise ValueError(
            f"a {scope_type!r} binding must name scope_id; only an org-scoped "
            f"binding may leave it null (rb_scoped_kinds_name_a_scope).")

    # RLS IS FORCED on principals and bindings, and `tenant_isolation` reads
    # `org_id = app_current_org()`. Inside a request this is already set; doing
    # it here as well makes the function safe to call from a script too.
    await session.execute(
        _sqltext("SELECT set_config('app.org_id', :o, true)"), {"o": str(org_id)})

    principal_id = (await session.execute(
        _sqltext("SELECT id FROM platform_principals "
                 " WHERE org_id = :o AND person_id = :p AND type = 'human'"),
        {"o": str(org_id), "p": str(person_id)},
    )).scalar()

    if principal_id is None:
        principal_id = (await session.execute(
            _sqltext("""
                INSERT INTO platform_principals
                       (org_id, type, person_id, email, display_name, status)
                VALUES (:o, 'human', :p, CAST(:email AS citext), :name, 'active')
                RETURNING id
            """),
            {"o": str(org_id), "p": str(person_id),
             "email": email, "name": display_name or email},
        )).scalar()

    # THE GRANTOR IS A PRINCIPAL TOO, resolved through the acting user's person.
    # Falling back to the subject is honest when the actor has no principal in
    # this org: the column is NOT NULL, something granted this, and nothing
    # more precise is known.
    grantor = (await session.execute(
        _sqltext("""
            SELECT p.id FROM platform_principals p
              JOIN agentcore_user u ON u.platform_person_id = p.person_id
             WHERE u.id = :actor AND p.org_id = :o
        """), {"actor": str(actor_id), "o": str(org_id)})).scalar() or principal_id

    await session.execute(
        _sqltext("""
            INSERT INTO platform_role_bindings
                   (org_id, kind, subject_type, subject_id, role_id,
                    scope_type, scope_id, scope_path, source, granted_by,
                    grant_reason)
            SELECT :o, 'binding', 'user', :subj, :role,
                   :stype, CAST(:sid AS uuid), text2ltree(:path),
                   'manual', :grantor, :reason
             WHERE NOT EXISTS (
                   SELECT 1 FROM platform_role_bindings
                    WHERE subject_id = :subj AND role_id = :role
                      AND scope_path = text2ltree(:path)
                      AND revoked_at IS NULL)
        """),
        {"o": str(org_id), "subj": str(principal_id), "role": str(role_id),
         "stype": scope_type, "sid": str(scope_id) if scope_id else None,
         "path": scope_path, "grantor": str(grantor), "reason": reason},
    )


async def grant_department_admin(session, *, org_id, scope_path, person_id,
                                 scope_id, actor_id,
                                 email=None, display_name=None) -> None:
    """Record who administers a department, as a binding rather than a column.

    THE REPLACEMENT FOR `department.admin_user_id = user.id`. That column was
    the only record of the fact, which is why an operator could not see a
    department's admin in the console: it was written where one product could
    read it and the control plane could not.

    A thin wrapper over `grant_role_binding` now -- it resolves the role by key
    and fixes the scope type, because a department is always a workspace.
    """
    from sqlalchemy import text as _sqltext

    if not person_id:
        return

    role_id = (await session.execute(
        _sqltext("SELECT id FROM platform_roles "
                 " WHERE app = 'agentcore' AND key = 'department_admin'")
    )).scalar()
    if role_id is None:
        raise RuntimeError(
            "The agentcore.department_admin role is not in platform_roles. "
            "The catalogue seed has not run, and a department admin cannot be "
            "recorded without it.")

    await grant_role_binding(
        session, org_id=org_id, role_id=role_id, scope_type="workspace",
        scope_id=scope_id, scope_path=scope_path, person_id=person_id,
        actor_id=actor_id, email=email, display_name=display_name,
        reason="department admin, recorded by AgentFabric")


#: Which Helix role an Agent Fabric department role becomes when an operator
#: asks for the person to exist in both products.
#:
#: NOT AN INFERENCE. `platform/backend/app/api/users.py` maps only root and
#: super_admin across and falls everything else to `consumer`, and its comment
#: is right about why: guessing that a developer is a Helix creator would grant
#: write access in a product nobody asked about. This map is only ever reached
#: from an explicit tick on the New User form -- being TOLD is the case that
#: comment excludes, not the case it forbids.
HELIX_MEMBER_ROLE = {
    "developer": "creator",
}
#: `business_user` used to fall here into `consumer` -- narrower than
#: `creator`, so not an over-grant, but still a NAME COLLISION: Helix's
#: `consumer` is also where Agent Fabric's own `consumer` role belongs once
#: it is mirrored (see `AGENTCORE_EQUIVALENT` in Helix's `admin_routes.py`),
#: and a business user is not a consumer -- it is a distinct 22-permission
#: role with no Helix counterpart. Two Agent Fabric roles landing on one
#: Helix role by two different justifications is exactly the kind of
#: mapping decision 010 warned against inferring. Removed rather than
#: guessed at again: a business user now stays Agent Fabric-only, like
#: Helix's own `reviewer` stays Helix-only.


async def grant_helix_member(session, *, org_id, scope_path, scope_id, person_id,
                             agentcore_role, actor_id,
                             email=None, display_name=None) -> str | None:
    """The Helix twin of a department membership. Returns the role granted.

    Same shape as `grant_helix_workspace_admin`, and the same transaction as
    the membership it mirrors: a person who cannot be recorded in Helix means
    the Agent Fabric membership is not created either, rather than a pair that
    silently came apart.
    """
    from sqlalchemy import text as _sqltext

    helix_role = HELIX_MEMBER_ROLE.get(agentcore_role)
    if not helix_role or not person_id:
        return None

    role_id = (await session.execute(
        _sqltext("SELECT id FROM platform_roles "
                 " WHERE app = 'helix' AND key = :k"),
        {"k": helix_role},
    )).scalar()
    if role_id is None:
        raise RuntimeError(
            f"The helix.{helix_role} role is not in platform_roles. The "
            f"catalogue seed has not run, and the cross-product member cannot "
            f"be recorded without it.")

    await grant_role_binding(
        session, org_id=org_id, role_id=role_id, scope_type="workspace",
        scope_id=scope_id, scope_path=scope_path, person_id=person_id,
        actor_id=actor_id, email=email, display_name=display_name,
        reason=f"{helix_role}, mirrored from an AgentFabric department membership")
    return helix_role


async def grant_helix_workspace_admin(session, *, org_id, scope_path, person_id,
                                      scope_id, actor_id,
                                      email=None, display_name=None) -> None:
    """The cross-product half of "create this department in both products".

    A department and a Helix workspace are the SAME `platform_org_units` row —
    what differs per product is the role binding. This writes the Helix twin
    of `grant_department_admin`: `helix.workspace_admin` at the same scope for
    the same person, in the same transaction, so ticking the box can never
    yield a department whose Helix half silently failed.

    Create-only by product decision: revoking either binding later stays a
    per-product act and is never mirrored.
    """
    from sqlalchemy import text as _sqltext

    if not person_id:
        return

    role_id = (await session.execute(
        _sqltext("SELECT id FROM platform_roles "
                 " WHERE app = 'helix' AND key = 'workspace_admin'")
    )).scalar()
    if role_id is None:
        raise RuntimeError(
            "The helix.workspace_admin role is not in platform_roles. "
            "The catalogue seed has not run, and the cross-product admin "
            "cannot be recorded without it.")

    await grant_role_binding(
        session, org_id=org_id, role_id=role_id, scope_type="workspace",
        scope_id=scope_id, scope_path=scope_path, person_id=person_id,
        actor_id=actor_id, email=email, display_name=display_name,
        reason="workspace admin, mirrored from AgentFabric department creation")
