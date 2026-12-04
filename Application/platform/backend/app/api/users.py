"""/platform/v1/identities — every person the platform knows, for the console.

WHY THIS IS NOT `GET /orgs/{org_id}/identities`. That route is tenant-scoped:
it opens a `tenant_tx`, and the RLS policy on `platform_principals` decides
what comes back. The operator console needs the opposite -- everyone, across
every organisation, in one table with one search box -- and there is no org to
scope it to.

WHICH TABLE IS THE SPINE, AND WHY IT MATTERS. `platform_principals` carries
`org_id`, so it is RLS-protected and unreadable through `operator_tx`, which
sets no tenant context at all (that is the intended failure -- see
app/db/session.py). `platform_persons` and `platform_credentials` carry no
org_id and are the identity records proper, so they are the spine here.

THE JOIN TO AGENTCORE IS ON EMAIL, DELIBERATELY, and it is the same join
`app/deps/auth.py:current_principal` already makes. `agentcore_user` has a
`platform_person_id` column that would be the correct key, and it is NOT
backfilled -- joining on it today returns nothing for everyone, which would
render this page as a list of names with every other column blank. Email is
what actually identifies the same human in both systems right now.

Role, department, expiry and created-by are AgentCore's columns and stay
AgentCore's: authentication moved to the control plane, authorisation did not.
This page reads them; it does not own them.
"""
from __future__ import annotations

import csv
import io
from typing import Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import bindparam, text

from app.api.tenancy import _engine, fail
from app.db.session import operator_tx
from app.deps.auth import require_operator

router = APIRouter(prefix="/platform/v1/identities", tags=["identities"])

KNOWN_ROLES = {"root", "super_admin", "department_admin", "developer",
               "business_user", "consumer", "leader_executive"}

# agentcore_user.password is NOT NULL. This is not a hash of anything -- bcrypt
# cannot parse it, so it verifies against no input at all. It exists so the
# column can be satisfied without an operator ever choosing someone's password.
UNUSABLE_PASSWORD = "!"  # noqa: S105 -- deliberately unusable, not a secret

# AgentCore's role vocabulary mapped onto Helix's. The two products do not
# describe the same jobs -- Helix has creator, reviewer and workspace_admin;
# AgentCore has developer, business_user and department_admin -- so only the
# two that genuinely correspond are mapped across.
#
# EVERYTHING ELSE FALLS TO `consumer`, deliberately. Guessing that an AgentCore
# developer should be a Helix creator would grant write access in a product
# nobody asked about. Consumer is read-only: the floor, not a guess.
HELIX_EQUIVALENT = {
    "root": "super_admin",
    "super_admin": "super_admin",
}
DEFAULT_HELIX_ROLE = "consumer"


# One query, two endpoints. The CSV must be the SAME rows the table shows --
# an export that silently applies different filters is worse than no export,
# because it is only wrong for the people who compare them.
_SELECT = """
    -- TWO POPULATIONS, UNIONED -- not a FULL OUTER JOIN.
    --
    -- The obvious shape is a FULL OUTER JOIN between persons and product
    -- accounts, and PostgreSQL refuses it: "FULL JOIN is only supported with
    -- merge-joinable or hash-joinable join conditions". The link here needs an
    -- OR (the foreign key, or an address for rows predating it), and an OR is
    -- neither. So the two populations are built separately and unioned, which
    -- is also easier to read than one join doing two jobs.
    WITH candidate AS (
        -- 1. Everyone the platform knows, with their product account attached
        --    when there is one.
        SELECT p.id                              AS person_id,
               p.id::text                        AS row_key,
               COALESCE(c.email, p.contact_email) AS email,
               p.display_name,
               p.status                          AS person_status,
               c.is_active                       AS credential_active,
               (c.id IS NOT NULL)                AS has_credential,
               c.last_login_at,
               p.created_at,
               GREATEST(p.updated_at, COALESCE(c.updated_at, p.updated_at)) AS updated_at,
               u.username,
               -- THE ROLE COMES FROM THE BINDING WHEN THERE IS NO PRODUCT ROW.
               --
               -- This was `u.role` alone, and `u.role` is AgentCore's column.
               -- Two consequences, both reported:
               --
               --  * A person who has signed up and holds a real `consumer`
               --    BINDING showed a blank role until they opened AgentCore,
               --    because AgentCore mints its row on first sight. The
               --    permission existed; the screen said nothing.
               --  * The HELIX tab printed the AgentCore role, since this is
               --    the only role column in the query. A Helix reviewer
               --    appeared as an AgentCore developer.
               --
               -- `bind.role` is the live binding for the product being
               -- filtered (either product when the tab is Everyone), so the
               -- column now answers the question the tab is asking.
               --
               -- COALESCE order differs by product ON PURPOSE: for agentcore
               -- the product row is the authority an operator edits, so it
               -- wins; for helix there IS no product row and the binding is
               -- the only truth there has ever been.
               -- HELIX HAS NO USER TABLE, so its floor cannot come from a
               -- product row the way AgentCore's does. Anybody the platform
               -- knows can sign into Helix and holds `consumer` there -- no
               -- actions, nothing to consume until somebody places them in an
               -- organisation, which is exactly what an AgentCore row with a
               -- NULL org_id means too. Showing blank made the Helix tab look
               -- empty while the AgentCore tab listed the same people.
               CASE
                    -- THE OPERATOR READS AS `root`, wherever they appear.
                    -- Once signup stopped writing them a product row there was
                    -- nothing left to print, and the person who administers the
                    -- platform showed a blank role in the only tab that lists
                    -- them. It is not a product role, which is exactly why it
                    -- comes from the configured email rather than a table.
                    WHEN lower(COALESCE(c.email, p.contact_email))
                         = lower(CAST(:root_email AS text)) THEN 'root'
                    WHEN CAST(:app AS text) = 'helix'
                         THEN COALESCE(bind.role, 'consumer')
                    -- THE FLOOR ROW DOES NOT OUTRANK A LIVE BINDING. `u.role`
                    -- stays the authority an operator edits — EXCEPT when it
                    -- is 'consumer', which is also what provisioning writes
                    -- on first sight. A person granted department_admin from
                    -- the platform side (the cross-product tick) carried a
                    -- consumer floor row until their next sign-in, and this
                    -- page showed the floor while the binding — the thing the
                    -- platform actually enforces — said admin. A deliberate
                    -- demotion revokes the binding, so the binding remains
                    -- the honest answer here.
                    WHEN u.role = 'consumer' AND bind.role IS NOT NULL
                         THEN bind.role
                    ELSE COALESCE(u.role, bind.role) END AS role,
               -- THE PLATFORM OPERATOR, kept out of the product tabs below.
               --
               -- FROM THE CONFIGURED EMAIL, not from a product row. The first
               -- version of this read `u.role = 'root'` -- and the same change
               -- that stopped signup writing an AgentCore row for the operator
               -- removed the only thing that check had to look at, so root
               -- silently reappeared in the Helix tab. The identity of the
               -- operator is `PLATFORM_ROOT_EMAIL`; anything derived from a
               -- product's tables is a proxy that can vanish.
               --
               -- `u.role = 'root'` is kept as a second signal for an estate
               -- where AgentCore minted the row before this and the env var is
               -- set differently.
               (lower(COALESCE(c.email, p.contact_email)) = lower(CAST(:root_email AS text))
                OR u.role = 'root')              AS is_operator,
               -- The department/workspace comes from the BINDING'S SCOPE when
               -- the product column is empty — a person appointed from the
               -- platform side has no AgentCore row (or only the floor one)
               -- until first sign-in, and their unit is named by the scope
               -- their binding resolves against, not by a column nobody has
               -- written yet.
               COALESCE(u.department_name, bind.unit_name) AS department_name,
               u.is_active                       AS product_active,
               COALESCE(u.creator_email, CAST(u.created_by AS text)) AS created_by,
               u.expires_at, u.country,
               COALESCE(o.name, bind.org_name)   AS organisation,
               COALESCE(o.products, bind.org_products) AS organisation_products,
               u.id                              AS product_user_id,
               COALESCE(u.org_id, mem.org_id, bind.org_id) AS product_org_id,
               COALESCE(c.is_active, u.is_active, true) AS effective_active
          FROM platform_persons p
          LEFT JOIN platform_credentials c ON c.person_id = p.id
          -- THE FOREIGN KEY FIRST, the address only as a fallback. This matched
          -- on `lower(u.email)` alone, which cannot match a NULL email -- and
          -- AgentFabric's create-user flow produces exactly that.
          LEFT JOIN agentcore_user u
                 ON u.deleted_at IS NULL
                AND (u.platform_person_id = p.id
                     OR (u.platform_person_id IS NULL
                         AND u.email IS NOT NULL
                         AND lower(u.email) = lower(COALESCE(c.email, p.contact_email))))
          -- THE ORGANISATION COMES FROM MEMBERSHIP, NOT FROM A COLUMN.
          --
          -- This joined `platform_organizations` on `agentcore_user.org_id`, a
          -- denormalised field that is NULL on 6 of 7 accounts here -- so the
          -- console showed "--" for everyone except the one user who happened
          -- to have it set, while AgentFabric's own admin page showed the
          -- organisation correctly for all of them. Two screens, two answers,
          -- and the console's was the wrong one.
          --
          -- `agentcore_user_organization_membership` is where joining an
          -- organisation is actually recorded. LATERAL because a person can
          -- hold more than one membership and the column can only show one;
          -- the oldest ACTIVE one is the stable choice.
          LEFT JOIN LATERAL (
              SELECT m.org_id
                FROM agentcore_user_organization_membership m
               WHERE m.user_id = u.id AND m.status = 'active'
               ORDER BY m.created_at
               LIMIT 1
          ) mem ON true
          LEFT JOIN platform_organizations o
                 ON o.id = COALESCE(u.org_id, mem.org_id)
          -- THE PLATFORM BINDING, which is the only role a Helix user has and
          -- the only one a freshly-signed-up person has in either product.
          --
          -- Filtered to the tab being viewed so the column answers that tab's
          -- question. Oldest live binding wins, for the same reason the
          -- membership lateral above picks the oldest: the column can show one
          -- and it must be the SAME one on every load.
          LEFT JOIN LATERAL (
              SELECT r.key AS role, po.name AS org_name,
                     po.products AS org_products, pr.org_id,
                     -- The unit the binding scopes to, for the department /
                     -- workspace column when the product row has none.
                     (SELECT ou.name FROM platform_org_units ou
                       WHERE ou.org_id = pr.org_id
                         AND ou.scope_path = b.scope_path) AS unit_name
                FROM platform_principals pr
                JOIN platform_role_bindings b
                  ON b.subject_id = pr.id
                 AND b.revoked_at IS NULL
                 AND (b.valid_to IS NULL OR b.valid_to > now())
                JOIN platform_roles r ON r.id = b.role_id
                LEFT JOIN platform_organizations po ON po.id = pr.org_id
               WHERE pr.person_id = p.id
                 AND (CAST(:app AS text) IS NULL OR r.app = CAST(:app AS text))
               -- The MEANINGFUL binding first: the org-membership floor
               -- (`consumer`) is real but says the least, and when a person
               -- also holds an admin binding the column can only show one.
               -- Oldest within that, so the answer is stable across loads.
               ORDER BY (r.key = 'consumer'), b.valid_from, r.app
               LIMIT 1
          ) bind ON true
         WHERE p.purged_at IS NULL

        UNION ALL

        -- 2. Product accounts no person row claims. Without this branch the
        --    person table is the entire universe, and an account created in
        --    AgentFabric is invisible to root on a page whose subtitle is
        --    "Everyone the platform knows, across both products".
        SELECT NULL::uuid                        AS person_id,
               'agentcore:' || u.id::text        AS row_key,
               COALESCE(u.email, u.username)     AS email,
               u.display_name,
               NULL::text                        AS person_status,
               NULL::boolean                     AS credential_active,
               false                             AS has_credential,
               u.last_login_at,
               u.create_at                       AS created_at,
               u.updated_at,
               u.username,
               -- No person row here, so no binding to read: an account that
               -- exists only in AgentFabric has exactly one role and this is
               -- it. Named `role` so the UNION columns still line up.
               u.role,
               -- A product-only account has no platform person, so it cannot
               -- be the platform operator by email. Its own role is the only
               -- signal available and the only one that applies.
               (u.role = 'root')                 AS is_operator,
               u.department_name,
               u.is_active                       AS product_active,
               COALESCE(u.creator_email, CAST(u.created_by AS text)) AS created_by,
               u.expires_at, u.country,
               o.name                            AS organisation,
               o.products                        AS organisation_products,
               u.id                              AS product_user_id,
               COALESCE(u.org_id, mem.org_id)    AS product_org_id,
               COALESCE(u.is_active, true)       AS effective_active
          FROM agentcore_user u
          -- THE ORGANISATION COMES FROM MEMBERSHIP, NOT FROM A COLUMN.
          --
          -- This joined `platform_organizations` on `agentcore_user.org_id`, a
          -- denormalised field that is NULL on 6 of 7 accounts here -- so the
          -- console showed "--" for everyone except the one user who happened
          -- to have it set, while AgentFabric's own admin page showed the
          -- organisation correctly for all of them. Two screens, two answers,
          -- and the console's was the wrong one.
          --
          -- `agentcore_user_organization_membership` is where joining an
          -- organisation is actually recorded. LATERAL because a person can
          -- hold more than one membership and the column can only show one;
          -- the oldest ACTIVE one is the stable choice.
          LEFT JOIN LATERAL (
              SELECT m.org_id
                FROM agentcore_user_organization_membership m
               WHERE m.user_id = u.id AND m.status = 'active'
               ORDER BY m.created_at
               LIMIT 1
          ) mem ON true
          LEFT JOIN platform_organizations o
                 ON o.id = COALESCE(u.org_id, mem.org_id)
         WHERE u.deleted_at IS NULL
           AND NOT EXISTS (
                 SELECT 1
                   FROM platform_persons p2
                   LEFT JOIN platform_credentials c2 ON c2.person_id = p2.id
                  WHERE p2.purged_at IS NULL
                    AND (u.platform_person_id = p2.id
                         OR (u.platform_person_id IS NULL
                             AND u.email IS NOT NULL
                             AND lower(u.email) = lower(COALESCE(c2.email, p2.contact_email)))))
    )
    -- `product_user_id` and `has_credential` are carried through for the
    -- Dashboard, which counts from THIS query rather than keeping a copy of it.
    -- `response_model=list[IdentityRow]` drops them from the API response.
    SELECT person_id, row_key, email, display_name, person_status,
           credential_active, has_credential, last_login_at, created_at,
           updated_at, username, role, is_operator, department_name, product_active,
           created_by, expires_at, country, organisation, organisation_products,
           product_user_id
      FROM candidate
     -- A row with no address on any record cannot be searched for, invited or
     -- matched to a product account; listing it produces a blank line that
     -- looks like a broken query.
     WHERE email IS NOT NULL
       AND (CAST(:q AS text) IS NULL
            OR lower(COALESCE(email, '')) LIKE CAST(:q AS text) ESCAPE '\'
            OR lower(COALESCE(display_name, '')) LIKE CAST(:q AS text) ESCAPE '\'
            OR lower(COALESCE(username, '')) LIKE CAST(:q AS text) ESCAPE '\')
       AND (CAST(:app AS text) IS NULL
            OR (CAST(:app AS text) = 'agentcore'
                -- EITHER a product row, OR an agentcore ROLE.
                --
                -- This required the product row alone, which AgentCore mints
                -- on first sign-in. Somebody who had signed up and already
                -- held an 'agentcore/consumer' binding was absent from this
                -- tab while appearing on the Helix one -- the same person,
                -- two answers, and the asymmetry was an artefact of which
                -- product happens to keep a user table.
                AND (product_user_id IS NOT NULL OR role IS NOT NULL)
                -- NOT THE PLATFORM OPERATOR. `root` administers the platform;
                -- it is not somebody's AgentCore account, and listing it here
                -- puts an identity nobody provisioned in a product's user
                -- list. It still appears under Everyone, which is the view
                -- that answers "who does the platform know".
                AND NOT COALESCE(is_operator, false))
            OR (CAST(:app AS text) = 'helix'
                -- A HELIX USER IS SOMEBODY WHO HOLDS A HELIX ROLE.
                --
                -- This asked whether their ORGANISATION carried the helix
                -- product, which is a different question: it listed everyone
                -- in a helix-enabled org, including people holding nothing
                -- there, and listed nobody at all before an org existed.
                -- `role` here is the helix binding (see the CASE above), so
                -- this is now the precise question. The org predicate is kept
                -- as a fallback so an operator who has enabled the product but
                -- not yet granted anyone still sees who is in the org.
                -- EVERY PERSON THE PLATFORM KNOWS, at the consumer floor.
                --
                -- This asked for a helix BINDING, so the tab was empty on any
                -- deployment with no organisation yet -- while the AgentCore
                -- tab listed the same people, because AgentCore keeps a user
                -- row and Helix does not. That asymmetry was an artefact of
                -- storage, not of access: since `/me` answers for a person
                -- holding no binding, anybody who has signed up can enter
                -- Helix at the floor exactly as they can enter AgentCore.
                --
                -- A product-only AgentCore account (person_id IS NULL) is NOT
                -- included: it is not a person the platform knows, so it
                -- cannot sign into Helix at all.
                AND person_id IS NOT NULL
                AND NOT COALESCE(is_operator, false)))
       AND (CAST(:role AS text) IS NULL OR role = CAST(:role AS text))
       AND (CAST(:org AS text) IS NULL OR CAST(product_org_id AS text) = CAST(:org AS text))
       AND (CAST(:active AS boolean) IS NULL
            OR effective_active = CAST(:active AS boolean))
     ORDER BY lower(COALESCE(email, '')), created_at
"""


class IdentityRow(BaseModel):
    #: NULL for an account that exists only in a product. Kept truthful rather
    #: than filled in with the product id, because anything that resolves a
    #: person by this value must fail loudly rather than look one up by an id
    #: from another table's id space. Use `row_key` to identify a ROW.
    person_id: Any = None
    row_key: str
    email: str | None = None
    display_name: str | None = None
    person_status: str | None = None
    credential_active: bool | None = None
    last_login_at: Any = None
    created_at: Any = None
    updated_at: Any = None
    username: str | None = None
    #: The EFFECTIVE role. For the configured platform operator this is `root`,
    #: decided by the control plane alone — no request to any product is needed
    #: and none is made.
    role: str | None = None
    #: What the product's own row says, unmodified. Kept so a screen that wants
    #: "what does AgentCore think" can still ask, and so the override above is
    #: visible rather than silent.
    product_role: str | None = None
    department_name: str | None = None
    product_active: bool | None = None
    created_by: str | None = None
    expires_at: Any = None
    country: str | None = None
    organisation: str | None = None
    organisation_products: list[str] | None = None
    is_platform_operator: bool = False


def _root_email() -> str:
    """The configured platform operator, or "" when none is set.

    Returned as a STRING rather than None so the SQL comparison stays a plain
    `lower(email) = lower(:root_email)`. With no operator configured this is
    the empty string, which matches no address -- a NULL would make the whole
    comparison NULL and behave the same, but only by accident.
    """
    from app.api.auth import configured_root_email

    return configured_root_email() or ""


def listed(sql: str | None = None):
    """`_SELECT`, or a query wrapping it, with `root_email` ALREADY BOUND.

    WHY THIS EXISTS RATHER THAN A PARAMETER EVERY CALLER PASSES. `root_email`
    was added to `_SELECT` and three places execute that SQL -- two here and
    one in `overview.py`. Adding the parameter to the two in this file left
    `/platform/v1/overview` raising

        InvalidRequestError: A value is required for bind parameter 'root_email'

    on every request: a 500 on the console's landing page, from a query that
    had not otherwise changed. A shared SQL string with a required parameter is
    a trap for whoever adds the fourth caller.

    Pre-binding removes the trap. `bindparam(..., value=...)` supplies a
    default, so a caller that passes nothing still executes, and one that passes
    its own value still overrides it. The next person to wrap `_SELECT` cannot
    get this wrong.
    """
    return text(sql or _SELECT).bindparams(
        bindparam("root_email", value=_root_email())
    )


async def _rows(request: Request, q: str | None, role: str | None,
                org_id: str | None, active: bool | None,
                app: str | None = None) -> list[dict[str, Any]]:
    # The wildcards are added HERE, and the caller's own LIKE metacharacters
    # are escaped BEFORE they are added.
    #
    # Wrapping the term was never the whole job: `%` and `_` are wildcards in
    # LIKE, so a search box that passes them through means typing `%` matches
    # every person on the platform and `a_b` matches `axb`. tests/test_users.py
    # asserts both, and caught this exact omission here -- the first version of
    # this function added the wildcards and carried a comment claiming the
    # problem was handled.
    #
    # The backslash is escaped FIRST. Doing it after would double-escape the
    # backslashes this function itself introduces.
    needle = None
    if q and q.strip():
        term = (q.strip().lower()
                .replace("\\", r"\\")
                .replace("%", r"\%")
                .replace("_", r"\_"))
        needle = f"%{term}%"
    async with operator_tx(_engine(request)) as conn:
        result = await conn.execute(listed(), {
            "q": needle, "role": role, "org": org_id, "active": active,
            "app": app})
        rows = [dict(r) for r in result.mappings().all()]

    # PLATFORM_ROOT_EMAIL is an operator with no agentcore_user row and
    # therefore no role, so without this flag the one account that can
    # administer the platform renders as the blankest line in the table.
    #
    # It calls the SAME function require_operator does, rather than comparing
    # the environment variable here. Two independent readings of "who is the
    # operator" is how a page ends up confidently showing something enforcement
    # disagrees with.
    from app.deps.auth import _is_root_email

    for row in rows:
        row["is_platform_operator"] = (
            _is_root_email(row["email"])
            or str(row.get("role") or "").strip().lower() == "root")

        # AND THE ROLE COLUMN FOLLOWS IT.
        #
        # `role` is `agentcore_user.role` -- a PRODUCT-LOCAL PROJECTION, and one
        # that is only written when a request actually reaches AgentFabric.
        # `resolve_local_user` re-asserts root there on every request, so the
        # row is correct the moment the owner opens Agent Builder and stale
        # until then.
        #
        # That made the console answer "what role is the platform owner?"
        # differently depending on which page they had last visited: `consumer`
        # before they opened Agent Builder, `root` afterwards. Observed
        # 2026-08-13 -- the configured PLATFORM_ROOT_EMAIL rendered as
        # `consumer` in User Management while the operator chip beside the name
        # said otherwise, which is the console disagreeing with itself.
        #
        # The platform operator IS root: that is what `_is_root_email` means and
        # what `require_operator` enforces. So the authority answers, not the
        # projection. Deliberately NOT fixed by having the control plane write
        # `agentcore_user.role` -- that is the cross-product write removed in
        # DEFECT-2, and it would break this endpoint on a database carrying no
        # agentcore_ tables at all.
        #
        # The stored product role is still returned, as `product_role`, so a
        # screen that genuinely wants "what does AgentCore think" can have it.
        row["product_role"] = row.get("role")
        if row["is_platform_operator"]:
            row["role"] = "root"
    return rows


@router.get("", response_model=list[IdentityRow])
async def list_identities(request: Request, q: str | None = None,
                          role: str | None = None, org_id: str | None = None,
                          active: bool | None = None, app: str | None = None,
                          operator: dict = Depends(require_operator)) -> Any:
    return await _rows(request, q, role, org_id, active, app)


@router.get("/roles")
async def known_roles(request: Request, app: str | None = None,
                      operator: dict = Depends(require_operator)) -> Any:
    """The roles actually in use, for the filter dropdown.

    Read from the data rather than from a constant: `platform_roles` holds 11
    role definitions across both products, but the filter is only useful for
    roles some person actually holds, and a dropdown of eleven options that
    match nothing is a worse control than four that do.
    """
    # COUNTED FROM THE ROWS THE TABLE WILL SHOW, not from agentcore_user.
    #
    # This used to `SELECT role, COUNT(*) FROM agentcore_user GROUP BY role`,
    # which is a different population from the list beside it. The two
    # disagreed in the most confusing way available: the dropdown offered
    # "department_admin (1)" and choosing it produced "No agentcore user
    # matches those filters", because the count could see a row the list could
    # not reach. A filter that counts something it cannot then show is worse
    # than no count -- it sends somebody looking for a bug in the filter.
    #
    # Wrapping _SELECT keeps them the same population by construction rather
    # than by two queries being maintained in step.
    async with operator_tx(_engine(request)) as conn:
        rows = (await conn.execute(
            listed(f"""
                SELECT role, COUNT(*) AS people
                  FROM ({_SELECT}) AS listed
                 WHERE role IS NOT NULL
                 GROUP BY role ORDER BY role
            """),
            {"q": None, "role": None, "org": None, "active": None,
             "app": app})).mappings().all()
    return [dict(r) for r in rows]


@router.get("/export-csv")
async def export_csv(request: Request, q: str | None = None,
                     role: str | None = None, org_id: str | None = None,
                     active: bool | None = None, app: str | None = None,
                     operator: dict = Depends(require_operator)) -> Any:
    """The same rows, as a file. Mirrors agentcore/api/users.py:export-csv.

    Ten columns in AgentCore's order, so a spreadsheet built against the
    existing export keeps working when it is pointed here.

    csv.writer, not string joining: a display name containing a comma -- or a
    quote, or a newline -- is ordinary data and turns hand-built CSV into rows
    that silently shift by one column.
    """
    rows = await _rows(request, q, role, org_id, active, app)

    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(["Username", "Email", "Organization", "Department", "Role",
                     "Active", "Created By", "Created At", "Updated At",
                     "Expires At"])
    for r in rows:
        active_flag = r["credential_active"]
        if active_flag is None:
            active_flag = r["product_active"]
        writer.writerow([
            r["username"] or "",
            r["email"] or "",
            r["organisation"] or "",
            r["department_name"] or "",
            r["role"] or "",
            "Yes" if active_flag else "No",
            r["created_by"] or "",
            _iso(r["created_at"]),
            _iso(r["updated_at"]),
            _iso(r["expires_at"]),
        ])

    return StreamingResponse(
        iter([out.getvalue()]), media_type="text/csv",
        headers={"Content-Disposition": "attachment; filename=users_export.csv"})


def _iso(value: Any) -> str:
    return "" if value is None else str(value)


# ---------------------------------------------------------------------------
# Creating a user, and its organisation if that does not exist yet
# ---------------------------------------------------------------------------
class NewUserIn(BaseModel):
    username: str = Field(min_length=3, max_length=256)
    #: OPTIONAL, BECAUSE AN OPERATOR MAY NOT KNOW IT. Inviting somebody by
    #: address is a legitimate thing to do, and demanding a spelling of their
    #: name to do it would invite a placeholder that nobody ever corrects.
    #: Absent, `display_name` stays NULL -- see the insert below for why that
    #: is better than the address standing in for it.
    first_name: str | None = Field(default=None, max_length=128)
    last_name: str | None = Field(default=None, max_length=128)
    role: str = "super_admin"
    is_active: bool = True
    expires_at: Any = None
    organisation_name: str = Field(min_length=1, max_length=256)
    organisation_description: str | None = None
    # Only consulted when the organisation is CREATED here. Joining an
    # existing one must never silently re-scope it to another product.
    organisation_products: list[str] = ["agentcore"]


@router.post("", status_code=201)
async def create_user(body: NewUserIn, request: Request,
                      operator: dict = Depends(require_operator)) -> Any:
    """Create a person, their product account, and the organisation if needed.

    THIS MIRRORS AGENTCORE'S "NEW USER" DIALOG, which creates the organisation
    from the same form when the name is one it has not seen. That is why
    organisation_name is required and not an id: the operator setting up a
    deployment does not have an org to pick from yet, and making them create
    one first is the step that makes a console feel like a database.

    NO PASSWORD IS SET, deliberately. `agentcore_user.password` is NOT NULL, so
    an unusable placeholder goes in -- not a hash of anything, and it cannot
    verify against any input because bcrypt will not parse it. The person gets
    in through signup, which ADOPTS an existing account by email, or through
    SSO. An operator typing a colleague's initial password into a form is how
    shared credentials start.

    THREE ROWS, ONE TRANSACTION: the organisation, the platform person (so they
    appear in this list at all), and the AgentCore account that carries role,
    department and expiry. A partial run would leave a person with no role, who
    can sign in and do nothing, and no error anywhere saying why.
    """
    from app.api.tenancy import org_slug_from_name

    username = body.username.strip().lower()
    first = (body.first_name or "").strip() or None
    last = (body.last_name or "").strip() or None
    # NULL, NOT THE EMAIL, when neither part was given. See the person insert.
    full_name = " ".join(x for x in (first, last) if x) or None
    if body.role not in KNOWN_ROLES:
        raise fail(400, "invalid_request", "unknown_role",
                   f"'{body.role}' is not one of: {', '.join(sorted(KNOWN_ROLES))}.")

    async with operator_tx(_engine(request)) as conn:
        # AN EXISTING ACCOUNT IS UPDATED, NOT REFUSED. Someone who signed up
        # for themselves arrives as `consumer`; the operator granting them a
        # real role is the whole point of this form, and answering 409 would
        # make the console useless for exactly the people who need a role.
        # The operator's choice wins -- role, organisation, active and expiry
        # are all reasserted.
        existing = (await conn.execute(text(
            "SELECT id, role FROM agentcore_user WHERE lower(email) = :e "
            "   AND deleted_at IS NULL"), {"e": username})).mappings().first()

        # --- the organisation, created only if its scope label is new -------
        label = org_slug_from_name(body.organisation_name)
        orgs = (await conn.execute(text(
            "SELECT id, name FROM platform_organizations"))).mappings().all()
        match = next((o for o in orgs if org_slug_from_name(o["name"]) == label),
                     None)
        if match is not None:
            org_id, org_created = match["id"], False
        else:
            org_id = (await conn.execute(text("""
                INSERT INTO platform_organizations
                       (name, description, tier, status, products, created_by)
                VALUES (:name, :descr, 'standard', 'active',
                        CAST(:products AS text[]), CAST(:actor AS uuid))
                RETURNING id
            """), {"name": body.organisation_name.strip(),
                   "descr": body.organisation_description,
                   "products": [p for p in dict.fromkeys(body.organisation_products)
                                if p in ("agentcore", "helix")] or ["agentcore"],
                   "actor": operator.get("person_id")})).scalar()
            org_created = True

        # --- the platform person: without this they are invisible here ------
        # primary_idp_subject is NOT NULL and is meant to be the IdP's
        # immutable oid, which an operator-created account does not have yet.
        # The email is used as a placeholder and is REPLACED on first SSO
        # sign-in; it is prefixed so it can never collide with a real oid.
        # FIND THE HUMAN BEFORE CREATING ONE, with the same lookup
        # app/api/auth.py:signup uses. The two paths write DIFFERENT subjects
        # -- signup stores the bare email, this stored 'local:<email>' -- so an
        # ON CONFLICT on primary_idp_subject never matched, and a person who
        # had already signed up got a SECOND platform_persons row when an
        # operator added them. One human, two identities, two rows on this very
        # page. Order of arrival must not decide that.
        # THREE PLACEHOLDERS FOR THE SAME VALUE, deliberately. contact_email is
        # CITEXT and primary_idp_subject is TEXT; binding one parameter to both
        # makes Postgres refuse the statement outright --
        # `AmbiguousParameter: inconsistent types deduced for parameter $1,
        # text versus citext` -- and a CAST does not resolve it. This repo has
        # been bitten by it once before.
        person_id = (await conn.execute(text("""
            SELECT id FROM platform_persons
             WHERE contact_email = :email_ci
                OR primary_idp_subject = :subject
                OR primary_idp_subject = :local
        """), {"email_ci": username, "subject": username,
               "local": f"local:{username}"})).scalar()

        if person_id is None:
            # primary_idp_subject is NOT NULL and is meant to be the IdP's
            # immutable oid, which an operator-created account does not have
            # yet. The email stands in -- the SAME placeholder signup uses, so
            # whichever path runs second finds the row the first one wrote.
            # `display_name` IS THE NAME OR IT IS NOTHING. It used to be set to
            # the email address, which is not a name: the users list then showed
            # the same address twice -- once as who they are and once as how to
            # reach them -- and the console's identities table, which refuses to
            # print an address as a name, rendered an empty cell instead. Both
            # read as a broken page rather than as missing data.
            #
            # NULL says "not set", which every screen already knows how to
            # render, and it leaves the field free for the person to fill in
            # rather than holding a value nobody chose.
            person_id = (await conn.execute(text("""
                INSERT INTO platform_persons
                       (primary_idp_subject, display_name, contact_email,
                        first_name, last_name, status)
                VALUES (:subject, :name, :email_ci, :first, :last, 'active')
                RETURNING id
            """), {"subject": username, "email_ci": username,
                   "name": full_name, "first": first,
                   "last": last})).scalar()

        # created_by is a foreign key to agentcore_user.id -- NOT to a platform
        # person. The operator authenticating as PLATFORM_ROOT_EMAIL has no
        # agentcore_user row at all, so resolving by email and falling back to
        # NULL is the difference between this working and every creation by the
        # root operator failing on a foreign key. creator_email still records
        # who did it, which is the part an audit actually reads.
        actor_id = (await conn.execute(text(
            "SELECT id FROM agentcore_user WHERE lower(email) = :e "
            "   AND deleted_at IS NULL"),
            {"e": (operator.get("email") or "").lower()})).scalar()

        if existing is not None:
            await conn.execute(text("""
                UPDATE agentcore_user
                   SET role = :role, org_id = :org, is_active = :active,
                       is_superuser = :superuser,
                       expires_at = CAST(:expires AS timestamptz),
                       platform_person_id = COALESCE(platform_person_id, :person),
                       updated_at = now()
                 WHERE id = :id
            """), {"role": body.role, "org": org_id, "active": body.is_active,
                   "superuser": body.role in ("root", "super_admin"),
                   "expires": body.expires_at or None, "person": person_id,
                   "id": existing["id"]})
            await _mirror_org_for_agentcore(
                conn, org_id=org_id, role=body.role, ac_user_id=existing["id"])

            helix_role = await _ensure_helix_binding(
                conn, org_id=org_id, person_id=person_id, email=username,
                agentcore_role=body.role, actor=operator.get("person_id"),
                display_name=full_name)
            return {"username": username, "role": body.role,
                    "organisation_id": str(org_id),
                    "organisation_created": org_created,
                    "person_id": str(person_id),
                    "updated": True, "previous_role": existing["role"],
                    "helix_role": helix_role}

        ac_user_id = (await conn.execute(text("""
            INSERT INTO agentcore_user
                   (id, username, email, password, role, org_id, is_active,
                    is_superuser, expires_at, created_by, creator_email,
                    platform_person_id, create_at, updated_at)
            VALUES (gen_random_uuid(), :username, :email, :password, :role,
                    :org, :active, :superuser, CAST(:expires AS timestamptz),
                    CAST(:actor AS uuid), :actor_email, :person,
                    now(), now())
            RETURNING id
        """), {"username": username, "email": username,
               "password": UNUSABLE_PASSWORD, "role": body.role,
               "org": org_id, "active": body.is_active,
               "superuser": body.role in ("root", "super_admin"),
               "expires": body.expires_at or None,
               "actor": actor_id,
               "actor_email": operator.get("email"),
               "person": person_id})).scalar()

        await _mirror_org_for_agentcore(
            conn, org_id=org_id, role=body.role, ac_user_id=ac_user_id)

        helix_role = await _ensure_helix_binding(
            conn, org_id=org_id, person_id=person_id, email=username,
            agentcore_role=body.role, actor=operator.get("person_id"),
            display_name=full_name)

    return {"username": username, "role": body.role,
            "organisation_id": str(org_id),
            "organisation_created": org_created,
            "person_id": str(person_id), "updated": False,
            "previous_role": None, "helix_role": helix_role}


async def _mirror_org_for_agentcore(conn, *, org_id, role, ac_user_id) -> None:
    """Let AgentCore resolve the org it was told about.

    AGENTCORE DOES NOT READ `agentcore_user.org_id`. Its whoami resolves the
    organisation through a membership join -- so a console that set only the
    column produced "pwc" here and "N/A" there, for the same person.

    THERE IS NO ORGANISATION LEFT TO MIRROR. This used to insert a copy of the
    organisation into `agentcore_organization` with the platform's own id, so
    that the two tables never had to be mapped to each other. That table is
    gone: AgentCore maps `platform_organizations` directly, and `org_id` here
    already names the row it will read. The consolidation this function's
    comment anticipated has happened, and what it leaves behind is the
    membership -- which is AgentCore's, and still has to be written.
    """
    # `agentcore_role` WAS DROPPED. AgentCore no longer keeps its own role
    # registry: `platform_roles` holds both products' roles, discriminated by
    # `app`, and every membership's `role_id` now points there.
    #
    # `app = 'agentcore'` IS NOT OPTIONAL. `super_admin` and `consumer` exist
    # under BOTH products, so a match on key alone returns whichever row sorts
    # first -- and this value is WRITTEN into
    # `agentcore_user_organization_membership.role_id`, so a wrong match is not
    # a wrong screen, it is a wrong row that outlives the request.
    role_id = (await conn.execute(text(
        "SELECT id FROM platform_roles WHERE key = :r AND app = 'agentcore'"),
        {"r": role})).scalar()
    if role_id is None:                    # a role AgentCore does not define
        return

    # 'active' rather than 'invited': the operator placing somebody in an
    # organisation IS the acceptance. Leaving it 'invited' would satisfy the
    # NOT NULL and still read as N/A, because AgentCore only counts
    # accepted/active memberships.
    await conn.execute(text("""
        INSERT INTO agentcore_user_organization_membership
               (id, user_id, org_id, status, role_id, accepted_at,
                created_at, updated_at)
        SELECT gen_random_uuid(), :uid, :oid, 'active', :role, now(),
               now(), now()
         WHERE NOT EXISTS (
            SELECT 1 FROM agentcore_user_organization_membership
             WHERE user_id = :uid AND org_id = :oid)
    """), {"uid": ac_user_id, "oid": org_id, "role": role_id})


async def _ensure_helix_binding(conn, *, org_id, person_id, email,
                                agentcore_role, actor,
                                display_name=None) -> str | None:
    """Bind the person to a Helix role at the organisation root.

    ONLY WHEN THE ORGANISATION IS IN HELIX. Binding somebody into a product the
    organisation was never set up for would make the Helix user list answer for
    people who have no business in it.

    A BINDING NEEDS A PRINCIPAL, and a principal is org-scoped -- the same human
    working for two customers is one person with two principals. So the
    principal is created here if it is missing; `platform_persons` is the
    cross-org record and already exists by this point.

    The scope is the ORGANISATION ROOT, not a workspace. An operator granting
    someone a role from this form is saying "they work here", and picking a
    workspace on their behalf would invent a narrower fact than they stated.
    """
    products = (await conn.execute(text(
        "SELECT products, name FROM platform_organizations WHERE id = :o"),
        {"o": org_id})).mappings().first()
    if not products or "helix" not in (products["products"] or []):
        return None

    role = HELIX_EQUIVALENT.get(agentcore_role, DEFAULT_HELIX_ROLE)
    role_id = (await conn.execute(text(
        "SELECT id FROM platform_roles WHERE app = 'helix' AND key = :k"),
        {"k": role})).scalar()
    if role_id is None:                      # a role the seed never defined
        return None

    principal_id = (await conn.execute(text("""
        SELECT id FROM platform_principals
         WHERE org_id = :o AND type = 'human' AND email = :email_ci
    """), {"o": org_id, "email_ci": email})).scalar()
    if principal_id is None:
        principal_id = (await conn.execute(text("""
            INSERT INTO platform_principals
                   (org_id, type, email, display_name, person_id)
            VALUES (:o, 'human', :email_ci, :name, :pid)
            RETURNING id
        """), {"o": org_id, "email_ci": email, "name": display_name,
               "pid": person_id})).scalar()

    from app.api.tenancy import org_slug_from_name
    scope_path = f"org.{org_slug_from_name(products['name'])}"

    # scope_id is NULL only when scope_type is 'org' -- the
    # rb_scoped_kinds_name_a_scope constraint. This is an org-root binding, so
    # NULL is the correct value rather than an omission.
    await conn.execute(text("""
        INSERT INTO platform_role_bindings
               (org_id, kind, subject_type, subject_id, role_id,
                scope_type, scope_id, scope_path, granted_by, grant_reason,
                source)
        SELECT :o, 'binding', 'user', :subject, :role,
               'org', NULL, CAST(:scope AS ltree), CAST(:by AS uuid),
               'granted with the account from the operator console', 'manual'
         WHERE NOT EXISTS (
            SELECT 1 FROM platform_role_bindings
             WHERE org_id = :o AND subject_id = :subject AND role_id = :role
               AND revoked_at IS NULL)
    """), {"o": org_id, "subject": principal_id, "role": role_id,
           "scope": scope_path, "by": actor})
    return role
