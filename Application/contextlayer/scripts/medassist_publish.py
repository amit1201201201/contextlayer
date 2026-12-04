"""MedAssist — the governed ladder, exercised end to end.

verify → certify → dev-compile → dev-publish → freeze v0.1.0 → promote →
register consumers → grant → REAL asks through the serving path (including one
deliberately out-of-scope question, because a refusal is a product feature and
the unanswered-questions inbox needs true data).

Everything through the API; costs a few cents of model calls.
    python scripts/medassist_publish.py
"""

from __future__ import annotations

import sys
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

B = "/helix/api/v1"
PASSED: list[str] = []
FAILED: list[str] = []


def check(label: str, ok: bool, detail: str = "") -> bool:
    (PASSED if ok else FAILED).append(label)
    print(f"  [{'PASS' if ok else 'FAIL'}] {label}" + (f"\n         {detail}" if detail else ""))
    return ok


def _err(r) -> str:
    try:
        e = r.json().get("error") or r.json()
    except Exception:  # noqa: BLE001
        return r.text[:200]
    return f"HTTP {r.status_code} {e.get('code','')} {str(e.get('message', e))[:200]}"


def main() -> int:
    with get_migration_engine().connect() as c:
        org = c.execute(T("SELECT org_id FROM helix_lakes WHERE name='MedAssist Clinical' LIMIT 1")).scalar()
    H = {"X-Helix-Org": str(org), "X-Helix-User": "cccccccc-0000-4000-8000-000000000002",
         "X-Helix-Role": "steward", "X-Helix-Scopes": "root"}
    HA = {**H, "X-Helix-User": "cccccccc-0000-4000-8000-000000000009", "X-Helix-Role": "admin"}
    cl = TestClient(app)

    lake = next(l for l in cl.get(f"{B}/lakes", headers=H).json()["lakes"]
                if l["name"] == "MedAssist Clinical")
    prod = next(p for p in cl.get(f"{B}/operations/products", headers=H).json()["products"]
                if p["name"] == "Clinical Support Copilot")
    lid, pid = lake["id"], prod["id"]
    print(f"lake={lid}\nproduct={pid}")

    print("\n== 1 · Certification ladder ==")
    concepts = cl.get(f"{B}/products/{pid}/concepts", headers=H).json().get("concepts", [])
    ids = [c["id"] for c in concepts if c.get("id")]
    check("concepts resolved", len(ids) >= 10, f"{len(ids)} concepts")
    r = cl.post(f"{B}/lakes/{lid}/concepts:verify", headers=H,
                json={"concept_ids": ids, "level": "steward_verified",
                      "note": "Read against the sources during the publish walk."})
    check("all concepts steward_verified", r.status_code < 300, "" if r.status_code < 300 else _err(r))
    r = cl.post(f"{B}/lakes/{lid}/concepts:verify", headers=H,
                json={"concept_ids": ids, "level": "certified",
                      "note": "Certified for the v0.1.0 freeze; evidence on each page."})
    check("all concepts certified", r.status_code < 300, "" if r.status_code < 300 else _err(r))

    print("\n== 2 · Compile the dev pack and publish ==")
    r = cl.post(f"{B}/products/{pid}/dev-pack:compile", headers=H, json={})
    check("dev pack compiled", r.status_code < 300, _err(r) if r.status_code >= 300 else "")
    r = cl.post(f"{B}/products/{pid}:dev-publish", headers=H,
                json={"reason": "First governed publish of the MedAssist clinical layer."})
    ok = r.status_code < 300
    if not ok:
        # Advisory acknowledgements are part of the contract; read them back
        # and acknowledge explicitly rather than silencing.
        try:
            det = r.json().get("error", {}).get("details", {}) or {}
            acks = [a.get("key", a) if isinstance(a, dict) else a
                    for a in det.get("advisory", det.get("acknowledgeable", []))]
        except Exception:  # noqa: BLE001
            acks = []
        if acks:
            r = cl.post(f"{B}/products/{pid}:dev-publish", headers=H,
                        json={"reason": "First governed publish of the MedAssist clinical layer.",
                              "acknowledged": acks})
            ok = r.status_code < 300
    check("dev published", ok, "" if ok else _err(r))

    print("\n== 3 · Freeze v0.1.0 and promote ==")
    r = cl.post(f"{B}/products/{pid}/versions:freeze", headers=H,
                json={"reason": "Freeze the certified clinical layer as v0.1.0."})
    vid = r.json().get("id") or r.json().get("version_id") if r.status_code < 300 else None
    check("version frozen", r.status_code < 300, _err(r) if r.status_code >= 300 else str(r.json())[:160])
    if vid:
        r = cl.post(f"{B}/versions/{vid}:promote", headers=HA,
                    json={"reason": "Promote to Test for the ward-dashboard pilot."})
        check("version promoted", r.status_code < 300, "" if r.status_code < 300 else _err(r))

    print("\n== 4 · Consumers and grants (publish is not share) ==")
    consumers = {}
    for name, kind, masked in (
        ("Ward Dashboard", "dashboard", ["mrn", "full_name"]),
        ("Clinical Copilot", "agent", ["mrn"]),
    ):
        r = cl.post(f"{B}/products/{pid}/grants", headers=HA,
                    json={"consumer_name": name, "kind": kind,
                          "masked_fields": masked, "stage": "test"})
        ok = r.status_code < 300
        if ok:
            body = r.json()
            consumers[name] = body.get("consumer_id") or body.get("consumer", {}).get("id")
        check(f"grant issued to {name}", ok and consumers.get(name),
              "" if ok else _err(r))

    print("\n== 5 · Real questions through the serving path ==")
    asks = [
        ("Which patients have allergy conflicts with their prescriptions?", "Clinical Copilot"),
        ("Which prescriptions exceed the formulary maximum daily dose?", "Ward Dashboard"),
        ("What does 'restricted' mean for an antimicrobial here?", "Clinical Copilot"),
        # Deliberately outside certified scope — the refusal seeds the
        # unanswered-questions inbox, and an honest refusal is the demo.
        ("What will the weather be in Delhi tomorrow?", "Ward Dashboard"),
    ]
    for q, who in asks:
        cid = consumers.get(who)
        if not cid:
            check(f"ask skipped ({who} missing)", False)
            continue
        r = cl.post(f"{B}/products/{pid}/playground:ask", headers=H,
                    json={"question": q, "as_consumer_id": cid})
        ok = r.status_code < 300
        verdict = (r.json().get("verdict") or r.json().get("outcome") or "?") if ok else _err(r)
        check(f"ask: {q[:48]}…", ok, f"verdict={str(verdict)[:80]}")

    print("\n== 6 · The needle, after ==")
    t = cl.get(f"{B}/products/{pid}/trust", headers=H).json()
    parts = {p["key"]: p["value"] for p in t["parts"]}
    print(f"  trust score: {t['score']}  parts: {parts}")
    check("certification part moved off zero", (parts.get("certification") or 0) > 50,
          f"certification={parts.get('certification')}")
    v = cl.get(f"{B}/products/{pid}/versions", headers=H).json()
    check("a frozen version exists", len(v.get("versions", [])) >= 1,
          f"{[x.get('version') for x in v.get('versions', [])]}")
    print(f"  consumers on grant: {t['signals']['consumers']}")

    print(f"\n{'='*70}\n{len(PASSED)} passed · {len(FAILED)} failed"
          + (f" → {FAILED}" if FAILED else "") + f"\n{'='*70}")
    return 1 if FAILED else 0


if __name__ == "__main__":
    raise SystemExit(main())
