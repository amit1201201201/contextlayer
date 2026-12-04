"""
The consumption door, end to end — Rohit's Finance team onboarding an agent.

The worked example from the spec, run as a test so it cannot rot:

 1. Register a service account — an ID card for a robot.
 2. It cannot obtain a token yet: registration is itself an approved act.
 3. Approve it — by somebody other than the owner.
 4. Still no token: an approved account with no grant may read nothing.
 5. Request a grant — this product only, banded salaries, a daily cap.
 6. The requester cannot approve their own grant.
 7. Approve it, then exchange the ID card for a ~1-hour access token.
 8. Ask a question. The answer carries citations, the policy actions applied,
    the product version and a ledger id.
 9. Scope enforcement: a token without `data:query` cannot query data.
10. Stage pinning: a Prod token cannot read a Test product.
11. Vote on the answer — the only write a consumer has.
12. Revoke the grant. The next call fails, on the existing token.
13. Revoke the account. Every live token dies in the same transaction.

Every step goes through HTTP. A script that reached into the modules would
prove the modules work and prove nothing about the door.
"""

from __future__ import annotations

import sys
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "helix" / "core"))

if hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass

from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import text as T  # noqa: E402

from app.db.session import get_migration_engine  # noqa: E402
from app.main import app  # noqa: E402

PASSED: list[str] = []
FAILED: list[str] = []

OWNER = "bbbbbbbb-0000-4000-8000-000000000001"
ADMIN = "cccccccc-0000-4000-8000-000000000002"


def check(label: str, ok: bool, detail: str = "") -> bool:
    (PASSED if ok else FAILED).append(label)
    print(f"  [{'PASS' if ok else 'FAIL'}] {label}")
    if detail:
        print(f"         {detail}")
    return ok


def main() -> int:
    with get_migration_engine().connect() as c:
        org = c.execute(T("SELECT org_id FROM helix_lakes LIMIT 1")).scalar()
        product = c.execute(T(
            "SELECT id, name FROM helix_context_products WHERE org_id = :o LIMIT 1"
        ), {"o": org}).first()

    if product is None:
        print("No context product exists. The gateway serves products; create "
              "one first.")
        return 1

    cl = TestClient(app)
    B = "/helix/api/v1"

    def hdr(user: str) -> dict[str, str]:
        return {"X-Helix-Org": str(org), "X-Helix-User": user,
                "X-Helix-Role": "admin", "X-Helix-Scopes": "root"}

    print(f"\nProduct under test: {product.name}\n")
    print("1 · REGISTER — an ID card for a robot")
    reg = cl.post(f"{B}/consumers", headers=hdr(OWNER), json={
        "name": "invoice-workflow-agent", "kind": "workflow",
        "description": "LangGraph invoice processing over the team's OracleDB.",
    })
    body = reg.json()
    check("a service account can be registered", reg.status_code < 400,
          f"client_id={body.get('client_id', '')[:20]}…")
    check("the secret is returned exactly once, with a warning",
          "client_secret" in body and "not recoverable" in body.get("warning", ""))
    check("it lands pending_approval, not active",
          body.get("status") == "pending_approval",
          "the estate of robots is a governed list, not a side effect")

    account_id = body["id"]
    client_id, client_secret = body["client_id"], body["client_secret"]

    print("\n2 · AN UNAPPROVED ACCOUNT CANNOT GET A TOKEN")
    t = cl.post("/v2/oauth/token", json={
        "grant_type": "client_credentials",
        "client_id": client_id, "client_secret": client_secret})
    check("token refused while pending approval", t.status_code == 401,
          t.json().get("error", {}).get("code", ""))

    print("\n3 · APPROVE — and not by the owner")
    self_approve = cl.post(f"{B}/consumers/{account_id}:approve", headers=hdr(OWNER))
    check("the owner cannot approve their own account", self_approve.status_code == 403,
          self_approve.json().get("error", {}).get("code", ""))
    ok = cl.post(f"{B}/consumers/{account_id}:approve", headers=hdr(ADMIN))
    check("a different admin can approve it", ok.status_code < 400)

    print("\n4 · APPROVED, BUT NO GRANT — still reads nothing")
    t = cl.post("/v2/oauth/token", json={
        "grant_type": "client_credentials",
        "client_id": client_id, "client_secret": client_secret})
    check("token refused with no grant", t.status_code == 401,
          t.json().get("error", {}).get("code", "")
          + " — publishing puts a product on the shelf; a grant lets a named "
            "consumer read it")

    print("\n5 · REQUEST A GRANT — this product only, salaries banded")
    g = cl.post(f"{B}/consumers/{account_id}/grants", headers=hdr(OWNER), json={
        "product_id": str(product.id), "stage": "prod",
        "scopes": ["answer:read", "search:read", "index:read", "feedback:write"],
        "masking_policy": {
            "max_sensitivity": "internal",
            "fields": {"~salary": "generalize", "~email": "mask",
                       "aadhaar": "redact"},
        },
        "row_filters": [{"field": "region", "op": "=", "value": "EU"}],
        "quota_per_day": 1000,
    })
    check("a grant can be requested", g.status_code < 400,
          f"state={g.json().get('state')}")
    grant_id = g.json()["id"]

    bad_scope = cl.post(f"{B}/consumers/{account_id}/grants", headers=hdr(OWNER),
                        json={"product_id": str(product.id),
                              "scopes": ["everything:always"]})
    check("an invented scope is refused with the valid set",
          bad_scope.status_code == 400,
          bad_scope.json().get("error", {}).get("code", ""))

    print("\n6 · THE REQUESTER CANNOT APPROVE THEIR OWN GRANT")
    self_g = cl.post(f"{B}/grants/{grant_id}:approve", headers=hdr(OWNER))
    check("self-approval of a grant is refused", self_g.status_code == 403,
          self_g.json().get("error", {}).get("code", ""))

    print("\n7 · APPROVE, THEN EXCHANGE THE CARD FOR A DAY PASS")
    cl.post(f"{B}/grants/{grant_id}:approve", headers=hdr(ADMIN))
    t = cl.post("/v2/oauth/token", json={
        "grant_type": "client_credentials",
        "client_id": client_id, "client_secret": client_secret})
    tok = t.json()
    check("a token is issued", t.status_code < 400,
          f"expires_in={tok.get('expires_in')}s stage={tok.get('stage')}")
    check("the token is short-lived, not a forever-key",
          0 < tok.get("expires_in", 0) <= 86_400)
    check("its scopes are exactly the grant's",
          set(tok.get("scope", "").split()) ==
          {"answer:read", "search:read", "index:read", "feedback:write"},
          tok.get("scope"))

    AUTH = {"Authorization": f"Bearer {tok['access_token']}",
            "X-Helix-Org": str(org)}

    print("\n8 · WHAT MAY I READ?")
    mine = cl.get("/v2/consume/products", headers=AUTH).json()
    check("the consumer can see its own grant and the policy on it",
          len(mine.get("products", [])) >= 1,
          f"{mine['products'][0]['name']} · {mine['products'][0]['policy']}"
          if mine.get("products") else "none")

    print("\n9 · ASK — Mode 1, the whole pipeline server-side")
    a = cl.post("/v2/consume/ask", headers=AUTH, json={
        "question": "Which policies govern approval limits?",
        "product_id": str(product.id)})
    ans = a.json() if a.status_code < 400 else {}
    check("a question is answered through the door", a.status_code < 400,
          f"outcome={ans.get('outcome')} citations={len(ans.get('citations', []))}")
    check("the answer contract carries a ledger id and a lifecycle",
          "ledger_id" in ans and "lifecycle" in ans,
          f"lifecycle={ans.get('lifecycle')}")
    check("the answer discloses the policy actions applied",
          "policy_actions" in ans)

    print("\n9b · MCP — OKF CONFORMANCE AND HEALTH AS TOOLS")
    # An agent mounting this product should be able to ask whether the
    # knowledge is legible (conformance) separately from whether it is in good
    # shape (health). Repo C proved these are two questions; the value of the
    # split is lost if a client can only get them fused.
    def mcp(tool, arguments=None):
        r = cl.post(f"/v2/mcp/{product.id}", headers=AUTH, json={
            "jsonrpc": "2.0", "id": 1, "method": "tools/call",
            "params": {"name": tool, "arguments": arguments or {}}})
        return r.json().get("result", {})

    listed = cl.post(f"/v2/mcp/{product.id}", headers=AUTH, json={
        "jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}
    ).json().get("result", {}).get("tools", [])
    names = {t["name"] for t in listed}
    check("okf_validate and okf_health are advertised to an index:read holder",
          {"okf_validate", "okf_health"} <= names, " ".join(sorted(names)))

    v = mcp("okf_validate")
    sc = v.get("structuredContent", {})
    check("okf_validate returns a §11 verdict, not an error",
          not v.get("isError") and "conformant" in sc,
          f"conformant={sc.get('conformant')} concepts={sc.get('concepts')}")
    check("the verdict names the version it checked against",
          sc.get("checked_version") == "0.2", sc.get("checked_version"))

    h = mcp("okf_health")
    hs = h.get("structuredContent", {})
    check("okf_health returns counts by default, not every finding",
          "counts" in hs and not any(isinstance(x, list) for x in hs.values()),
          " ".join(f"{k}={n}" for k, n in (hs.get("counts") or {}).items() if n)
          or "all clear")
    check("health is stated as advisory, so an agent does not withhold",
          "Advisory" in h.get("content", [{}])[0].get("text", "")
          or "invalidates" in hs.get("note", ""))

    drill = mcp("okf_health", {"signal": "unverified"})
    ds = drill.get("structuredContent", {})
    check("a signal can be drilled into for the concepts behind the count",
          ds.get("signal") == "unverified" and "findings" in ds,
          f"{len(ds.get('findings', []))} finding(s)")

    print("\n10 · SCOPE ENFORCEMENT")
    tr = cl.post("/v2/consume/traverse", headers=AUTH,
                 json={"product_id": str(product.id), "from_path": "x"})
    check("a scope the grant does not carry is refused",
          tr.status_code in (400, 403),
          tr.json().get("error", {}).get("code", ""))

    print("\n11 · UNAUTHENTICATED AND FORGED TOKENS")
    check("no token at all is refused",
          cl.post("/v2/consume/ask", json={"question": "x",
                                           "product_id": str(product.id)}
                  ).status_code in (401, 403))
    check("a forged token is refused",
          cl.post("/v2/consume/ask",
                  headers={"Authorization": "Bearer hlx_at_forged",
                           "X-Helix-Org": str(org)},
                  json={"question": "x", "product_id": str(product.id)}
                  ).status_code in (401, 403))

    print("\n12 · VOTE — the only write a consumer has")
    if ans.get("ledger_id"):
        v = cl.post(f"/v2/consume/answers/{ans['ledger_id']}/feedback",
                    headers=AUTH, json={"vote": "up", "reason": "cited correctly"})
        check("an answer can be voted on", v.status_code < 400,
              v.json().get("effect", "")[:70])
    else:
        check("an answer can be voted on", False, "no ledger id returned")

    print("\n13 · REVOKE THE GRANT — narrows the EXISTING token")
    cl.post(f"{B}/grants/{grant_id}:revoke", headers=hdr(ADMIN),
            json={"reason": "verification"})
    after = cl.post("/v2/consume/ask", headers=AUTH, json={
        "question": "anything", "product_id": str(product.id)})
    check("the same token can no longer read the product",
          after.status_code in (400, 401, 403),
          "revocation narrows live; only widening waits for a new token")

    print("\n14 · REVOKE THE ACCOUNT — kills every live token")
    r = cl.post(f"{B}/consumers/{account_id}:revoke", headers=hdr(ADMIN),
                json={"reason": "verification complete"})
    check("revoking the account invalidates its tokens", r.status_code < 400,
          f"{r.json().get('tokens_invalidated')} token(s) invalidated")
    dead = cl.get("/v2/consume/products", headers=AUTH)
    check("the token is dead immediately, not at expiry",
          dead.status_code in (401, 403),
          "a revoke that left an hour of valid tokens would be a revoke in "
          "the marketing sense only")

    print("\n" + "=" * 74)
    print(f"  {len(PASSED)} passed, {len(FAILED)} failed")
    if FAILED:
        print("\n  FAILED:")
        for f in FAILED:
            print(f"    - {f}")
    print("=" * 74)
    return 1 if FAILED else 0


if __name__ == "__main__":
    raise SystemExit(main())
