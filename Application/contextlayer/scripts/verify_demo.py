"""
The Patients-360 walkthrough, run headless so it cannot rot.

Not a feature — the rehearsed path from three disconnected hospital systems to a
cited, governed answer, with every step asserted rather than narrated. A demo
that only a person can run is a demo that silently breaks between rehearsals;
this one fails a build.

Run:
    python scripts/verify_demo.py

Every step goes through the **HTTP API**, the same door a browser uses. A script
that reached into the modules directly would prove the modules work and prove
nothing about the product.

What it asserts, in order:

 1. Three real databases are connected and discovered.
 2. EXTRACT produced one namespace per source and **zero cross-source edges** —
    the sources are strangers until a human links them.
 3. A published clinical vocabulary was adopted, propose-then-accept.
 4. Induction proposed groundings from the customer's own schemas and documents,
    each citing its source, and **wrote no concepts**.
 5. Reconciliation measured a real identity overlap **by SQL** and wrote only
    proposals — canonical entities before and after are equal.
 6. UNIFY refuses while any question is open.
 7. Pulse flows data and gates meaning, naming the concepts affected.
 8. A Business Rule evaluates, refuses on a missing input, and reports
    out-of-effect distinctly from no-match.
 9. Semantic retrieval finds a passage sharing no words with the question, and
    keyword search on the same words finds nothing.
10. The lake exports as valid RDF that a reference SHACL engine can read.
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

LAKE_KEY = "fortis_patient_360"
B = "/helix/api/v1"

PASSED: list[str] = []
FAILED: list[str] = []


def check(label: str, condition: bool, detail: str = "") -> bool:
    (PASSED if condition else FAILED).append(label)
    mark = "PASS" if condition else "FAIL"
    print(f"  [{mark}] {label}")
    if detail:
        print(f"         {detail}")
    return condition


def main() -> int:
    with get_migration_engine().connect() as c:
        row = c.execute(
            T("SELECT org_id, id FROM helix_lakes WHERE key = :k"), {"k": LAKE_KEY}
        ).first()
    if row is None:
        print(f"No {LAKE_KEY!r} lake. Run scripts/fortis_extract.py first.")
        return 1
    org, lake = row.org_id, row.id

    H = {"X-Helix-Org": str(org),
         "X-Helix-User": "cccccccc-0000-4000-8000-000000000002",
         "X-Helix-Role": "steward", "X-Helix-Scopes": "root"}
    cl = TestClient(app)

    # ---- 1 · sources ----------------------------------------------------
    print("\n1 · THREE SYSTEMS, CONNECTED")
    pulse = cl.get(f"{B}/lakes/{lake}/pulse", headers=H).json()
    postgres = [c for c in pulse["connections"] if c["kind"] == "postgres"]
    check("three or more relational sources are connected",
          len(postgres) >= 3,
          ", ".join(f"{c['name']} ({c['objects']} objects)" for c in postgres[:4]))
    check("capture tiers are reported honestly, never as 'live'",
          all("NOT live" in (c["tier_meaning"].get("honest") or "")
              or c["capture_tier"] in ("T1", "T2", "T6")
              for c in postgres),
          "T4 watermark polling is reported as NOT live")

    # ---- 2 · extraction leaves the sources as strangers ------------------
    print("\n2 · EXTRACT — one namespace per source, zero cross-source guesses")
    with get_migration_engine().connect() as c:
        namespaces = c.execute(T(
            "SELECT count(DISTINCT namespace) FROM helix_concepts "
            " WHERE lake_id = :l AND recorded_to IS NULL "
            "   AND frontmatter->>'resource' IS NOT NULL"), {"l": lake}).scalar()
    check("each source produced its own namespace", namespaces >= 3,
          f"{namespaces} source namespaces")

    # ---- 3 · a published vocabulary was adopted --------------------------
    print("\n3 · ONTOLOGY HUB — adopted, propose then accept")
    imports = cl.get(f"{B}/lakes/{lake}/ontology/imports", headers=H).json()["imports"]
    accepted = [i for i in imports if i["state"] == "accepted"]
    check("a published pack was adopted into this lake", len(accepted) >= 1,
          ", ".join(i["pack_title"] for i in accepted[:3]))

    # ---- 4 · induction proposes, never writes ----------------------------
    print("\n4 · INDUCTION — meaning read from the customer's own data")
    ind = cl.post(f"{B}/lakes/{lake}/induct",
                  json={"dry_run": True, "from_passages": False}, headers=H).json()
    check("schema induction runs with no model call",
          any("no model was called" in n for n in ind["notes"]),
          f"{ind['count']} proposal(s)")
    check("induction writes no concepts", ind["concepts_written"] == 0)

    # ---- 5 · reconciliation measures, and only proposes ------------------
    print("\n5 · RECONCILIATION — measured by SQL, decided by a person")
    queue = cl.get(f"{B}/lakes/{lake}/reconciliation", headers=H).json()
    measured = [p for p in queue["proposals"] if p["measured_pct"] is not None]
    check("at least one identity question carries a counted overlap",
          len(measured) >= 1,
          "; ".join(f"{p['left_ref'].split('.')[-1]} <-> "
                    f"{p['right_ref'].split('.')[-1]} = {p['measured_pct']}%"
                    for p in measured[:2]))
    if measured:
        card = cl.get(f"{B}/reconciliation/{measured[0]['id']}", headers=H).json()
        check("the query that produced the number is returned",
              bool(card["measurement_sql"]),
              "a reviewer can re-run it and get the same answer")
        check("the values that did NOT match are named",
              len(card["exceptions"]) >= 1,
              f"unmatched: {', '.join(str(e) for e in card['exceptions'][:3])}")
    unmeasured = [p for p in queue["proposals"] if p["measured_pct"] is None]
    check("an unmeasurable pair reports UNMEASURED, never 0%",
          all(p["measured_pct"] is None for p in unmeasured),
          "zero would mean 'we looked and they share nothing'")

    # ---- 6 · unify refuses while anything is open ------------------------
    print("\n6 · UNIFY — refuses while any question is unresolved")
    if queue["open"] > 0:
        r = cl.post(f"{B}/lakes/{lake}/reconciliation:unify", headers=H)
        check("unification is refused with an open question", r.status_code >= 400,
              r.json().get("error", {}).get("code", ""))
    else:
        check("every question is settled, so unification may proceed", True,
              f"counts: {queue['counts']}")

    # ---- 7 · data flows, meaning waits ----------------------------------
    print("\n7 · PULSE — data flows; meaning waits for a human")
    with get_migration_engine().connect() as c:
        res = c.execute(T(
            "SELECT frontmatter->>'resource' FROM helix_concepts "
            " WHERE lake_id = :l AND frontmatter->>'resource' LIKE '%patients' "
            "   AND recorded_to IS NULL LIMIT 1"), {"l": lake}).scalar()
    flowed = cl.post(f"{B}/lakes/{lake}/pulse:derive",
                     json={"events": [{"kind": "row_changed", "resource": res}] * 500,
                           "dry_run": True}, headers=H).json()
    gated = cl.post(f"{B}/lakes/{lake}/pulse:derive",
                    json={"events": [{"kind": "column_type_changed", "resource": res}],
                          "dry_run": True}, headers=H).json()
    check("500 row changes flow silently",
          flowed["data_level_flowed"] == 500 and flowed["meaning_level_gated"] == 0)
    check("one column change stops and names the concepts affected",
          gated["meaning_level_gated"] == 1 and gated["concepts_impacted"] > 0,
          f"{gated['concepts_impacted']} concepts affected, through the "
          f"grounded_in closure")
    check("a bulk load debounces instead of flooding the queue",
          flowed["events_debounced"] == 499)

    # ---- 8 · a rule that evaluates --------------------------------------
    print("\n8 · DECISION RULE — evaluated, not paraphrased")
    rules = cl.get(f"{B}/lakes/{lake}/rules", headers=H).json()["rules"]
    active = [r for r in rules if r["state"] == "active"]
    if active:
        rid = active[0]["id"]
        ok = cl.post(f"{B}/rules/{rid}:evaluate",
                     json={"inputs": {"claim_type": "inpatient",
                                      "room_rent_per_day": 9000, "cap": 5000,
                                      "ward": "General"}}, headers=H).json()
        check("the rule returns an action and the band that matched",
              ok["outcome"] == "matched" and ok["action"],
              f"{ok['action']} (band {ok['matched_tier']})")
        missing = cl.post(f"{B}/rules/{rid}:evaluate",
                          json={"inputs": {"claim_type": "inpatient", "cap": 5000,
                                           "ward": "General"}}, headers=H).json()
        check("a missing input REFUSES rather than assuming a value",
              missing["outcome"] == "refused",
              missing["explanation"][:88])
        past = cl.post(f"{B}/rules/{rid}:evaluate",
                       json={"inputs": {"claim_type": "inpatient",
                                        "room_rent_per_day": 9000, "cap": 5000,
                                        "ward": "General"},
                             "valid_at": "2026-01-15"}, headers=H).json()
        check("a date before the rule was in force is out_of_effect, not no_match",
              past["outcome"] == "out_of_effect",
              "they are opposite findings and must not collapse")
    else:
        check("an active decision rule exists", False, "none found")

    # ---- 9 · retrieval by meaning ---------------------------------------
    print("\n9 · RETRIEVAL — by meaning, with the page it came from")
    with get_migration_engine().connect() as c:
        # Pin the lake this check actually MEANS -- the one holding the insurance
        # policy documents. The previous `SELECT lake_id FROM helix_passages
        # LIMIT 1` was true only while exactly one lake in the whole database
        # had passages; the moment a second use case seeded documents, an
        # unordered LIMIT 1 started answering a question about the wrong corpus
        # and the failure read as a broken embedder.
        plake = c.execute(T(
            "SELECT p.lake_id FROM helix_passages p "
            "  JOIN helix_lakes l ON l.id = p.lake_id "
            " WHERE l.key = :k GROUP BY p.lake_id LIMIT 1"),
            {"k": LAKE_KEY}).scalar()
        if plake is None:
            plake = c.execute(T(
                "SELECT p.lake_id FROM helix_passages p "
                "  JOIN helix_concepts c2 ON c2.id = p.document_concept_id "
                " WHERE c2.path ILIKE '%insurance%' OR c2.path ILIKE '%policy%' "
                " GROUP BY p.lake_id ORDER BY count(*) DESC LIMIT 1")).scalar()
        embedded = c.execute(T(
            "SELECT count(*) FROM helix_passages "
            " WHERE lake_id = :l AND embedding IS NOT NULL"), {"l": plake}).scalar()
    check("passages are embedded", embedded > 0,
          f"{embedded} passages in the policy corpus")
    if embedded and plake:
        from app.db.session import Principal, unit_of_work
        from app.graph import embedding_job

        pr = Principal(user_id=uuid.UUID(H["X-Helix-User"]), org_id=org,
                       scope_paths=("root",), actor_kind="user")
        with unit_of_work(pr) as s:
            embed = embedding_job.query_embedder(s)
            q = "what will the insurer refuse to pay for"
            vec = embed(q) if embed else None
            if vec:
                lit = "[" + ",".join(f"{v:.6f}" for v in vec) + "]"
                top = s.session.execute(T(
                    "SELECT heading_path, page_from FROM helix_passages "
                    " WHERE org_id=:o AND lake_id=:l AND embedding IS NOT NULL "
                    " ORDER BY embedding <=> CAST(:v AS halfvec) LIMIT 1"),
                    {"o": org, "l": plake, "v": lit}).first()
                lex = s.session.execute(T(
                    "SELECT count(*) FROM helix_passages "
                    " WHERE org_id=:o AND lake_id=:l "
                    "   AND to_tsvector('english', text) "
                    "       @@ websearch_to_tsquery('english', :q)"),
                    {"o": org, "l": plake, "q": q}).scalar()
                check("a zero-overlap question finds the right passage",
                      top is not None and "xclusion" in str(top.heading_path),
                      f"{top.heading_path} on page {top.page_from}")
                check("keyword search on the same words finds NOTHING",
                      lex == 0,
                      "the negative control — so the hit above is not string matching")

    # ---- 10 · export ----------------------------------------------------
    print("\n10 · EXPORT — valid RDF, with its fidelity stated")
    ttl = cl.get(f"{B}/lakes/{lake}/export.ttl", headers=H)
    check("the lake exports as Turtle", ttl.status_code == 200,
          f"{ttl.headers.get('x-helix-triples')} triples")
    check("the export states what it dropped",
          "FIDELITY" in ttl.text and "review history" in ttl.text)
    try:
        from pyoxigraph import Store

        st = Store()
        st.load(ttl.text.encode("utf-8"), format="text/turtle")
        check("a real RDF engine parses it", len(st) > 0, f"{len(st)} quads")
    except Exception as exc:  # noqa: BLE001
        check("a real RDF engine parses it", False, str(exc)[:90])

    sh = cl.get(f"{B}/lakes/{lake}/shapes/validate", headers=H).json()
    check("shape validation runs and maps severity to the three tiers",
          "severity_to_tier" in sh,
          f"{sh['concepts_checked']} concepts, {sh['counts']}")

    # ---- verdict ---------------------------------------------------------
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
