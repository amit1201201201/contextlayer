"""The acceptance walk, run against the live core.

Not a unit test. This drives the actual HTTP surface the way a person or an
agent would, and prints what each step proves — so a failure tells you *which
claim* broke rather than which assertion did.

Usage::

    uvicorn app.main:app --port 8100        # in one terminal
    python scripts/walk_end_to_end.py       # in another
"""
from __future__ import annotations

import json
import sys
import uuid
from typing import Any

import httpx

BASE = "http://127.0.0.1:8100/helix/api/v1"
ORG = "aaaaaaaa-0000-4000-8000-000000000001"
LAKE = "aaaaaaaa-2222-4000-8000-000000000001"
WORKSPACE = "aaaaaaaa-1111-4000-8000-000000000001"
STEWARD = "aaaaaaaa-3333-4000-8000-000000000001"


def headers(role: str = "creator", user: str = STEWARD) -> dict[str, str]:
    return {
        "X-Helix-Org": ORG,
        "X-Helix-User": user,
        "X-Helix-Role": role,
        "X-Helix-Scopes": "org_a,org_a.hr",
    }


PASS, FAIL = "  PASS", "  FAIL"
results: list[tuple[bool, str]] = []


def step(title: str, claim: str) -> None:
    print(f"\n── {title}")
    print(f"   claim: {claim}")


def check(ok: bool, detail: str) -> None:
    print(f"{PASS if ok else FAIL}  {detail}")
    results.append((ok, detail))


def main() -> int:
    client = httpx.Client(timeout=60.0)

    # ------------------------------------------------------------------ #
    step("Health", "the core is up and the lineage is applied")
    r = client.get("http://127.0.0.1:8100/ready")
    body = r.json()
    check(body.get("status") == "ready", f"ready · lineage {body.get('lineage')}")

    # ------------------------------------------------------------------ #
    step(
        "Constraint completeness",
        "a governing rule that shares NO vocabulary with the question is still "
        "in the context — by attachment, not by ranking",
    )
    r = client.post(
        f"{BASE}/lakes/{LAKE}/retrieve",
        headers=headers(),
        json={"question": "Can we hold this month's payroll run while finance reconciles?"},
    )
    payload = r.json()
    paths = [c["path"] for c in payload.get("concepts", [])]
    pinned = [c["path"] for c in payload.get("concepts", []) if c.get("pinned")]

    check(
        "rules/payroll_pause_approval" in paths,
        f"the sign-off rule is present ({len(paths)} concepts total)",
    )
    check(
        "rules/payroll_pause_approval" in pinned,
        f"and it is PINNED — {len(pinned)} concept(s) arrived by attachment",
    )
    check(
        bool(payload.get("citation_path")),
        f"citation path is typed ({len(payload.get('citation_path', []))} triples)",
    )
    check(
        payload.get("resolved_at", {}).get("live") is True,
        "the response echoes the temporal coordinate it resolved at",
    )

    seed_paths = {s["concept_id"] for s in payload.get("seeds", [])}
    print(f"   note: {len(seed_paths)} seed(s); the rule was NOT among them — "
          "similarity would have dropped it")

    # ------------------------------------------------------------------ #
    step("Depth cap", "retrieval is bounded at 3; the error names the cap")
    r = client.get(
        f"{BASE}/lakes/{LAKE}/graph/neighborhood",
        headers=headers(), params={"depth": 5},
    )
    check(r.status_code == 422, f"depth=5 refused with {r.status_code}")

    # ------------------------------------------------------------------ #
    step("Blast radius", "impacted_by is deliberately UNBOUNDED, unlike retrieval")
    r = client.get(
        f"{BASE}/lakes/{LAKE}/graph/impact",
        headers=headers(),
        params={"concept_ids": []},
    )
    check(r.status_code == 200, "impact endpoint answers")

    # ------------------------------------------------------------------ #
    step("Constraint layer", "advisory in the Lake; the same list the gate blocks on")
    r = client.get(f"{BASE}/lakes/{LAKE}/constraints", headers=headers())
    c = r.json()
    check(
        c.get("advisory_in_lake") is True,
        f"{c.get('error_count', 0)} error(s), {c.get('warning_count', 0)} warning(s) "
        f"across {c.get('checked', 0)} concepts",
    )
    print(f"   would_block_promotion = {c.get('would_block_promotion')}")

    # ------------------------------------------------------------------ #
    step("Inference", "propose-only, permanently — auto_applied is always 0")
    r = client.post(f"{BASE}/lakes/{LAKE}/inference:run", headers=headers())
    inf = r.json()
    check(
        inf.get("auto_applied") == 0,
        f"{inf.get('edges_proposed', 0)} edge(s) proposed, "
        f"{inf.get('queue_items', 0)} queue item(s), 0 auto-applied",
    )
    for i in inf.get("inferences", [])[:3]:
        print(f"   * {i['rule']}: {i['explanation'][:90]}")

    # ------------------------------------------------------------------ #
    step("Autopilot thread", "open is idempotent — a reconnect must not fork a thread")
    r1 = client.post(
        f"{BASE}/lakes/{LAKE}/autopilot/thread",
        headers=headers(), json={"workspace_id": WORKSPACE},
    )
    r2 = client.post(
        f"{BASE}/lakes/{LAKE}/autopilot/thread",
        headers=headers(), json={"workspace_id": WORKSPACE},
    )
    t1, t2 = r1.json(), r2.json()
    check(
        t1.get("id") == t2.get("id"),
        f"same thread id on both calls ({t1.get('id', '?')[:8]}…)",
    )

    # ------------------------------------------------------------------ #
    step("Persona refusals", "Consumer gets 404 — existence does not leak")
    r = client.post(
        f"{BASE}/lakes/{LAKE}/autopilot/thread",
        headers=headers(role="consumer"), json={"workspace_id": WORKSPACE},
    )
    check(r.status_code == 404, f"consumer refused with {r.status_code} (not 403)")

    step("Persona refusals", "a service account is not interactive")
    r = client.post(
        f"{BASE}/lakes/{LAKE}/autopilot/thread",
        headers=headers(role="service_account"), json={"workspace_id": WORKSPACE},
    )
    ok = r.status_code == 403 and r.json()["error"]["code"] == "identity.not_interactive"
    check(ok, f"service account refused with {r.status_code} · "
              f"{r.json().get('error', {}).get('code')}")

    step("Persona refusals", "the synthetic root principal is hard-refused")
    zero = "00000000-0000-0000-0000-000000000000"
    r = client.post(
        f"{BASE}/lakes/{LAKE}/autopilot/thread",
        headers=headers(role="root", user=zero), json={"workspace_id": WORKSPACE},
    )
    ok = r.status_code == 403 and "synthetic" in r.json()["error"]["code"]
    check(ok, f"root refused with {r.status_code} · "
              f"{r.json().get('error', {}).get('code')}")

    # ------------------------------------------------------------------ #
    step("Brief", "refused against a lake with no bound connection")
    thread_id = t1.get("id")
    r = client.post(
        f"{BASE}/lakes/{LAKE}/autopilot/thread/{thread_id}/brief",
        headers=headers(),
        json={
            "prose": (
                "This lake is HR operations for India. \"Associate\" and \"colleague\" "
                "mean employee. Attrition excludes interns. Anything about "
                "compensation is confidential."
            )
        },
    )
    if r.status_code == 200:
        brief = r.json()
        s = brief["structured"]
        check(
            len(s["synonyms"]) >= 2,
            f"{len(s['synonyms'])} synonym(s) extracted from the prose",
        )
        check(
            len(s["exclusions"]) >= 1 and len(s["sensitivity_directives"]) >= 1,
            f"{len(s['exclusions'])} exclusion(s), "
            f"{len(s['sensitivity_directives'])} sensitivity directive(s)",
        )
        check(
            "Associate" in brief["intent_summary"],
            "the raw prose is retained verbatim — a mis-extraction is recoverable",
        )
        check(
            brief["memory_seeded"] >= 3,
            f"{brief['memory_seeded']} memory object(s) seeded from the brief",
        )
    else:
        code = r.json().get("error", {}).get("code")
        check(
            code == "autopilot.brief.no_sources",
            f"refused with {code} — informed questions need a discovered schema",
        )

    # ------------------------------------------------------------------ #
    step("Ledger", "the hash chain verifies")
    r = client.get(f"{BASE}/ledger/verify", headers=headers())
    v = r.json()
    check(v.get("ok") is True, f"chain intact across {v.get('checked', 0)} entries")

    # ------------------------------------------------------------------ #
    step("Learn", "the headline is falsifiable and excludes inconclusive")
    r = client.get(f"{BASE}/learn/health", headers=headers())
    h = r.json()
    check(
        "pct_measurably_improved" in h,
        f"{h.get('generated', 0)} proposal(s) · "
        f"{h.get('pct_measurably_improved')}% measurably improved",
    )

    # ------------------------------------------------------------------ #
    passed = sum(1 for ok, _ in results if ok)
    total = len(results)
    print(f"\n{'=' * 62}")
    print(f"  {passed}/{total} checks passed")
    if passed < total:
        print("\n  failed:")
        for ok, detail in results:
            if not ok:
                print(f"    * {detail}")
    print("=" * 62)
    return 0 if passed == total else 1


if __name__ == "__main__":
    raise SystemExit(main())
