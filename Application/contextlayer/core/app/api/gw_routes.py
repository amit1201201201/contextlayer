"""The Mode-1 / Mode-2 consumer surface, as a router core can mount itself.

These six routes used to exist only inside `contextlayer/services/gateway`,
a FastAPI app of its own on its own port and therefore its own pod. Core
includes this router directly, so `/gw/v1/*` answers on core's port; the
wrapper was deleted, because once the routes live here it was a second copy
of nothing. Port 8101 keeps a tombstone row in deploy/ports.yaml.

**Why collapsing the boundary is safe here, despite the old docstring.**
The gateway was kept apart on the grounds that it was "the only unit exposed
to consumers, so core's surface never has to assume hostile input". That has
not been true for some time: core already serves the whole `/v2/consume/*`
surface plus `/v2/oauth/token` to exactly those callers — that is the path
`mcp-service` uses, and the one `scripts/verify_gateway.py` and
`tests/gateway/` exercise. Core already terminates untrusted consumer traffic.
Mounting these six routes beside the twelve that were already there adds no
exposure that was not present; it only stops paying for a second pod to hold
a strictly smaller copy of the same idea.

The policy check is unchanged and is not optional: every route resolves a
grant through :mod:`app.gateway.pep` before it touches data, and a missing
grant is a 401 rather than an anonymous read.
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, Header, HTTPException
from pydantic import BaseModel

from .. import ledger
from ..db.session import TenantSession
from ..gateway import modes, pep
from .deps import get_scoped

router = APIRouter(tags=["gateway"])


def _grant(scoped: TenantSession, token: str | None) -> pep.Grant:
    if not token:
        raise HTTPException(
            status_code=401,
            detail={
                "error": {
                    "code": "grant.missing",
                    "message": "No grant presented.",
                    "remediation": "Send X-Helix-Grant.",
                }
            },
        )
    return pep.resolve_grant(scoped, token_or_id=token)


class AskRequest(BaseModel):
    question: str


@router.post("/gw/v1/ask", tags=["mode1"])
def ask(
    body: AskRequest,
    x_helix_grant: str | None = Header(default=None, alias="X-Helix-Grant"),
    scoped: TenantSession = Depends(get_scoped),
) -> dict:
    """Room service: the whole pipeline runs server-side."""
    grant = _grant(scoped, x_helix_grant)
    return modes.ask(
        scoped,
        question=body.question,
        grant=grant,
        actor=ledger.Actor.service_account(grant.consumer_id, grant.on_behalf_of_user_id),
    )


@router.get("/gw/v1/index", tags=["mode2"])
def index(
    x_helix_grant: str | None = Header(default=None, alias="X-Helix-Grant"),
    scoped: TenantSession = Depends(get_scoped),
) -> dict:
    """The product's table of contents — where the bundle's index surfaces."""
    return modes.index(scoped, grant=_grant(scoped, x_helix_grant))


@router.get("/gw/v1/search", tags=["mode2"])
def search(
    query: str,
    limit: int = 10,
    x_helix_grant: str | None = Header(default=None, alias="X-Helix-Grant"),
    scoped: TenantSession = Depends(get_scoped),
) -> dict:
    return modes.search(
        scoped, query=query, grant=_grant(scoped, x_helix_grant), limit=limit
    )


@router.get("/gw/v1/concept", tags=["mode2"])
def get_concept(
    path: str,
    x_helix_grant: str | None = Header(default=None, alias="X-Helix-Grant"),
    scoped: TenantSession = Depends(get_scoped),
) -> dict:
    return modes.get_concept(scoped, path=path, grant=_grant(scoped, x_helix_grant))


@router.get("/gw/v1/traverse", tags=["mode2"])
def traverse(
    from_path: str,
    depth: int = 2,
    x_helix_grant: str | None = Header(default=None, alias="X-Helix-Grant"),
    scoped: TenantSession = Depends(get_scoped),
) -> dict:
    """Let their agent walk the graph — bounded exactly as ours is."""
    return modes.traverse(
        scoped, grant=_grant(scoped, x_helix_grant), from_path=from_path, depth=depth
    )


@router.get("/gw/v1/export/agent-bundle", tags=["export"])
def export_bundle(
    product_version: str = "0.0.0",
    x_helix_grant: str | None = Header(default=None, alias="X-Helix-Grant"),
    scoped: TenantSession = Depends(get_scoped),
) -> dict:
    """One SKILL.md per Skill, version-stamped, each linking to its live concept."""
    grant = _grant(scoped, x_helix_grant)
    files = modes.export_agent_bundle(
        scoped, grant=grant, product_version=product_version
    )
    return {
        "files": files,
        "warning": (
            "This bundle carries the files but none of the machinery. Retrieval, "
            "masking, governed SQL, citations and revocation all live at the "
            "platform boundary and do not travel with the export."
        ),
    }
