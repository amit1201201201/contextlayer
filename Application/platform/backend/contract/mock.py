#!/usr/bin/env python3
"""Seeded mock of the Platform Control Plane, port 8007.

Sprint 0 ships this so that Sprint 1 can start four tracks on day one instead
of two. It is deliberately dumb: fixtures in a dict, no database, no auth
verification. Its only job is to answer with REAL-SHAPED data so that the code
written against it does not have to change when the real service lands.

    uv run python platform/backend/contract/mock.py
    curl localhost:8007/platform/v1/me

Fixtures are deliberately NOT all-happy-path. Thin fixtures produce code that
only works on the happy path, and then Sprint 1's first real login is also the
first time anyone discovers a suspended user or a Helix-only workspace.
Included on purpose:

  * two organisations, one entitled to both products, one to Helix ONLY
  * a three-level scope tree (org -> domain -> workspace), not a flat list
  * a workspace whose effective_apps is narrower than its parent's
  * a suspended identity
  * a service-account identity, not just humans
  * a platform-neutral binding (role_app = null)
  * an entitlement with a valid_to, and one perpetual
"""

from __future__ import annotations

import os
from typing import Any

from fastapi import FastAPI, HTTPException, Path
from fastapi.responses import JSONResponse

# --- ids -------------------------------------------------------------------
ORG_PWC = "11111111-1111-4111-8111-111111111111"   # both products
ORG_ACME = "22222222-2222-4222-8222-222222222222"  # Helix only

SC_PWC_ROOT = "a0000000-0000-4000-8000-000000000001"
SC_PWC_FS = "a0000000-0000-4000-8000-000000000002"
SC_PWC_HCL = "a0000000-0000-4000-8000-000000000003"
SC_PWC_FIN = "a0000000-0000-4000-8000-000000000004"   # Helix-only workspace
SC_ACME_ROOT = "b0000000-0000-4000-8000-000000000001"
SC_ACME_DATA = "b0000000-0000-4000-8000-000000000002"

ID_ADITYA = "c0000000-0000-4000-8000-000000000001"
ID_AMAN = "c0000000-0000-4000-8000-000000000002"
ID_PRANJAL = "c0000000-0000-4000-8000-000000000003"
ID_SUSPENDED = "c0000000-0000-4000-8000-000000000004"
ID_SVC = "c0000000-0000-4000-8000-000000000005"
ID_ACME_ADMIN = "c0000000-0000-4000-8000-000000000006"

ORGS: list[dict[str, Any]] = [
    {"id": ORG_PWC, "slug": "pwc-india", "name": "PwC India",
     "home_region": "india-central", "residency_family": "in", "status": "active"},
    {"id": ORG_ACME, "slug": "acme", "name": "Acme Corp",
     "home_region": "west-europe", "residency_family": "eu", "status": "active"},
]

SCOPES: list[dict[str, Any]] = [
    {"id": SC_PWC_ROOT, "org_id": ORG_PWC, "parent_id": None, "kind": "domain",
     "key": "pwc_india", "name": "PwC India", "scope_path": "org.pwc_india",
     "owner_product": "platform", "effective_apps": ["agentcore", "helix"],
     "status": "active"},
    {"id": SC_PWC_FS, "org_id": ORG_PWC, "parent_id": SC_PWC_ROOT, "kind": "domain",
     "key": "fs", "name": "Financial Services", "scope_path": "org.pwc_india.fs",
     "owner_product": "platform", "effective_apps": ["agentcore", "helix"],
     "status": "active"},
    {"id": SC_PWC_HCL, "org_id": ORG_PWC, "parent_id": SC_PWC_FS, "kind": "workspace",
     "key": "pwc_hcl", "name": "PwC-HCL", "scope_path": "org.pwc_india.fs.pwc_hcl",
     "owner_product": "platform", "effective_apps": ["agentcore", "helix"],
     "status": "active"},
    # Narrower than its parent on purpose - this is the "can a department be
    # Helix-only" case, and code that assumes a workspace inherits everything
    # its parent has will be wrong here.
    {"id": SC_PWC_FIN, "org_id": ORG_PWC, "parent_id": SC_PWC_FS, "kind": "workspace",
     "key": "helix_finance", "name": "PwC-Helix-Finance",
     "scope_path": "org.pwc_india.fs.helix_finance",
     "owner_product": "platform", "effective_apps": ["helix"], "status": "active"},
    {"id": SC_ACME_ROOT, "org_id": ORG_ACME, "parent_id": None, "kind": "domain",
     "key": "acme", "name": "Acme", "scope_path": "org.acme",
     "owner_product": "platform", "effective_apps": ["helix"], "status": "active"},
    {"id": SC_ACME_DATA, "org_id": ORG_ACME, "parent_id": SC_ACME_ROOT,
     "kind": "workspace", "key": "data_gov", "name": "Data Governance",
     "scope_path": "org.acme.data_gov", "owner_product": "platform",
     "effective_apps": ["helix"], "status": "active"},
]

IDENTITIES: list[dict[str, Any]] = [
    {"id": ID_ADITYA, "org_id": ORG_PWC, "type": "human",
     "email": "aditya@pwc.com", "display_name": "Aditya", "status": "active"},
    {"id": ID_AMAN, "org_id": ORG_PWC, "type": "human",
     "email": "aman@pwc.com", "display_name": "Aman", "status": "active"},
    {"id": ID_PRANJAL, "org_id": ORG_PWC, "type": "human",
     "email": "pranjal@pwc.com", "display_name": "Pranjal", "status": "active"},
    {"id": ID_SUSPENDED, "org_id": ORG_PWC, "type": "human",
     "email": "former@pwc.com", "display_name": "Former Employee",
     "status": "suspended"},
    {"id": ID_SVC, "org_id": ORG_PWC, "type": "service_account",
     "email": None, "display_name": "claims-triage-workload", "status": "active"},
    {"id": ID_ACME_ADMIN, "org_id": ORG_ACME, "type": "human",
     "email": "admin@acme.example", "display_name": "Acme Admin",
     "status": "active"},
]

BINDINGS: list[dict[str, Any]] = [
    {"id": "d0000000-0000-4000-8000-000000000001", "subject_id": ID_ADITYA,
     "role_key": "workspace_admin", "role_app": "helix",
     "scope_path": "org.pwc_india.fs", "kind": "binding",
     "granted_at": "2026-07-01T09:00:00Z", "revoked_at": None},
    # Platform-neutral: role_app is null. Grants only platform.* actions and is
    # valid wherever the subject holds any entitlement.
    {"id": "d0000000-0000-4000-8000-000000000002", "subject_id": ID_ADITYA,
     "role_key": "break_glass_operator", "role_app": None,
     "scope_path": "org.pwc_india", "kind": "elevation",
     "granted_at": "2026-07-01T09:00:00Z", "revoked_at": None},
    {"id": "d0000000-0000-4000-8000-000000000003", "subject_id": ID_AMAN,
     "role_key": "developer", "role_app": "agentcore",
     "scope_path": "org.pwc_india.fs.pwc_hcl", "kind": "binding",
     "granted_at": "2026-07-02T09:00:00Z", "revoked_at": None},
    # Same human, different product, different role name - the vocabulary
    # mapping is per-role, never per-person.
    {"id": "d0000000-0000-4000-8000-000000000004", "subject_id": ID_AMAN,
     "role_key": "creator", "role_app": "helix",
     "scope_path": "org.pwc_india.fs.pwc_hcl", "kind": "binding",
     "granted_at": "2026-07-02T09:00:00Z", "revoked_at": None},
    {"id": "d0000000-0000-4000-8000-000000000005", "subject_id": ID_PRANJAL,
     "role_key": "creator", "role_app": "helix",
     "scope_path": "org.pwc_india.fs.helix_finance", "kind": "binding",
     "granted_at": "2026-07-03T09:00:00Z", "revoked_at": None},
    {"id": "d0000000-0000-4000-8000-000000000006", "subject_id": ID_ACME_ADMIN,
     "role_key": "workspace_admin", "role_app": "helix",
     "scope_path": "org.acme.data_gov", "kind": "binding",
     "granted_at": "2026-06-01T09:00:00Z", "revoked_at": None},
]

ENTITLEMENTS: dict[str, list[dict[str, Any]]] = {
    ORG_PWC: [
        {"app": "agentcore", "state": "active", "valid_to": None, "seats": None},
        {"app": "helix", "state": "active", "valid_to": "2028-03-31T00:00:00Z",
         "seats": 500},
    ],
    ORG_ACME: [
        {"app": "helix", "state": "trial", "valid_to": "2026-10-31T00:00:00Z",
         "seats": 25},
    ],
}

# Who the mock answers as. Override to exercise another fixture:
#   MOCK_SUBJECT=<uuid> uv run python platform/backend/contract/mock.py
DEFAULT_SUBJECT = os.getenv("MOCK_SUBJECT", ID_ADITYA)

app = FastAPI(title="Platform Control Plane (mock)", version="0.1.0")


def _identity(subject_id: str) -> dict[str, Any]:
    for i in IDENTITIES:
        if i["id"] == subject_id:
            return i
    raise HTTPException(404, "unknown subject")


def _err(code: str, message: str, status: int) -> JSONResponse:
    return JSONResponse({"reason_code": code, "message": message}, status_code=status)


@app.get("/health")
def health() -> dict[str, Any]:
    return {"status": "ok", "mock": True}


@app.get("/.well-known/jwks.json")
def jwks() -> dict[str, Any]:
    # Empty on purpose. The mock does not sign anything, and a fake key here
    # would let a product believe it had verified a token it had not.
    return {"keys": []}


@app.get("/platform/v1/me")
def me() -> dict[str, Any]:
    who = _identity(DEFAULT_SUBJECT)
    if who["status"] != "active":
        raise HTTPException(401, "identity suspended")
    bindings = [b for b in BINDINGS
                if b["subject_id"] == who["id"] and b["revoked_at"] is None]
    apps = sorted({b["role_app"] for b in bindings if b["role_app"]})
    return {
        "id": who["id"],
        "org_id": who["org_id"],
        "person_id": who["id"],
        "email": who["email"],
        "display_name": who["display_name"],
        "status": who["status"],
        "apps": apps,
        "bindings": bindings,
        "cap_epoch": 1,
    }


@app.get("/platform/v1/me/entitlements")
def my_entitlements() -> list[dict[str, Any]]:
    return ENTITLEMENTS.get(_identity(DEFAULT_SUBJECT)["org_id"], [])


@app.get("/platform/v1/orgs")
def orgs() -> list[dict[str, Any]]:
    return ORGS


@app.get("/platform/v1/orgs/{org_id}/scopes")
def scopes(org_id: str = Path(...)) -> list[dict[str, Any]]:
    return [s for s in SCOPES if s["org_id"] == org_id]


@app.get("/platform/v1/orgs/{org_id}/identities")
def identities(org_id: str = Path(...)) -> list[dict[str, Any]]:
    return [i for i in IDENTITIES if i["org_id"] == org_id]


@app.get("/platform/v1/orgs/{org_id}/bindings")
def bindings(org_id: str = Path(...)) -> list[dict[str, Any]]:
    members = {i["id"] for i in IDENTITIES if i["org_id"] == org_id}
    return [b for b in BINDINGS if b["subject_id"] in members]


def selftest() -> None:
    """Assert the fixtures are actually varied, not just present.

    A mock that only contains happy-path data is worse than no mock: it
    produces code that passes locally and fails on the first real tenant.
    """
    assert len(ORGS) >= 2, "need >1 org"
    assert len({tuple(sorted(e["app"] for e in v)) for v in ENTITLEMENTS.values()}) > 1, \
        "orgs must differ in entitlement, or nobody exercises the Helix-only path"
    assert any(s["parent_id"] for s in SCOPES), "scope tree must be nested, not flat"

    parent = next(s for s in SCOPES if s["id"] == SC_PWC_FS)
    child = next(s for s in SCOPES if s["id"] == SC_PWC_FIN)
    assert set(child["effective_apps"]) < set(parent["effective_apps"]), \
        "need a workspace narrower than its parent"

    assert any(i["status"] == "suspended" for i in IDENTITIES), "need a suspended identity"
    assert any(i["type"] == "service_account" for i in IDENTITIES), "need a service account"
    assert any(b["role_app"] is None for b in BINDINGS), "need a platform-neutral binding"

    aman = [b for b in BINDINGS if b["subject_id"] == ID_AMAN]
    assert {b["role_app"] for b in aman} == {"agentcore", "helix"}, \
        "one human must hold different roles in both products"

    body = me()
    assert body["apps"] and body["bindings"], body
    print("mock selftest: ok")


if __name__ == "__main__":
    import sys

    if "--selftest" in sys.argv:
        selftest()
        raise SystemExit(0)

    import uvicorn

    uvicorn.run(app, host="0.0.0.0", port=8007)
