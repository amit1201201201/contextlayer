"""/platform/v1/overview — what exists, and whether it is working.

ONE ENDPOINT, ONE ROUND TRIP. The dashboard shows a dozen numbers drawn from
seven tables; fetching them as seven calls would make the first paint depend on
the slowest of them and turn one stale panel into a page that is half wrong.

EVERY NUMBER IS COUNTED, NOT ESTIMATED. No sampling, no reltuples, no cached
rollup — the tables are small and an operator reading "119 organisations" has
to be able to open the list and count 119. The moment a dashboard number and
its page disagree, both stop being believed.

WHICH TABLES THIS MAY READ DIRECTLY. Only ones without `org_id`:
platform_organizations, platform_persons, platform_credentials, the RBAC
catalogues, platform_packages, platform_releases and agentcore_user. Everything
carrying an org_id is RLS-protected and unreadable through `operator_tx`, which
sets no tenant context — see app/db/session.py.

The org-scoped totals (departments and workspaces, live role bindings, open
approvals, live sessions) therefore come from `platform_count_scoped()`, a
SECURITY DEFINER function added in 0011. Querying those tables from here
instead would not error: it would return 0 in production and the true number on
a developer's superuser DSN, which is a discrepancy nothing reports.
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Request
from sqlalchemy import text

from app.api.tenancy import _engine
from app.db.session import operator_tx
from app.deps.auth import require_operator

router = APIRouter(prefix="/platform/v1/overview", tags=["overview"])

APPS = ("agentcore", "helix", "platform")


@router.get("")
async def overview(request: Request,
                   operator: dict = Depends(require_operator)) -> Any:
    async with operator_tx(_engine(request)) as conn:
        orgs = (await conn.execute(text("""
            SELECT COUNT(*) AS total,
                   COUNT(*) FILTER (WHERE 'agentcore' = ANY(products)) AS agentcore,
                   COUNT(*) FILTER (WHERE 'helix' = ANY(products))     AS helix,
                   COUNT(*) FILTER (WHERE array_length(products,1) > 1) AS both,
                   COUNT(*) FILTER (WHERE status <> 'active')          AS not_active
              FROM platform_organizations
        """))).mappings().one()

        # THE SAME QUERY THE USERS PAGE RUNS, not a copy of it.
        #
        # This was a hand-copied duplicate of that page's spine, carrying a
        # comment promising "the two cannot disagree". They disagreed the moment
        # one was fixed and the other was not: the Users page learned to show
        # accounts that exist only in a product, and this went on counting
        # `platform_persons` alone. tests/test_users.py compares the two figures
        # and caught it, which is the only reason it is not still wrong.
        #
        # Importing the statement means the populations are identical by
        # construction. A filter added to one is a filter added to both.
        # `listed()` rather than `text(...)`: the shared SELECT carries a
        # required `root_email` bind, and this file forgetting it was a 500
        # on the console's landing page.
        from app.api.users import _SELECT as _USERS_SELECT, listed

        people = (await conn.execute(
            listed(f"""
                SELECT COUNT(*) AS total,
                       COUNT(*) FILTER (WHERE product_user_id IS NOT NULL) AS with_account,
                       COUNT(*) FILTER (WHERE has_credential)              AS with_credential
                  FROM ({_USERS_SELECT}) AS listed
            """),
            {"q": None, "role": None, "org": None, "active": None,
             "app": None})).mappings().one()

        operators = (await conn.execute(text(
            "SELECT COUNT(*) FROM agentcore_user "
            " WHERE role = 'root' AND deleted_at IS NULL"))).scalar()

        access = (await conn.execute(text("""
            SELECT r.app,
                   COUNT(DISTINCT r.id)        AS roles,
                   COUNT(ra.action_key)        AS grants
              FROM platform_roles r
              LEFT JOIN platform_role_actions ra ON ra.role_id = r.id
             GROUP BY r.app
        """))).mappings().all()
        actions = (await conn.execute(text("""
            SELECT plane, COUNT(*) AS actions
              FROM platform_action_catalogue
             WHERE deprecated_at IS NULL
             GROUP BY plane
        """))).mappings().all()

        packages = (await conn.execute(text("""
            SELECT app,
                   COUNT(*)                          AS total,
                   COUNT(DISTINCT service_name)      AS services,
                   MAX(reported_at)                  AS last_reported
              FROM platform_packages
             GROUP BY app
        """))).mappings().all()

        releases = (await conn.execute(text("""
            SELECT app,
                   COUNT(*) AS total,
                   MAX(version) FILTER (WHERE end_date = DATE '9999-12-31')
                        AS current_version
              FROM platform_releases
             GROUP BY app
        """))).mappings().all()

        revision = (await conn.execute(text(
            "SELECT version_num FROM alembic_version_platform"))).scalar()

        # THE ORG-SCOPED TABLES, THROUGH A SECURITY DEFINER COUNTER. They are
        # FORCE RLS on org_id and operator_tx sets no tenant context, so
        # counting them directly returns 0 in production and the true number on
        # a developer's superuser DSN -- a discrepancy nothing would report.
        # 0011_scoped_counts explains why the function is safe: counts only, no
        # arguments, execute granted to the app roles rather than PUBLIC.
        scoped = (await conn.execute(
            text("SELECT * FROM platform_count_scoped()"))).mappings().one()

    by_app = {a: {"roles": 0, "grants": 0, "actions": 0, "packages": 0,
                  "services": 0, "last_reported": None, "releases": 0,
                  "current_version": None}
              for a in APPS}
    for row in access:
        if row["app"] in by_app:
            by_app[row["app"]].update(roles=row["roles"], grants=row["grants"])
    for row in actions:
        if row["plane"] in by_app:
            by_app[row["plane"]]["actions"] = row["actions"]
    for row in packages:
        if row["app"] in by_app:
            by_app[row["app"]].update(packages=row["total"],
                                      services=row["services"],
                                      last_reported=row["last_reported"])
    for row in releases:
        if row["app"] in by_app:
            by_app[row["app"]].update(releases=row["total"],
                                      current_version=row["current_version"])

    return {
        "scoped": dict(scoped),
        "organisations": dict(orgs),
        "people": {**dict(people), "operators": operators},
        "by_app": by_app,
        "health": {
            "revision": revision,
            # Named rather than counted. "5 capabilities degrade" is a number
            # nobody can act on; the list is what tells an operator what stops.
            "degrades_when_impaired": [
                "control-plane writes", "RS256 token issue and refresh",
                "approval transitions", "secret decryption",
            ],
        },
    }
