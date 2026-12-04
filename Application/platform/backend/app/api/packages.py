"""/platform/v1/packages — what each service actually has installed.

THE REPORT ENDPOINT IS THE POINT OF THIS MODULE.

Before it, `sync_packages_to_db()` ran inside AgentCore's boot and INSERTED
STRAIGHT INTO a shared table. Every service wrote into a table it did not own,
and there was no contract at all -- I checked all ten routes in
`agentcore/api/packages.py` and every one is about package REQUESTS, not about
reporting an inventory. Helix would have added five more writers to the same
table.

Now a service declares what it has and the control plane owns the record. That
also makes the page answerable for both products from one query, which is the
whole reason any of this moved.

WHO MAY REPORT. Not `require_operator`: a service booting is not a human
operator, and requiring an operator token would mean either shipping one to
every service or leaving the inventory permanently stale. It authenticates with
the shared service key, the same mechanism region-gateway already uses to reach
AgentCore. That key is coarse -- it is the SERVICE_KEY_SCOPED problem, recorded
in the handover -- and this endpoint deliberately does not widen it: a reporter
can write package rows for the app it names and nothing else.
"""
from __future__ import annotations

import os
from typing import Any, Literal

from fastapi import APIRouter, Depends, Header, Request, status
from pydantic import BaseModel, Field
from sqlalchemy import text

from app.api.tenancy import _engine, fail
from app.db.session import operator_tx
from app.deps.auth import check_service_key, require_operator

router = APIRouter(prefix="/platform/v1/packages", tags=["packages"])

#: The control plane and the frontend report under "platform": they belong to neither product.
App = Literal["agentcore", "helix", "platform"]


class PackageIn(BaseModel):
    name: str
    version: str = "unknown"
    version_spec: str | None = None
    package_type: Literal["managed", "transitive"] = "managed"
    source: Any = None
    required_by: Any = None
    required_by_details: Any = None


class ReportIn(BaseModel):
    app: App
    service_name: str = Field(min_length=1, max_length=64)
    snapshot_id: str | None = None
    build_id: str | None = None
    commit_sha: str | None = None
    packages: list[PackageIn]


class PackageOut(BaseModel):
    name: str
    app: str
    service_name: str
    version: str
    version_spec: str | None = None
    package_type: str
    snapshot_id: str | None = None
    reported_at: Any = None


async def require_reporter(
    request: Request,
    x_service_key: str | None = Header(default=None, alias="X-Service-Key"),
) -> str:
    """A service, not a person: the shared key, or a scoped key whose caller may report (G6).

    Refuses when unconfigured. An unset key must not mean "anyone may report" --
    a poisoned inventory is how a package that was never installed appears in a
    release snapshot.
    """
    return check_service_key(x_service_key, request)


@router.post("/report", status_code=status.HTTP_202_ACCEPTED)
async def report(body: ReportIn, request: Request,
                 _reporter: str = Depends(require_reporter)) -> Any:
    """A service declares its installed packages.

    REPLACES that service's rows for this snapshot rather than appending. A
    boot loop would otherwise multiply the counts the page shows -- "222
    managed" quietly becoming 444 -- with no error anywhere to notice.

    Scoped to (app, service_name): a reporter cannot disturb another service's
    inventory even if it names one, because the delete is bounded by the same
    two columns the insert uses.
    """
    async with operator_tx(_engine(request)) as conn:
        await _store(conn, body)
    return {"app": body.app, "service_name": body.service_name,
            "accepted": len(body.packages)}


async def store_own_packages(engine) -> None:
    """The control plane's own inventory, at boot (app/package_report.py reads its pyproject.toml and uv.lock)."""
    from app import package_report

    body = ReportIn(**package_report.payload("platform", "control-plane", __file__))
    if body.packages:
        async with operator_tx(engine) as conn:
            await _store(conn, body)


async def _store(conn, body: ReportIn) -> None:
    """Replace this service's rows for this snapshot (see `report`)."""
    await conn.execute(text("""
        DELETE FROM platform_packages
         WHERE app = :app AND service_name = :svc
           AND snapshot_id IS NOT DISTINCT FROM :snap
    """), {"app": body.app, "svc": body.service_name,
           "snap": body.snapshot_id})

    for pkg in body.packages:
        await conn.execute(text("""
            INSERT INTO platform_packages
              (app, service_name, name, version, version_spec, package_type,
               source, required_by, required_by_details,
               snapshot_id, build_id, commit_sha)
            VALUES (:app, :svc, :name, :version, :spec, :ptype,
                    CAST(:source AS jsonb), CAST(:req AS jsonb),
                    CAST(:reqd AS jsonb), :snap, :build, :sha)
            ON CONFLICT ON CONSTRAINT uq_platform_packages_identity
            DO UPDATE SET version = EXCLUDED.version,
                          version_spec = EXCLUDED.version_spec,
                          package_type = EXCLUDED.package_type,
                          reported_at = now()
        """), {"app": body.app, "svc": body.service_name, "name": pkg.name,
               "version": pkg.version, "spec": pkg.version_spec,
               "ptype": pkg.package_type,
               "source": _json(pkg.source), "req": _json(pkg.required_by),
               "reqd": _json(pkg.required_by_details),
               "snap": body.snapshot_id, "build": body.build_id,
               "sha": body.commit_sha})


def _json(value: Any) -> str | None:
    import json
    return None if value is None else json.dumps(value)


@router.get("", response_model=list[PackageOut])
async def list_packages(request: Request, app: App | None = None,
                        service: str | None = None,
                        package_type: Literal["managed", "transitive"] | None = None,
                        operator: dict = Depends(require_operator)) -> Any:
    async with operator_tx(_engine(request)) as conn:
        rows = (await conn.execute(text("""
            SELECT name, app, service_name, version, version_spec,
                   package_type, snapshot_id, reported_at
              FROM platform_packages
             WHERE (CAST(:app AS text) IS NULL OR app = CAST(:app AS text))
               AND (CAST(:svc AS text) IS NULL OR service_name = CAST(:svc AS text))
               AND (CAST(:ptype AS text) IS NULL
                    OR package_type = CAST(:ptype AS text))
             ORDER BY name, service_name
        """), {"app": app, "svc": service, "ptype": package_type})).mappings().all()
    return [dict(r) for r in rows]


@router.get("/reported")
async def reported(request: Request, app: App,
                   _reporter: str = Depends(require_reporter)) -> Any:
    """Each service's latest report for one app, for that product's own Packages page.

    Agent Fabric's page reads this with the service key it reports with: its DB role has no grant on
    platform_packages (FORCE RLS, platform roles only), and its users hold no operator token for GET /packages.
    Read-only package names and versions; the key still writes nothing it could not write before.
    """
    async with operator_tx(_engine(request)) as conn:
        rows = (await conn.execute(text("""
            SELECT p.name, p.service_name, p.version, p.version_spec, p.package_type, p.source,
                   p.required_by, p.required_by_details, p.snapshot_id, p.reported_at
              FROM platform_packages p
             WHERE p.app = :app
               AND p.snapshot_id IS NOT DISTINCT FROM (
                   SELECT q.snapshot_id FROM platform_packages q
                    WHERE q.app = p.app AND q.service_name = p.service_name
                    ORDER BY q.reported_at DESC LIMIT 1)
             ORDER BY p.service_name, p.name
        """), {"app": app})).mappings().all()
    return [dict(r) for r in rows]


@router.get("/summary")
async def summary(request: Request,
                  operator: dict = Depends(require_operator)) -> Any:
    """The counts the page's tabs show, per product and service.

    Computed in SQL rather than by counting a fetched list: the page shows
    totals before it shows rows, and sending 393 records to count them is the
    kind of thing that is fine until a service has 4,000.
    """
    async with operator_tx(_engine(request)) as conn:
        rows = (await conn.execute(text("""
            SELECT app, service_name,
                   COUNT(*) FILTER (WHERE package_type = 'managed') AS managed,
                   COUNT(*) FILTER (WHERE package_type = 'transitive') AS transitive,
                   MAX(reported_at) AS last_reported
              FROM platform_packages
             GROUP BY app, service_name
             ORDER BY app, service_name
        """))).mappings().all()
    return {"services": [dict(r) for r in rows],
            "totals": {
                "managed": sum(r["managed"] for r in rows),
                "transitive": sum(r["transitive"] for r in rows),
            }}
