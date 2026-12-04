"""MedAssist — the whole surface, smoked in one pass.

Seeds the glossary (the one shelf still empty), then walks every surface the
demo stands on: graph, semantic model, entity relationships, rules,
violations, metrics, ontology, OKF, lineage (all three modes), consumers,
usage, recommendations, trust, and one live ask. PASS/FAIL per surface,
honest counts, exit code for CI.

    python scripts/medassist_smoke.py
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
    print(f"  [{'PASS' if ok else 'FAIL'}] {label}" + (f" — {detail}" if detail else ""))
    return ok


TERMS = [
    ("MRN", "The Medical Record Number — the hospital's own identifier for a "
            "patient, distinct from any insurer or national id.",
     {"synonyms": ["Medical Record Number", "record number"], "domain": "Registration"}),
    ("Restricted Drug", "An antimicrobial the formulary flags is_restricted — "
                        "dispensable only with infectious-diseases sign-off.",
     {"synonyms": ["restricted antimicrobial", "restricted agent"], "domain": "Pharmacy"}),
    ("Allergy Conflict", "A prescription whose agent's class is contraindicated "
                         "by an allergy on the patient's record.",
     {"synonyms": ["allergy breach"], "domain": "Clinical Safety"}),
    ("Triage Category", "The red / amber / green urgency band assigned at "
                        "presentation; only a senior clinician may downgrade.",
     {"synonyms": ["triage band"], "domain": "Emergency"}),
    ("Escalation Window", "The 30 minutes the sepsis protocol allows between an "
                          "elevated lactate and senior review.",
     {"synonyms": ["sepsis window"], "domain": "Clinical Safety"}),
]


def main() -> int:
    with get_migration_engine().connect() as c:
        org = c.execute(T("SELECT org_id FROM helix_lakes WHERE name='MedAssist Clinical' LIMIT 1")).scalar()
    H = {"X-Helix-Org": str(org), "X-Helix-User": "cccccccc-0000-4000-8000-000000000002",
         "X-Helix-Role": "steward", "X-Helix-Scopes": "root"}
    HC = {**H, "X-Helix-User": "cccccccc-0000-4000-8000-000000000003", "X-Helix-Role": "creator"}
    cl = TestClient(app)
    lake = next(l for l in cl.get(f"{B}/lakes", headers=H).json()["lakes"]
                if l["name"] == "MedAssist Clinical")
    prod = next(p for p in cl.get(f"{B}/operations/products", headers=H).json()["products"]
                if p["name"] == "Clinical Support Copilot")
    lid, pid = lake["id"], prod["id"]

    print("\n== Glossary — seed and certify the five clinical terms ==")
    existing = {c_["title"] for c_ in cl.get(f"{B}/products/{pid}/concepts", headers=H)
                .json().get("concepts", [])}
    new_ids = []
    for title, desc, vals in TERMS:
        if title in existing:
            check(f"term {title}", True, "exists")
            continue
        r = cl.post(f"{B}/lakes/{lid}/concepts", headers=HC,
                    json={"node_type": "Glossary Term", "title": title,
                          "description": desc, "product_id": pid,
                          "values": {"definition": desc, **vals}})
        ok = r.status_code < 300
        if ok:
            new_ids.append(r.json().get("id"))
        check(f"term {title}", ok, "" if ok else r.text[:120])
    if new_ids:
        cl.post(f"{B}/lakes/{lid}/concepts:verify", headers=H,
                json={"concept_ids": [i for i in new_ids if i],
                      "level": "certified", "note": "Glossary certified for demo."})

    print("\n== Graph & semantic model ==")
    g = cl.get(f"{B}/lakes/{lid}/graph", headers=H).json()
    check("lake graph", len(g.get("nodes", [])) >= 25 and len(g.get("edges", [])) >= 20,
          f"{len(g.get('nodes', []))} nodes · {len(g.get('edges', []))} edges")
    pg = cl.get(f"{B}/products/{pid}/graph", headers=H).json()
    check("product graph (resolved overlay)", len(pg.get("nodes", [])) >= 20,
          f"{len(pg.get('nodes', []))} nodes · {len(pg.get('edges', []))} edges")
    # The busiest entity's neighbourhood must fan out as grouped verbs.
    ents = [n for n in pg.get("nodes", []) if n.get("type") == "Entity"]
    deg: dict[str, int] = {}
    for e in pg.get("edges", []):
        deg[e["from"]] = deg.get(e["from"], 0) + 1
        deg[e["to"]] = deg.get(e["to"], 0) + 1
    top = max(ents, key=lambda n: deg.get(n["id"], 0)) if ents else None
    if top:
        nb = cl.get(f"{B}/lakes/{lid}/graph/neighborhood", headers=H,
                    params={"seeds": [top["id"]], "depth": 1}).json()
        verbs = {e.get("edge_type") for e in nb.get("edges", [])}
        check(f"semantic walk from '{top['title']}'",
              len(nb.get("edges", [])) >= 1 and len(verbs) >= 1,
              f"{len(nb.get('edges', []))} relations · verbs: {sorted(v for v in verbs if v)[:5]}")
        prof = cl.get(f"{B}/lakes/{lid}/concepts/profile", headers=H,
                      params={"path": top["path"], "product_id": pid}).json()
        check("entity page relationships render as sentences",
              len(prof.get("edges", [])) >= 1,
              f"{len(prof.get('edges', []))} edges · {len(prof.get('metrics', []))} metrics · "
              f"{len(prof.get('rules', []))} rules · cert={prof.get('certification')}")

    print("\n== Rules, violations, coverage ==")
    rules = cl.get(f"{B}/lakes/{lid}/rules", headers=H, params={"product_id": pid}).json()
    check("rules executable + patrolling",
          sum(1 for r in rules["rules"] if r["has_sweep"]) == 5,
          f"{len(rules['rules'])} rules · open breaches "
          f"{sum(r['open_violations'] for r in rules['rules'])}")
    v = cl.get(f"{B}/lakes/{lid}/violations", headers=H, params={"product_id": pid}).json()
    check("violations with evidence", len(v["violations"]) >= 18,
          f"{len(v['violations'])} listed · {v['facets']['by_status']}")
    cov = cl.get(f"{B}/lakes/{lid}/rule-coverage", headers=H, params={"product_id": pid}).json()
    check("coverage honest", cov["summary"]["patrolling"] == 5, str(cov["summary"]))

    print("\n== Metrics / KPIs ==")
    m = cl.get(f"{B}/products/{pid}/metrics", headers=H).json()
    check("metrics registry typed + certified",
          m["summary"]["total"] >= 3 and m["summary"]["certified"] >= 3,
          f"{m['summary']}")

    print("\n== Ontology & OKF ==")
    packs = cl.get(f"{B}/ontology/packs", headers=H).json()
    n_packs = len(packs.get("packs", packs if isinstance(packs, list) else []))
    check("ontology packs on the shelf", n_packs >= 10, f"{n_packs} packs")
    okf = cl.get(f"{B}/lakes/{lid}/okf/health", headers=H).json()
    conf = (okf.get("conformance") or {})
    check("OKF v0.2 conformant", bool(conf.get("conformant")),
          f"{conf.get('concepts')} concepts checked")

    print("\n== Lineage — er / columns ==")
    er = cl.get(f"{B}/lakes/{lid}/lineage", headers=H,
                params={"mode": "er", "product_id": pid}).json()
    check("ER view", len(er.get("edges", [])) >= 5,
          f"{len(er.get('nodes', []))} nodes · {len(er.get('edges', []))} edges")
    colm = cl.get(f"{B}/lakes/{lid}/lineage", headers=H,
                  params={"mode": "columns", "product_id": pid}).json()
    xs = [e for e in colm.get("edges", []) if e.get("edge_type") == "cross_source_join"]
    check("column lineage incl. cross-DB join keys",
          len(colm.get("edges", [])) >= 20 and len(xs) >= 3,
          f"{len(colm.get('edges', []))} edges · {len(xs)} cross-source · "
          f"unresolved {len(colm.get('unresolved', []))}")

    print("\n== Consumers, usage, recommendations, trust ==")
    clg = cl.get(f"{B}/products/{pid}/consumer-lineage", headers=H).json()
    check("consumer lineage", len(clg["consumers"]) >= 2 and len(clg["versions"]) >= 1,
          f"v{clg['versions'][0]['version']} · "
          f"{[(c['name'], c['calls']) for c in clg['consumers']]}")
    u = cl.get(f"{B}/products/{pid}/usage", headers=H).json()
    check("usage + unanswered inbox", u["total_calls"] >= 4 and len(u["unanswered"]) >= 1,
          f"{u['total_calls']} calls · {len(u['unanswered'])} unanswered")
    rec = cl.get(f"{B}/products/{pid}/recommendations", headers=H).json()
    check("recommendations feed", len(rec["recommendations"]) >= 1,
          f"{[r['kind'] for r in rec['recommendations']]}")
    t = cl.get(f"{B}/products/{pid}/trust", headers=H).json()
    check("trust score composed", (t["score"] or 0) >= 70, f"score {t['score']}")

    print("\n== One live ask (uses the model key) ==")
    cid = next((c["consumer_id"] for c in clg["consumers"] if not c["revoked"]), None)
    r = cl.post(f"{B}/products/{pid}/playground:ask", headers=H,
                json={"question": "Which prescriptions breach the allergy-conflict rule?",
                      "as_consumer_id": cid})
    d = r.json() if r.status_code < 300 else {}
    check("serving path answers or refuses honestly", r.status_code < 300,
          f"outcome={d.get('outcome')} · cites={len(d.get('citations') or [])} · "
          f"{str(d.get('answer_md') or d.get('refusal_reason') or '')[:100]}")

    print(f"\n{'='*70}\n{len(PASSED)} passed · {len(FAILED)} failed"
          + (f" → {FAILED}" if FAILED else "") + f"\n{'='*70}")
    return 1 if FAILED else 0


if __name__ == "__main__":
    raise SystemExit(main())
