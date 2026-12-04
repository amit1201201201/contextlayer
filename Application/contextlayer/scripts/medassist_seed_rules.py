"""MedAssist — the executable rulebook, seeded and PROVEN against live sources.

Run (after `medassist_seed_sources.py` and the product exists):

    python scripts/medassist_seed_rules.py

**Every step goes through the real HTTP API** (in-process TestClient — the same
routers, auth and RLS as the wire). The script:

1. authors five Business Rule concepts into the product's own layer,
2. attaches executable decision rules with **sweep bindings** — the patrol
   that reads the EHR and the formulary (two different databases; the join
   SQL cannot make is made in-process on `drug_code = agent_code`),
3. runs every sweep against the live Neon sources,
4. asserts the findings — including the two rules that MUST find nothing
   (a patrol that cannot come back clean cannot be trusted when it doesn't),
5. adjudicates one breach as a data-quality error (Colistin is dosed in
   million units; the EHR records mg) to prove the human lifecycle,
6. prints the coverage report a steward would read.

The expected numbers are written into checks because the fixture is stable:
if a re-seed changes the data, the checks fail and say so — that is what a
regression test is for.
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


def check(label: str, condition: bool, detail: str = "") -> bool:
    (PASSED if condition else FAILED).append(label)
    print(f"  [{'PASS' if condition else 'FAIL'}] {label}")
    if detail:
        print(f"         {detail}")
    return bool(condition)


def head(n: str, title: str) -> None:
    print(f"\n{'=' * 74}\n{n} · {title}\n{'=' * 74}")


def _err(r) -> str:
    try:
        body = r.json()
    except Exception:  # noqa: BLE001
        return r.text[:200]
    e = body.get("error") or body
    return f"HTTP {r.status_code} {e.get('code', '')} {str(e.get('message', body))[:200]}"


# --------------------------------------------------------------------------- #
#  The five rules. Sweep SQL reads ONLY the live sources; every mapping that
#  is *meaning* (substance → contraindicated classes, frequency → doses/day)
#  lives here in the governed rule, not buried in SQL.
# --------------------------------------------------------------------------- #

#: Substance → drug classes it contraindicates. This map IS the clinical
#: meaning the EHR and formulary cannot express between them. An empty list is
#: a *known* substance with no formulary-class contraindication (food, latex);
#: an unknown substance would refuse, which is why every fixture substance is
#: listed. Reviewed content, deliberately in the rule where a steward edits it.
SUBSTANCE_CLASSES: dict[str, list[str]] = {
    "Penicillin": ["Aminopenicillin", "Beta-lactam combination"],
    "Amoxicillin": ["Aminopenicillin", "Beta-lactam combination"],
    "Cephalosporins": ["Third-generation cephalosporin"],
    "Sulfonamides": [],
    "Iodinated contrast": [],
    "Ibuprofen": ["NSAID"],
    "Aspirin": ["Antiplatelet", "NSAID"],
    "Peanut": [],
    "Latex": [],
    "Warfarin": ["Vitamin K antagonist"],
    "Metformin": ["Biguanide"],
}

FREQ_PER_DAY = {"once daily": 1, "twice daily": 2, "three times daily": 3}

RULES: list[dict] = [
    {
        "concept": {
            "node_type": "Business Rule",
            "title": "Allergy-conflict prescribing check",
            "description": "No patient may be prescribed an agent in a drug "
                           "class their recorded allergy contraindicates.",
            "values": {
                "plain_language": (
                    "Before an agent is dispensed, the patient's recorded "
                    "allergies are checked against the formulary class of the "
                    "prescribed agent. A conflict blocks dispensing and alerts "
                    "the prescriber. The substance-to-class mapping is "
                    "maintained by clinical pharmacology and versioned with "
                    "this rule."
                ),
                "authority": "Hospital Formulary Committee",
                "citation": "Restricted Antimicrobial & Prescribing Policy 2026, §3.2",
            },
        },
        "rule": {
            "key": "allergy_conflict",
            "title": "Allergy-conflict prescribing check",
            "description": "Prescribed agent's class must not be contraindicated "
                           "by a recorded allergy.",
            "tiers": [{
                "when": [{"input": "drug_class", "op": "in",
                          "value": "@contraindicated_classes"}],
                "action": "block_and_alert",
                "explanation": "The prescribed agent's formulary class is "
                               "contraindicated by the patient's recorded allergy.",
            }],
            "state": "active",
            "sweep": {
                "sources": [
                    {
                        "alias": "rx", "connection": "Med_DB1",
                        "sql": (
                            "SELECT p.rx_id, p.encounter_id, p.drug_code, "
                            "       e.patient_id, a.substance, "
                            "       a.severity AS allergy_severity "
                            "  FROM prescriptions p "
                            "  JOIN encounters e ON e.encounter_id = p.encounter_id "
                            "  JOIN allergies a ON a.patient_id = e.patient_id"
                        ),
                    },
                    {
                        "alias": "drug", "connection": "Med-DB2",
                        "sql": "SELECT agent_code, generic_name, drug_class FROM drugs",
                    },
                ],
                "joins": [{"on": [["rx.drug_code", "drug.agent_code"]],
                           "kind": "left"}],
                "inputs": {
                    "drug_class": "drug.drug_class",
                    "contraindicated_classes": {
                        "kind": "map", "from": "rx.substance",
                        "table": SUBSTANCE_CLASSES, "default": [],
                    },
                },
                "evidence": ["rx.rx_id", "rx.encounter_id", "rx.patient_id",
                             "rx.drug_code", "drug.generic_name",
                             "drug.drug_class", "rx.substance",
                             "rx.allergy_severity"],
                "key": ["rx.rx_id", "rx.substance"],
                "breach_actions": ["block_and_alert"],
                "severity_by_action": {"block_and_alert": "critical"},
            },
        },
    },
    {
        "concept": {
            "node_type": "Business Rule",
            "title": "Daily dose within formulary maximum",
            "description": "The prescribed daily dose must not exceed the "
                           "formulary's maximum daily dose for the agent.",
            "values": {
                "plain_language": (
                    "Daily dose is dose per administration multiplied by "
                    "administrations per day, compared against the formulary "
                    "dosing rule for the agent. Agents titrated to effect "
                    "(vasopressors) declare no fixed maximum and are exempt "
                    "by exception, recorded every time."
                ),
                "authority": "Hospital Formulary Committee",
                "citation": "Formulary Dosing Rules 2026 (dosing_rules table)",
            },
        },
        "rule": {
            "key": "dose_within_max",
            "title": "Daily dose within formulary maximum",
            "description": "dose_mg × doses/day must be ≤ the agent's "
                           "max_daily_mg.",
            "exceptions": [{
                "key": "titrated_agent",
                "title": "Titrated agent — no fixed daily maximum",
                "when": [{"input": "max_daily_mg", "op": "==", "value": 0}],
                "action": "titrated_no_fixed_max",
                "reason": "The formulary declares no fixed daily maximum; the "
                          "dose is titrated to effect (e.g. vasopressors to MAP)",
            }],
            "tiers": [{
                "when": [{"input": "daily_mg", "op": ">",
                          "value": "@max_daily_mg"}],
                "action": "dose_breach",
                "explanation": "The prescribed daily dose exceeds the "
                               "formulary maximum for this agent.",
            }],
            "state": "active",
            "sweep": {
                "sources": [
                    {
                        "alias": "rx", "connection": "Med_DB1",
                        "sql": (
                            "SELECT p.rx_id, p.encounter_id, p.drug_code, "
                            "       p.dose_mg, p.frequency, e.patient_id "
                            "  FROM prescriptions p "
                            "  JOIN encounters e ON e.encounter_id = p.encounter_id"
                        ),
                    },
                    {
                        "alias": "dr", "connection": "Med-DB2",
                        "sql": (
                            "SELECT d.agent_code, d.generic_name, "
                            "       r.max_daily_mg "
                            "  FROM drugs d "
                            "  JOIN dosing_rules r ON r.agent_code = d.agent_code"
                        ),
                    },
                ],
                "joins": [{"on": [["rx.drug_code", "dr.agent_code"]],
                           "kind": "left"}],
                "inputs": {
                    "dose_mg": "rx.dose_mg",
                    "doses_per_day": {"kind": "map", "from": "rx.frequency",
                                      "table": FREQ_PER_DAY},
                    "daily_mg": {"kind": "product",
                                 "of": ["rx.dose_mg", "@doses_per_day"]},
                    "max_daily_mg": "dr.max_daily_mg",
                },
                "evidence": ["rx.rx_id", "rx.encounter_id", "rx.patient_id",
                             "rx.drug_code", "dr.generic_name", "rx.dose_mg",
                             "rx.frequency", "dr.max_daily_mg"],
                "key": ["rx.rx_id"],
                "breach_actions": ["dose_breach"],
                "severity_by_action": {"dose_breach": "critical"},
            },
        },
    },
    {
        "concept": {
            "node_type": "Business Rule",
            "title": "Restricted antimicrobial requires sign-off",
            "description": "Restricted agents may only be dispensed with "
                           "infectious-diseases sign-off.",
            "values": {
                "plain_language": (
                    "The formulary flags restricted agents (carbapenems, "
                    "polymyxins, glycopeptides, vasopressors under stewardship). "
                    "Every prescription of a restricted agent requires prior "
                    "infectious-diseases sign-off. No sign-off system is "
                    "connected to this product, so every restricted "
                    "prescription is surfaced for verification — the honest "
                    "reading of partial evidence."
                ),
                "authority": "Antimicrobial Stewardship Committee",
                "citation": "Restricted Antimicrobial Formulary 2026 (XLSX), sheet 1",
            },
        },
        "rule": {
            "key": "restricted_requires_signoff",
            "title": "Restricted antimicrobial requires sign-off",
            "description": "is_restricted agents surface for sign-off "
                           "verification; no sign-off source is connected yet.",
            "tiers": [{
                "when": [{"input": "is_restricted", "op": "==", "value": True}],
                "action": "requires_id_signoff",
                "explanation": "A restricted agent was prescribed. Sign-off "
                               "evidence is not connected to this product, so "
                               "this use must be verified by a human.",
            }],
            "state": "active",
            "sweep": {
                "sources": [
                    {
                        "alias": "rx", "connection": "Med_DB1",
                        "sql": (
                            "SELECT p.rx_id, p.encounter_id, p.drug_code, "
                            "       e.patient_id, e.department "
                            "  FROM prescriptions p "
                            "  JOIN encounters e ON e.encounter_id = p.encounter_id"
                        ),
                    },
                    {
                        "alias": "drug", "connection": "Med-DB2",
                        "sql": ("SELECT agent_code, generic_name, is_restricted "
                                "FROM drugs"),
                    },
                ],
                "joins": [{"on": [["rx.drug_code", "drug.agent_code"]],
                           "kind": "left"}],
                "inputs": {"is_restricted": "drug.is_restricted"},
                "evidence": ["rx.rx_id", "rx.encounter_id", "rx.patient_id",
                             "rx.drug_code", "drug.generic_name",
                             "rx.department"],
                "key": ["rx.rx_id"],
                "breach_actions": ["requires_id_signoff"],
                "severity_by_action": {"requires_id_signoff": "attention"},
            },
        },
    },
    {
        "concept": {
            "node_type": "Business Rule",
            "title": "No major-interaction co-prescription",
            "description": "Two agents with a documented major interaction "
                           "must not be co-prescribed in one encounter.",
            "values": {
                "plain_language": (
                    "Every pair of agents prescribed in the same encounter is "
                    "checked against the formulary interaction table. A "
                    "documented major interaction blocks; moderate monitors; "
                    "minor is recorded and allowed. A clean patrol is a "
                    "finding, not an absence — the receipt shows every pair "
                    "checked."
                ),
                "authority": "Hospital Formulary Committee",
                "citation": "Formulary Interactions 2026 (interactions table)",
            },
        },
        "rule": {
            "key": "no_major_interaction",
            "title": "No major-interaction co-prescription",
            "description": "Same-encounter agent pairs checked against the "
                           "documented interaction severity.",
            "tiers": [
                {"when": [{"input": "severity", "op": "==", "value": "major"}],
                 "action": "major_interaction_block",
                 "explanation": "These agents carry a documented major "
                                "interaction and were co-prescribed."},
                {"when": [{"input": "severity", "op": "==", "value": "moderate"}],
                 "action": "monitor",
                 "explanation": "Documented moderate interaction — monitoring "
                                "guidance applies."},
                {"when": [{"input": "severity", "op": "==", "value": "minor"}],
                 "action": "no_action",
                 "explanation": "Documented minor interaction — no action "
                                "required."},
            ],
            "state": "active",
            "sweep": {
                "sources": [
                    {
                        "alias": "pair", "connection": "Med_DB1",
                        "sql": (
                            "SELECT a.rx_id AS rx_id_a, b.rx_id AS rx_id_b, "
                            "       a.encounter_id, e.patient_id, "
                            "       LEAST(a.drug_code, b.drug_code) AS pair_a, "
                            "       GREATEST(a.drug_code, b.drug_code) AS pair_b "
                            "  FROM prescriptions a "
                            "  JOIN prescriptions b "
                            "    ON b.encounter_id = a.encounter_id "
                            "   AND a.rx_id < b.rx_id "
                            "  JOIN encounters e ON e.encounter_id = a.encounter_id"
                        ),
                    },
                    {
                        "alias": "inter", "connection": "Med-DB2",
                        "sql": (
                            "SELECT LEAST(agent_code_a, agent_code_b) AS pair_a, "
                            "       GREATEST(agent_code_a, agent_code_b) AS pair_b, "
                            "       severity, mechanism, guidance "
                            "  FROM interactions"
                        ),
                    },
                ],
                "joins": [{"on": [["pair.pair_a", "inter.pair_a"],
                                  ["pair.pair_b", "inter.pair_b"]],
                           "kind": "inner"}],
                "inputs": {"severity": "inter.severity"},
                "evidence": ["pair.rx_id_a", "pair.rx_id_b",
                             "pair.encounter_id", "pair.patient_id",
                             "pair.pair_a", "pair.pair_b", "inter.severity",
                             "inter.guidance"],
                "key": ["pair.rx_id_a", "pair.rx_id_b"],
                "breach_actions": ["major_interaction_block"],
                "severity_by_action": {"major_interaction_block": "critical"},
            },
        },
    },
    {
        "concept": {
            "node_type": "Business Rule",
            "title": "Sepsis lactate escalation window",
            "description": "Serum lactate above 2.0 mmol/L requires escalation "
                           "within 30 minutes.",
            "values": {
                "plain_language": (
                    "Per the sepsis protocol, a lactate above 2.0 mmol/L "
                    "requires senior review within 30 minutes. Admission is "
                    "accepted as escalation evidence; an elevated lactate "
                    "without admission surfaces for review."
                ),
                "authority": "Sepsis Committee",
                "citation": "Sepsis Recognition and Management Protocol v4, §2.1",
            },
        },
        "rule": {
            "key": "sepsis_lactate_escalation",
            "title": "Sepsis lactate escalation window",
            "description": "lactate > 2.0 mmol/L requires escalation; "
                           "admission evidences it.",
            "tiers": [
                {"when": [{"input": "lactate", "op": ">", "value": 2.0},
                          {"input": "disposition", "op": "!=",
                           "value": "admitted"}],
                 "action": "escalate_within_30min",
                 "explanation": "Lactate above 2.0 mmol/L without admission — "
                                "the 30-minute escalation window applies and "
                                "no escalation evidence exists."},
                {"when": [{"input": "lactate", "op": ">", "value": 2.0}],
                 "action": "escalated_admitted",
                 "explanation": "Lactate above 2.0 mmol/L and the patient was "
                                "admitted — protocol followed."},
            ],
            "state": "active",
            "sweep": {
                "sources": [
                    {
                        "alias": "v", "connection": "Med_DB1",
                        "sql": (
                            "SELECT v.vital_id, v.encounter_id, v.lactate_mmol, "
                            "       e.patient_id, e.triage_category, "
                            "       e.disposition "
                            "  FROM vitals v "
                            "  JOIN encounters e ON e.encounter_id = v.encounter_id"
                        ),
                    },
                ],
                "joins": [],
                "inputs": {"lactate": "v.lactate_mmol",
                           "disposition": "v.disposition"},
                "evidence": ["v.vital_id", "v.encounter_id", "v.patient_id",
                             "v.lactate_mmol", "v.triage_category",
                             "v.disposition"],
                "key": ["v.vital_id"],
                "breach_actions": ["escalate_within_30min"],
                "severity_by_action": {"escalate_within_30min": "critical"},
            },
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

    H = {"X-Helix-Org": str(org),
         "X-Helix-User": "cccccccc-0000-4000-8000-000000000002",
         "X-Helix-Role": "steward", "X-Helix-Scopes": "root"}
    HC = {**H, "X-Helix-User": "cccccccc-0000-4000-8000-000000000003",
          "X-Helix-Role": "creator"}

    cl = TestClient(app)

    head("1", "Resolve the lake and the product")
    lakes = cl.get(f"{B}/lakes", headers=H).json()
    lake = next((l for l in lakes.get("lakes", lakes if isinstance(lakes, list) else [])
                 if l.get("name") == "MedAssist Clinical"), None)
    if not check("lake 'MedAssist Clinical' found", lake is not None):
        return 1
    lake_id = lake["id"]

    prods = cl.get(f"{B}/operations/products", headers=H).json()
    plist = prods.get("products", prods if isinstance(prods, list) else [])
    prod = next((p for p in plist
                 if p.get("name") == "Clinical Support Copilot"), None)
    if not check("product 'Clinical Support Copilot' found", prod is not None,
                 f"products seen: {[p.get('name') for p in plist][:8]}"):
        return 1
    product_id = prod["id"]
    print(f"  lake={lake_id}\n  product={product_id}")

    head("2", "Author the Business Rule concepts (product layer, via the creator)")
    concept_paths: dict[str, str] = {}
    for spec in RULES:
        c_body = dict(spec["concept"])
        c_body["product_id"] = product_id
        r = cl.post(f"{B}/lakes/{lake_id}/concepts", headers=HC, json=c_body)
        if r.status_code == 409 or (r.status_code >= 400 and "already" in r.text.lower()):
            # Re-run: the concept exists; find its path from the editor listing.
            title = c_body["title"]
            existing = cl.get(
                f"{B}/products/{product_id}/concepts", headers=HC,
            ).json()
            hit = next((c for c in existing.get("concepts", [])
                        if c.get("title") == title), None)
            ok = hit is not None
            path = hit["path"] if hit else None
        else:
            ok = r.status_code < 300
            path = r.json().get("path") if ok else None
        key = spec["rule"]["key"]
        if not check(f"concept for {key}", ok,
                     path or (_err(r) if not ok else "")):
            continue
        concept_paths[key] = path

    head("3", "Attach the executable rules with sweep bindings (steward)")
    rule_ids: dict[str, str] = {}
    for spec in RULES:
        key = spec["rule"]["key"]
        if key not in concept_paths:
            check(f"rule {key}", False, "no concept to attach to")
            continue
        body = dict(spec["rule"])
        body["concept_path"] = concept_paths[key]
        r = cl.put(
            f"{B}/lakes/{lake_id}/rules/{key}?product_id={product_id}",
            headers=H, json=body,
        )
        ok = r.status_code < 300
        check(f"rule {key} saved (active, sweep-bound)", ok,
              "" if ok else _err(r))
        if ok:
            rule_ids[key] = r.json()["id"]

    head("4", "PATROL — sweep every rule against the live Neon sources")
    results: dict[str, dict] = {}
    for key, rid in rule_ids.items():
        r = cl.post(f"{B}/rules/{rid}:sweep", headers=H)
        ok = r.status_code < 300
        if not ok:
            check(f"sweep {key}", False, _err(r))
            continue
        s = r.json()
        results[key] = s
        print(f"\n  {key}: candidates={s['candidates']} evaluated={s['evaluated']} "
              f"matched_ok={s['matched_ok']} violations={s['violations_found']} "
              f"(new {s.get('violations_new')}) unevaluable={s['unevaluable']}")
        for src in s["sources"]:
            print(f"    source {src['alias']} ← {src['connection']}: {src['rows']} rows")
        for u in s["unevaluable_samples"][:3]:
            print(f"    unevaluable: {u['reason'][:110]}")

    head("5", "The findings, asserted (the fixture is stable; drift must fail)")
    r1 = results.get("allergy_conflict", {})
    check("R1 allergy-conflict finds the penicillin/amoxicillin case",
          r1.get("violations_found", 0) >= 1,
          f"found {r1.get('violations_found')}")
    check("R1 counts the prescriptions it could NOT check (discontinued agents)",
          r1.get("unevaluable", 0) >= 2,
          f"unevaluable {r1.get('unevaluable')}")

    r2 = results.get("dose_within_max", {})
    check("R2 dose sweep finds the gross breaches (warfarin 2000mg vs 10mg…)",
          r2.get("violations_found", 0) >= 10,
          f"found {r2.get('violations_found')}")
    check("R2 titrated agents exempted BY EXCEPTION, recorded not skipped",
          r2.get("matched_ok", 0) >= 2,
          f"matched_ok {r2.get('matched_ok')}")
    check("R2 unevaluable prescriptions counted (SPIRO/INSGLAR have no dosing "
          "rule; NIMES/RANIT are not in the formulary)",
          r2.get("unevaluable", 0) >= 8,
          f"unevaluable {r2.get('unevaluable')}")

    r3 = results.get("restricted_requires_signoff", {})
    check("R3 every restricted prescription surfaced for sign-off verification",
          r3.get("violations_found", 0) == 7,
          f"found {r3.get('violations_found')} (expected 7: COLIST×2, "
          f"MEROPEN×3, NORAD×2)")

    r4 = results.get("no_major_interaction", {})
    check("R4 NEGATIVE CONTROL: no documented-interaction pair co-prescribed",
          r4.get("violations_found", 0) == 0 and r4.get("outcome") == "ok",
          f"candidates={r4.get('candidates')} violations={r4.get('violations_found')}")

    r5 = results.get("sepsis_lactate_escalation", {})
    check("R5 NEGATIVE CONTROL: every elevated lactate was escalated "
          "(admitted) — protocol followed, and the receipt proves 27 checked",
          r5.get("violations_found", 0) == 0
          and r5.get("evaluated", 0) == 27
          and r5.get("matched_ok", 0) == 9,
          f"evaluated={r5.get('evaluated')} matched_ok={r5.get('matched_ok')} "
          f"violations={r5.get('violations_found')}")

    head("6", "The violations list, as the product steward sees it")
    v = cl.get(
        f"{B}/lakes/{lake_id}/violations?product_id={product_id}", headers=H,
    ).json()
    print(f"  open by rule: {v['facets']['by_rule']}")
    print(f"  by status:    {v['facets']['by_status']}")
    total_open = sum(v["facets"]["by_rule"].values())
    check("violations listed with evidence", total_open >= 18,
          f"{total_open} open")
    sample = next((x for x in v["violations"]
                   if x["rule_key"] == "allergy_conflict"), None)
    if sample:
        ev = sample["evidence"]
        print(f"  R1 evidence: rx={ev.get('rx_id')} patient={ev.get('patient_id')} "
              f"{ev.get('generic_name')} ({ev.get('drug_class')}) vs "
              f"allergy {ev.get('substance')} [{ev.get('allergy_severity')}]")
        check("R1 evidence names the exact prescription and allergy",
              ev.get("rx_id") == "RX-0001" and ev.get("substance") == "Penicillin")

    head("7", "A human dispositions one — Colistin's mg-vs-million-units")
    colist = next((x for x in v["violations"]
                   if x["rule_key"] == "dose_within_max"
                   and x["evidence"].get("drug_code") == "COLIST-1MU"), None)
    if check("the COLIST 'breach' is present to adjudicate", colist is not None):
        r = cl.post(
            f"{B}/violations/{colist['id']}:adjudicate", headers=H,
            json={"status": "data_error",
                  "note": "Colistin is dosed in million units (1 MU ≈ 80 mg "
                          "CBA); the EHR records the field as mg. Unit "
                          "mismatch in the source, not an overdose. Data-"
                          "quality fix raised with the EHR team."},
        )
        check("adjudicated as data_error with rationale", r.status_code < 300,
              "" if r.status_code < 300 else _err(r))

    head("8", "Coverage — what this product's rules can and cannot prove")
    cov = cl.get(
        f"{B}/lakes/{lake_id}/rule-coverage?product_id={product_id}", headers=H,
    ).json()
    s = cov["summary"]
    print(f"  executable={s['executable']} patrolling={s['patrolling']} "
          f"answer_only={s['answer_only']} not_executable={s['not_executable']} "
          f"open_violations={s['open_violations']}")
    check("all five rules patrol", s["patrolling"] == 5, str(s))

    print(f"\n{'=' * 74}\n{len(PASSED)} passed · {len(FAILED)} failed"
          + (f"  → {FAILED}" if FAILED else "") + f"\n{'=' * 74}")
    return 1 if FAILED else 0


if __name__ == "__main__":
    raise SystemExit(main())
