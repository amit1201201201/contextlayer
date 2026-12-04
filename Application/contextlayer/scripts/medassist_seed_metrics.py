"""MedAssist — three official numbers on the shelf.

Creates the product's first Metric concepts through the real API, so the
registry, the entity pages and the OKF export all have genuine recipes to
show. Idempotent: a re-run finds them instead of duplicating.

    python scripts/medassist_seed_metrics.py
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

#: Recipe fields follow MetricFlow's spec (metric type · measure · dimensions
#: · grain), so these export to a dbt semantic layer without translation.
METRICS = [
    {
        "title": "Allergy-conflict prescriptions",
        "description": "Prescriptions currently breaching the allergy-conflict "
                       "rule — the count a safety dashboard leads with.",
        "values": {
            "definition": "The number of open breaches of the allergy-conflict "
                          "prescribing check, as reconciled by its patrol. One "
                          "per prescription-and-allergy pair; adjudicated "
                          "exceptions excluded.",
            "metric_type": "simple",
            "formula": "COUNT(open allergy_conflict violations)",
            "unit": "count",
            "grain": "current",
            "dimensions": ["department", "drug_class", "allergy_severity"],
        },
    },
    {
        "title": "Restricted antimicrobial share",
        "description": "The share of prescriptions naming a restricted agent — "
                       "the stewardship committee's headline number.",
        "values": {
            "definition": "Prescriptions whose agent the formulary flags "
                          "is_restricted, over all prescriptions, in the "
                          "period. Agents outside the formulary are excluded "
                          "from the denominator and reported separately.",
            "metric_type": "ratio",
            "formula": "COUNT(is_restricted) / COUNT(*)",
            "numerator": "prescriptions of agents the formulary flags "
                         "is_restricted",
            "denominator": "all prescriptions of formulary-listed agents "
                           "(unknown agents reported separately, never "
                           "silently included)",
            "unit": "percent",
            "grain": "month",
            "dimensions": ["department", "drug_class"],
        },
    },
    {
        "title": "Mean serum lactate",
        "description": "Mean lactate across encounter vitals — the sepsis "
                       "protocol's tripwire input.",
        "values": {
            "definition": "Arithmetic mean of lactate_mmol over vitals in the "
                          "period. The sepsis protocol escalates on any single "
                          "reading above 2.0; the mean trends the ward, it "
                          "never gates a patient.",
            "metric_type": "simple",
            "formula": "AVG(lactate_mmol)",
            "unit": "mmol/L",
            "grain": "encounter",
            "dimensions": ["department", "triage_category"],
        },
    },
]


def main() -> int:
    with get_migration_engine().connect() as c:
        org = c.execute(T(
            "SELECT org_id FROM helix_lakes WHERE name = 'MedAssist Clinical' LIMIT 1"
        )).scalar()
    if org is None:
        print("No 'MedAssist Clinical' lake — run the medassist seeders first.")
        return 1

    HC = {"X-Helix-Org": str(org),
          "X-Helix-User": "cccccccc-0000-4000-8000-000000000003",
          "X-Helix-Role": "creator", "X-Helix-Scopes": "root"}
    cl = TestClient(app)

    lakes = cl.get(f"{B}/lakes", headers=HC).json()
    lake = next(l for l in lakes["lakes"] if l["name"] == "MedAssist Clinical")
    prods = cl.get(f"{B}/operations/products", headers=HC).json()["products"]
    prod = next(p for p in prods if p["name"] == "Clinical Support Copilot")

    ok = 0
    existing = {
        row["title"]: row
        for row in cl.get(f"{B}/products/{prod['id']}/metrics", headers=HC)
        .json()["metrics"]
    }
    for m in METRICS:
        if m["title"] in existing:
            # Converge on re-run: the one write path every editor uses. This
            # resets certification — deliberately; an edited recipe is a new
            # claim.
            cid = existing[m["title"]]["id"]
            r = cl.patch(
                f"{B}/lakes/{lake['id']}/concepts/{cid}/editor", headers=HC,
                json={"values": m["values"]},
            )
            verb = "updated"
        else:
            r = cl.post(
                f"{B}/lakes/{lake['id']}/concepts", headers=HC,
                json={"node_type": "Metric", "title": m["title"],
                      "description": m["description"], "product_id": prod["id"],
                      "values": m["values"]},
            )
            verb = "created"
        if r.status_code < 300:
            print(f"  {verb:8s} {m['title']}")
            ok += 1
        else:
            print(f"  FAILED   {m['title']}: {r.status_code} {r.text[:160]}")

    reg = cl.get(f"{B}/products/{prod['id']}/metrics", headers=HC).json()
    s = reg["summary"]
    print(f"\nregistry: {s['total']} metrics · {s['with_formula']} with a formula "
          f"· {s['certified']} certified · {s['fully_wired']} fully wired")
    for row in reg["metrics"]:
        gaps = f"  [{', '.join(row['gaps'])}]" if row["gaps"] else ""
        print(f"  {row['title']}: {row['formula']} ({row['unit']}){gaps}")
    return 0 if ok == len(METRICS) and s["total"] >= 3 else 1


if __name__ == "__main__":
    raise SystemExit(main())
