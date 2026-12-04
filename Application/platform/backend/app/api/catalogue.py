"""/platform/v1 — the unified model catalogue. DECO-09 / Gate DECO-G5.

The read side of `CATALOGUE_SOURCE`. AgentCore's model list is defined THREE
times today -- backend, model-service, guardrails-service -- with different
column sets and, until DECO-08, different defaults. Helix would have made a
fourth. This serves the one list both products read.

WHICH TABLE. `platform_model_registry`, per decision 009 R1:

    helix_model_registry_entries -> platform_model_registry

The spec and the demo checklist both say `platform_model_groups`. That name is
from the SUPERSEDED plan (02-platform-control-plane.md task A5), which proposed
splitting the table into `platform_model_groups` + `platform_model_endpoints`.
Decision 009 replaced that with a plain rename, and the split was never built:
`platform_model_endpoints` does not exist.

The split's whole rationale was that each table carry BOTH `id PRIMARY KEY` and
`UNIQUE (org_id, id)`, so AgentCore's plain FK and Helix's composite FK resolve
against the same row. `platform_model_registry` carries both, so the mechanism
survives without the second table.

SHAPED FOR COMPARISON, NOT FOR BEAUTY. Gate G5's proof is AgentCore reading
both catalogues in `dual` and logging zero differences, so the field names here
match what model-service returns (`display_name`, `provider`, `environment`,
`is_active`) even where this table's own columns are named differently. A
diff that reports a mismatch on every row because two systems spell the same
fact differently is a diff nobody reads.

WHAT IS DELIBERATELY NOT HERE: no POST, no PUT, no DELETE. Gate G5 is a READ
cutover. Making the control plane the writer is a later step and a separate
decision -- shipping the writer now would mean the catalogue could diverge in
two directions at once during the very window meant to prove it does not.
"""

from __future__ import annotations

import uuid
from typing import Any

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel
from sqlalchemy import text

from app.db.session import tenant_tx
from app.deps.auth import require_service_or_operator

router = APIRouter(prefix="/platform/v1", tags=["catalogue"])


class CatalogueModel(BaseModel):
    """One model, in the shape AgentCore's reader already expects."""

    id: uuid.UUID
    display_name: str
    provider: str
    model_name: str | None = None
    environment: str
    is_active: bool
    model_type: str | None = None
    region: str | None = None
    status: str | None = None


def _engine(request: Request):
    return request.app.state.engine


@router.get("/orgs/{org_id}/catalogue/models",
            response_model=list[CatalogueModel])
async def list_catalogue_models(
    org_id: uuid.UUID,
    request: Request,
    provider: str | None = None,
    environment: str | None = None,
    active_only: bool = True,
    caller: dict = Depends(require_service_or_operator),
) -> Any:
    """The model list for one org.

    TENANCY IS ASSERTED TWICE, DELIBERATELY.

    `tenant_tx` sets the org context and the row policy on
    platform_model_registry filters to it. That is the primary mechanism and
    the one that also covers every other reader of this table.

    The explicit `org_id = :org` was NOT here at first -- the argument being
    that a hand-written predicate is a second place for the rule to be wrong.
    The isolation test then failed: org A saw org B's models.

    The policy was ABSENT. This table is declared in
    06_consumption_hub_marketplace_autopilot.sql and IS named in that file's
    app_apply_tenancy() list at line 1011 -- but the list is at the END of the
    file, 05 fails at its first `vector(1536)` column where pgvector is not
    installed, 06 cascades off it, and line 1011 never runs. RLS silently
    stays off, `tenant_tx` sets a context nothing consults, and every row is
    returned to every org.

    That failure is invisible: no error, no empty result, just other tenants'
    data. Depending on a DDL block having run is not a tenancy control, so
    this endpoint no longer does. The policy remains primary; this is the
    floor under it.

    `status` maps to `is_active`: this table models a lifecycle
    (active/decommissioned/...) where AgentCore has a boolean. Mapping it HERE
    rather than in AgentCore keeps the translation at the seam, the same choice
    authz_source makes when it strips the `agentcore.` prefix.
    """
    sql = [
        "SELECT id, display_name, provider, model_id AS model_name,",
        "       COALESCE(region, 'uat') AS environment,",
        "       (status = 'active') AS is_active,",
        "       model_family AS model_type, region, status",
        "  FROM platform_model_registry",
        " WHERE org_id = :org",
    ]
    params: dict[str, Any] = {"org": org_id}
    if provider:
        sql.append("   AND provider = :provider")
        params["provider"] = provider
    if active_only:
        sql.append("   AND status = 'active'")
    sql.append(" ORDER BY display_name")

    async with tenant_tx(_engine(request), org_id) as conn:
        rows = (await conn.execute(text("\n".join(sql)), params)).mappings().all()

    out = [dict(r) for r in rows]
    # Filtered in Python, not in SQL, because `environment` is DERIVED above
    # rather than stored -- a WHERE on it would have to repeat the COALESCE and
    # the two would drift.
    if environment:
        out = [r for r in out if r["environment"] == environment]
    return out
