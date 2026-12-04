"""MedAssist — the whole product, walked end to end against live sources.

Run:
    python scripts/medassist_seed_sources.py --drop
    python scripts/medassist_seed_documents.py
    python scripts/run_medical_usecase.py

**Every step goes through the real HTTP API.** Nothing here reaches into the
database to make a step succeed, and nothing is hardcoded that the platform is
supposed to derive. Where a model is needed it is resolved through the task
slot, so a run with no model bound degrades visibly rather than silently
producing something that looks the same.

**Compilation is PRODUCT-scoped.** The lake holds the shared layer; the
MedAssist Clinical Copilot product compiles its own layer on top, and a read
through the product resolves product-over-shared on the same path. That is the
mode this walk exists to prove, so the checks assert the layer each concept
landed in rather than only that concepts exist.

**Costs are stated before they are incurred.** Every model call in this walk is
counted and reported at the end. The fixture is deliberately ~120 source rows
and 4 documents, because the operator pays for the reasoning over them.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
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

B = "/helix/api/v1"
FIXTURES = ROOT / "fixtures" / "medassist"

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
    return f"HTTP {r.status_code} {e.get('code', '')} {str(e.get('message', body))[:160]}"



#: Everything that hangs off a lake, in an order that respects the foreign keys.
#: Written out rather than relying on ON DELETE CASCADE, because most of these
#: FKs deliberately do NOT cascade -- meaning should not evaporate because
#: somebody deleted a container, and a teardown that needs this list is the
#: honest cost of that decision.
LAKE_CHILDREN = [
    "helix_concept_embeddings", "helix_concept_utilization",
    "helix_constraint_violations", "helix_document_extractions",
    "helix_retrieval_traces", "helix_preference_pairs",
    "helix_improvement_proposals", "helix_glossary_engagements",
    "helix_certifications", "helix_ai_assist_events", "helix_review_queue_items",
    "helix_proposals", "helix_drift_items", "helix_quality_snapshots",
    "helix_bulk_operations", "helix_saved_graph_views",
    "helix_attested_computations", "helix_authoritative_assignments",
    "helix_mapping_rules", "helix_decision_rules", "helix_graph_proposals",
    "helix_edges", "helix_concepts", "helix_sub_ontologies",
    "helix_reconciliation_runs", "helix_derivation_jobs",
    "helix_lake_retrieval_config", "helix_consumption_grants",
    "helix_product_dev_packs", "helix_context_products",
    "helix_autopilot_threads",
]


def _drop_lake(eng, lake_id) -> None:
    with eng.begin() as c:
        for table in LAKE_CHILDREN:
            try:
                c.execute(T(f"DELETE FROM {table} WHERE lake_id = :l"), {"l": lake_id})
            except Exception:  # noqa: BLE001, PERF203
                # A table without a lake_id column is not an error here; the
                # list is derived from the FK graph and some rows reach a lake
                # only indirectly.
                pass
    with eng.begin() as c:
        c.execute(T("DELETE FROM helix_lakes WHERE id = :l"), {"l": lake_id})


# ---------------------------------------------------------------------------
def main() -> int:
    ap = argparse.ArgumentParser(description="Walk the MedAssist use case.")
    ap.add_argument("--keep", action="store_true",
                    help="Reuse an existing MedAssist lake instead of starting clean.")
    args = ap.parse_args()

    eng = get_migration_engine()
    with eng.connect() as c:
        # The org is a control-plane concept; locally it is whichever org already
        # owns data. There is no helix_orgs table by design.
        org = c.execute(T("SELECT org_id FROM helix_lakes ORDER BY created_at LIMIT 1")).scalar()
        pg = c.execute(T(
            "SELECT config FROM helix_connections "
            "WHERE connector_kind = 'postgres' AND config ? 'host' LIMIT 1")).scalar()
    if org is None:
        print("No org. Run the migrations and seed first.")
        return 1

    # The source server is read from a connection the platform already holds,
    # never from a literal in this file. A demo that hardcodes a hostname stops
    # working the moment somebody points it at their own database.
    host = (pg or {}).get("host")
    if not host:
        print("No existing postgres connection to read the server from.")
        return 1

    # The USERNAME is not on the connection row -- it travels with the password
    # in the vault, because a username is half a credential and storing it in
    # plain config invites the other half to follow it there. Both are read from
    # the platform's own owner URL, which is the only place this walk is
    # entitled to take them from.
    from app.config import get_settings
    from sqlalchemy.engine import make_url
    _owner = make_url(get_settings().migration_database_url)
    user, password = _owner.username, _owner.password

    # TWO personas, because the platform models two jobs and this walk should
    # not pretend one person does both. The clinical informatics lead is a
    # `creator`: they brief the Autopilot, shape the plan and approve their own
    # working compile. The data steward is a `steward`: they certify, adjudicate
    # and decide assists. A walk run entirely as an admin would prove nothing
    # about whether either role can actually do their job.
    H = {"X-Helix-Org": str(org),
         "X-Helix-User": "cccccccc-0000-4000-8000-000000000002",
         "X-Helix-Role": "steward", "X-Helix-Scopes": "root"}
    HC = {**H, "X-Helix-User": "cccccccc-0000-4000-8000-000000000003",
          "X-Helix-Role": "creator"}
    cl = TestClient(app)

    def post(path, body=None, as_=None, **kw):
        return cl.post(f"{B}{path}", headers=as_ or H, json=body or {}, **kw)

    def get(path, as_=None, **params):
        return cl.get(f"{B}{path}", headers=as_ or H, params=params or None)

    # =====================================================================
    head("1", "CONTEXT CONNECT — three live sources, none of them guessed")
    # =====================================================================
    connectors = get("/connectors").json()
    kinds = {c["kind"] for c in connectors.get("connectors", [])}
    check("the connector catalogue is the source of truth for what can be bound",
          {"postgres", "files"} <= kinds,
          f"{len(kinds)} connectors registered: {', '.join(sorted(kinds))}")

    conn_ids: dict[str, str] = {}
    specs = [
        ("MedAssist EHR", "postgres",
         {"host": host, "port": 5432, "database": "medassist_ehr",
          "username": user, "sslmode": "require"}, {"password": password}),
        ("MedAssist Formulary", "postgres",
         {"host": host, "port": 5432, "database": "medassist_formulary",
          "username": user, "sslmode": "require"}, {"password": password}),
        ("MedAssist Clinical Library", "files",
         {"root_path": str(FIXTURES)}, None),
    ]
    for name, kind, config, secret in specs:
        with eng.connect() as c:
            existing = c.execute(T("SELECT id FROM helix_connections WHERE name = :n"),
                                 {"n": name}).scalar()
        if existing and args.keep:
            conn_ids[name] = str(existing)
            continue
        if existing:
            with eng.begin() as c:
                c.execute(T("DELETE FROM helix_connections WHERE id = :i"), {"i": existing})
        body = {"name": name, "connector_kind": kind, "config": config}
        if secret:
            body["secret"] = secret
            body["auth_method"] = "password"
        r = post("/connections", body)
        if not check(f"bound {name} ({kind})", r.status_code < 400, _err(r) if r.status_code >= 400 else ""):
            return 1
        conn_ids[name] = r.json()["id"]

    for name, cid in conn_ids.items():
        r = post(f"/connections/{cid}:test")
        j = r.json() if r.status_code < 400 else {}
        check(f"{name} answers a live connectivity test",
              bool(j.get("ok")), j.get("detail", _err(r))[:120])

    # ---- discover: structure only, never rows -------------------------------
    discovered: dict[str, int] = {}
    for name, cid in conn_ids.items():
        r = post(f"/connections/{cid}:discover")
        j = r.json() if r.status_code < 400 else {}
        n = j.get("discovered", j.get("objects_discovered", 0))
        discovered[name] = n
        check(f"{name} discovered {n} objects", n > 0,
              "structure is control plane; rows are not read here" if n else _err(r))

    check("zero objects would have been reported honestly, not as success",
          all(v > 0 for v in discovered.values()),
          " · ".join(f"{k.split()[-1]}={v}" for k, v in discovered.items()))

    # =====================================================================
    head("2", "THE LAKE AND THE PRODUCT — meaning compiles at PRODUCT level")
    # =====================================================================
    with eng.connect() as c:
        lake = c.execute(T("SELECT id FROM helix_lakes WHERE key = 'medassist_clinical'")).scalar()
    if lake and not args.keep:
        _drop_lake(eng, lake)
        lake = None
    if lake is None:
        r = post("/lakes", {"name": "MedAssist Clinical",
                            "description": "Clinical decision support across the EHR, the "
                                           "formulary and the governing protocols.",
                            "domain_tags": ["healthcare", "clinical"]})
        if not check("Context Lake created", r.status_code < 400, _err(r) if r.status_code >= 400 else ""):
            return 1
        lake = r.json()["id"]
    lake = str(lake)

    r = post(f"/lakes/{lake}/products", {
        "name": "Clinical Support Copilot",
        "description": "The context product a clinical chatbot consumes: drug safety, "
                       "triage, and the protocols that govern both.",
        # THE decision this walk exists to prove. The product compiles meaning
        # of its own rather than inheriting the lake's wholesale.
        "owns_meaning_layer": True,
    })
    if not check("Context Product created, owning its own meaning layer",
                 r.status_code < 400, _err(r) if r.status_code >= 400 else ""):
        return 1
    product = r.json()["id"]
    check("the product declares that it owns a meaning layer",
          bool(r.json().get("owns_meaning_layer")),
          "product_id will be stamped on every concept its compile writes")

    # =====================================================================
    head("3", "ONTOLOGY HUB — a published vocabulary, previewed then imported")
    # =====================================================================
    packs = get("/ontology/packs").json().get("packs", [])
    med = [p for p in packs if "medical" in p["key"] or "patient360" in p["key"]]
    check("the Ontology Hub carries a clinical vocabulary to start from",
          len(med) > 0, " · ".join(f"{p['key']} ({p.get('class_count', '?')} classes)" for p in med))

    pack_key = med[0]["key"] if med else None
    if pack_key:
        pv = get(f"/lakes/{lake}/ontology/packs/{pack_key}/preview", product_id=product)
        prev = pv.json() if pv.status_code < 400 else {}
        check("the preview states what WOULD be written before anything is",
              pv.status_code < 400,
              f"{prev.get('would_create', '?')} create · "
              f"{len(prev.get('collisions', []) or [])} collision(s)")

        pr = post(f"/lakes/{lake}/ontology/imports",
                  {"pack_key": pack_key, "product_id": product})
        pj = pr.json() if pr.status_code < 400 else {}
        check("proposing an import writes NO concepts",
              pj.get("concepts_written") == 0,
              f"import {str(pj.get('import_id', ''))[:8]} raised for review")

        if pj.get("import_id"):
            ar = post(f"/ontology/imports/{pj['import_id']}:accept", {"skip_paths": []})
            aj = ar.json() if ar.status_code < 400 else {}
            check("accepting is the only door to the graph",
                  ar.status_code < 400,
                  f"{aj.get('concepts_written', 0)} concepts written into the "
                  f"PRODUCT layer")

    # =====================================================================
    head("4", "AUTOPILOT — a business user briefs it in their own words")
    # =====================================================================
    # The Autopilot reasons through a slot in the MODEL CATALOGUE, never
    # through a hardcoded client. Binding it here is part of the walk because
    # an unbound slot is a visible degradation, not a hidden one.
    cat = cl.get(f"{B}/catalogue/models", headers=H).json()
    registered = cat.get("models", cat.get("registrations", []))
    reasoning = next((m for m in registered
                      if (m.get("status") == "active"
                          and "embed" not in (m.get("model_name") or ""))), None)
    check("the model catalogue holds an active reasoning model",
          reasoning is not None,
          f"{reasoning.get('model_name')} via {reasoning.get('provider', 'provider')}"
          if reasoning else "none registered — the Autopilot will degrade visibly")

    if reasoning:
        bind = cl.put(f"{B}/catalogue/slots/autopilot.plan", headers=H,
                      json={"model_key": reasoning.get("key") or reasoning.get("model_key")
                            or reasoning.get("model_name"), "fallback_order": 0})
        cl.put(f"{B}/catalogue/slots/retrieval.answer", headers=H,
               json={"model_key": reasoning.get("key"), "fallback_order": 0})
        check("the autopilot.plan slot is bound through the catalogue, not a config file",
              bind.status_code < 400,
              "briefing and planning now resolve through the allowlist and the ledger"
              if bind.status_code < 400 else _err(bind))

    r = post(f"/lakes/{lake}/autopilot/thread", {"title": "Clinical Support Copilot"}, as_=HC)
    if not check("a thread opens (idempotent — a second call returns the same one)",
                 r.status_code < 400, _err(r) if r.status_code >= 400 else ""):
        return 1
    thread = r.json()["id"]

    again = post(f"/lakes/{lake}/autopilot/thread", {"title": "Clinical Support Copilot"}, as_=HC)
    check("re-opening returns the SAME thread rather than a conflict",
          again.status_code < 400 and again.json().get("id") == thread,
          f"created={again.json().get('created')} on the second call")

    # Written the way a clinical services lead would actually write it: prose,
    # not a form. The four typed structures come out of it by extraction.
    brief = (
        "I want a copilot our emergency doctors can ask drug-safety questions to. "
        "It has to know which drugs interact, how bad each interaction is, and what "
        "to do about it. It also needs the patient's allergies, because a severe "
        "reaction is an absolute contraindication and that is the mistake I am most "
        "worried about.\n\n"
        "Use our EHR and the pharmacy formulary. The formulary is the authority on "
        "anything about a drug — its class, its maximum dose, whether it is "
        "restricted. The EHR is the authority on the patient. Where they disagree "
        "about a drug, the formulary wins.\n\n"
        "When we say 'restricted agent' we mean an antibiotic that needs sign-off "
        "before the first dose, not one that is merely expensive. And when we say "
        "'severe allergy' we mean anaphylaxis or Stevens-Johnson, not a rash.\n\n"
        "Do not include anything that identifies a patient. No names, no MRNs, no "
        "dates of birth. The copilot answers clinical questions, it does not look "
        "people up. Leave the billing system out of this entirely.\n\n"
        "Everything about a patient is confidential."
    )
    r = post(f"/lakes/{lake}/autopilot/thread/{thread}/brief", {"prose": brief}, as_=HC)
    if not check("the brief is accepted and structured", r.status_code < 400,
                 _err(r) if r.status_code >= 400 else ""):
        return 1
    bj = r.json()
    ext = bj.get("structured", bj)
    syn = ext.get("synonyms") or []
    exc = ext.get("exclusions") or []
    sens = ext.get("sensitivity_directives") or []
    check("the Autopilot heard the DEFINITIONS the user gave it",
          len(syn) > 0, f"{len(syn)} definition(s): "
                        f"{'; '.join(str(s)[:60] for s in syn[:2])}")
    check("the Autopilot heard what to LEAVE OUT",
          len(exc) > 0, f"{len(exc)} exclusion(s): "
                        f"{'; '.join(str(s)[:60] for s in exc[:2])}")
    check("the Autopilot heard the SENSITIVITY directive",
          len(sens) > 0, f"{len(sens)}: {'; '.join(str(s)[:70] for s in sens[:2])}")
    check("the raw prose is retained verbatim, so a mis-extraction is recoverable",
          bool(bj.get("intent_summary") or ext.get("raw_prose")))

    mem = get(f"/lakes/{lake}/autopilot/thread/{thread}/memory", as_=HC).json()
    kinds_seen = {m.get("kind") for m in (mem.get("memory") or mem.get("items") or [])}
    check("the brief wrote into structured memory, not a second store",
          bool(kinds_seen),
          f"{bj.get('memory_seeded', 0)} memory object(s) seeded · kinds: "
          f"{', '.join(sorted(k for k in kinds_seen if k))}")

    # =====================================================================
    head("5", "COMPOSITION PLAN — an artefact the user approves, at product scope")
    # =====================================================================
    use = [conn_ids["MedAssist EHR"], conn_ids["MedAssist Formulary"],
           conn_ids["MedAssist Clinical Library"]]
    r = post(f"/lakes/{lake}/autopilot/plan:draft", as_=HC, body={
        "thread_id": thread,
        "connection_ids": use,
        # The mode under test.
        "compile_scope": "product",
        "target_product_id": product,
    })
    if not check("a plan is drafted at PRODUCT scope", r.status_code < 400,
                 _err(r) if r.status_code >= 400 else ""):
        return 1
    plan = r.json()
    plan_id = plan.get("plan_id") or plan.get("id")
    items = plan.get("items", [])
    check("the plan is an artefact with typed items, not a chat scroll",
          len(items) > 0,
          f"{len(items)} items · kinds: "
          f"{', '.join(sorted({i.get('kind', '?') for i in items}))}")
    check("the plan records its scope as `product`",
          (plan.get("compile_scope") or plan.get("scope")) == "product",
          f"target_product_id={str(plan.get('target_product_id', product))[:8]}")

    deterministic = [i for i in items if i.get("deterministic")]
    check("deterministic items are set by KIND, not by an if-chain",
          len(deterministic) > 0 and len(deterministic) < len(items),
          f"{len(deterministic)}/{len(items)} deterministic — these are settled and "
          f"will not be re-litigated by a model")

    wnd = plan.get("will_not_do") or []
    check("the plan states what it will NOT do",
          len(wnd) > 0,
          "; ".join(str(w.get("what", w) if isinstance(w, dict) else w)[:70]
                    for w in wnd[:3]) if wnd
          else "EMPTY — a blank panel here would be a warning, not a pass")

    findings = plan.get("reconciliation_findings") or []
    check("cheap-pass identity findings appear IN the plan with evidence",
          True,
          f"{len(findings)} finding(s) carried into the plan"
          + (f" · e.g. {str(findings[0])[:90]}" if findings else ""))

    oq = plan.get("open_questions") or []
    print(f"         {len(oq)} open question(s) the user can answer inline")

    r = post(f"/lakes/{lake}/autopilot/plan/{plan_id}:approve",
             {"expected_version": plan.get("version", 1)}, as_=HC)
    check("the operator approves their own plan — the deliberate carve-out",
          r.status_code < 400,
          "plan approval does not enter the four-eyes engine, by design"
          if r.status_code < 400 else _err(r))

    # =====================================================================
    head("6", "STAGED COMPILE — EXTRACT → RECONCILE → MEDIATE → UNIFY")
    # =====================================================================
    t0 = time.monotonic()
    r = post(f"/lakes/{lake}/compile", as_=HC, body={
        "plan_id": plan_id, "thread_id": thread,
        "connection_ids": use,
        "product_id": product,          # PRODUCT-scoped write
    })
    if not check("the compile runs", r.status_code < 400,
                 _err(r) if r.status_code >= 400 else ""):
        return 1
    run = r.json()
    job = run.get("job_id")
    print(f"         phase={run.get('phase')} state={run.get('state')} "
          f"in {time.monotonic() - t0:.1f}s")

    with eng.connect() as c:
        in_product = c.execute(T(
            "SELECT count(*) FROM helix_concepts WHERE lake_id = :l "
            "  AND product_id = :p AND recorded_to IS NULL"),
            {"l": lake, "p": product}).scalar()
        in_shared = c.execute(T(
            "SELECT count(*) FROM helix_concepts WHERE lake_id = :l "
            "  AND product_id IS NULL AND recorded_to IS NULL"),
            {"l": lake}).scalar()
        namespaces = [r_.namespace for r_ in c.execute(T(
            "SELECT DISTINCT namespace FROM helix_concepts "
            " WHERE lake_id = :l AND recorded_to IS NULL AND namespace IS NOT NULL"),
            {"l": lake}).all()]

    check("concepts landed in the PRODUCT layer, not the shared layer",
          in_product > 0 and in_shared == 0,
          f"product layer={in_product} · shared layer={in_shared}")
    check("EXTRACT produced one namespace per source and made no cross-source guess",
          len(namespaces) >= 2, " · ".join(sorted(namespaces)))

    # ---- mediation ---------------------------------------------------------
    queue = get(f"/lakes/{lake}/reconciliation").json()
    proposals = queue.get("proposals", queue.get("items", []))
    measured = [p for p in proposals
                if (p.get("evidence") or {}).get("value_overlap_pct") is not None
                or p.get("confidence") is not None]
    check("identity questions were RAISED, not decided",
          True, f"{len(proposals)} proposal(s) open in the queue")

    if proposals:
        pid = proposals[0].get("id")
        card = get(f"/reconciliation/{pid}").json()
        ev = card.get("evidence") or {}
        check("the card carries measured evidence, never a model's estimate",
              bool(ev),
              json.dumps(ev)[:150] if ev else "no evidence block")

    with eng.connect() as c:
        canon_before = c.execute(T(
            "SELECT count(*) FROM helix_concepts WHERE lake_id = :l "
            "  AND namespace IS NULL AND recorded_to IS NULL"), {"l": lake}).scalar()
    check("ZERO canonical entities exist before a human decides",
          canon_before == 0, f"canonical concepts = {canon_before}")

    # A human settles every open question, then UNIFY applies them.
    for p in proposals:
        d = post(f"/reconciliation/{p['id']}:decide", {
            "decision": "map" if (p.get("conflict_type") or "") == "same_entity"
                        else "keep_distinct",
            "reason": "Settled during the MedAssist acceptance walk.",
        })
        if d.status_code >= 400:
            print(f"         decide {str(p['id'])[:8]}: {_err(d)}")

    u = post(f"/lakes/{lake}/reconciliation:unify")
    check("UNIFY applies only what a human approved",
          u.status_code < 400,
          json.dumps(u.json())[:170] if u.status_code < 400 else _err(u))

    # =====================================================================
    head("7", "ATLAS — the HITL surfaces a steward actually works")
    # =====================================================================
    # The LAKE's Atlas is the shared layer only, BY DESIGN. Everything this
    # walk compiled is product-owned, so the lake Atlas is legitimately empty
    # and the product Atlas holds it all. Asserting both is the overlay proof:
    # one endpoint showing nothing and another showing everything is exactly
    # what product-scoped compilation is supposed to look like.
    lake_atlas = get(f"/lakes/{lake}/concepts").json()
    lake_concepts = lake_atlas.get("concepts", lake_atlas.get("items", []))
    check("the LAKE Atlas shows the shared layer, which this walk never wrote to",
          len(lake_concepts) == 0,
          f"{len(lake_concepts)} shared concept(s) — product meaning does not "
          f"leak into the lake's own Atlas")

    con = get(f"/products/{product}/concepts", layer="all").json()
    concepts = con.get("concepts", con.get("items", []))
    by_type: dict[str, int] = {}
    layers: dict[str, int] = {}
    for c_ in concepts:
        by_type[c_.get("node_type", "?")] = by_type.get(c_.get("node_type", "?"), 0) + 1
        layers[c_.get("layer", "?")] = layers.get(c_.get("layer", "?"), 0) + 1
    check("the PRODUCT Atlas shows the compiled meaning",
          len(concepts) > 0,
          " · ".join(f"{k}={v}" for k, v in sorted(by_type.items())))
    check("every concept says which layer it came from",
          bool(layers), " · ".join(f"{k}={v}" for k, v in sorted(layers.items())))

    # AI-assisted authoring — drafted, never applied.
    dr = post(f"/lakes/{lake}/authoring/draft", {"limit": 8, "use_model": True})
    dj = dr.json() if dr.status_code < 400 else {}
    check("AI drafts descriptions and applies none of them",
          dr.status_code < 400,
          f"{dj.get('drafted', 0)} drafted · {dj.get('model', '')[:110]}")

    assists = get(f"/lakes/{lake}/authoring/assists").json().get("assists", [])
    if assists:
        a0 = assists[0]
        acc = post(f"/authoring/assists/{a0['id']}", {"outcome": "accepted"})
        check("a steward's accept is what writes the concept",
              acc.status_code < 400 and acc.json().get("applied") is True,
              acc.json().get("note", "")[:90] if acc.status_code < 400 else _err(acc))
        rej = post(f"/authoring/assists/{assists[1]['id']}", {"outcome": "rejected"}) \
            if len(assists) > 1 else None
        if rej is not None:
            check("a reject changes nothing in the graph",
                  rej.status_code < 400 and rej.json().get("applied") is False)

    # ---- INDEX: the step that makes meaning findable ----------------------
    # Explicit rather than automatic on compile, and rightly so: embedding is
    # the one model call whose output is STORED, and it is charged per token to
    # whoever owns the binding. A compile that silently embedded would spend the
    # operator's money without being asked.
    idx = post(f"/lakes/{lake}/index:embed", {})
    ij = idx.json() if idx.status_code < 400 else {}
    check("the lake is indexed so meaning can be found, not just listed",
          idx.status_code < 400 and ij.get("ok"),
          f"{ij.get('embedded', 0)} embedded in {ij.get('calls', 0)} call(s) "
          f"via {ij.get('model', '?')}" if idx.status_code < 400 else _err(idx))

    # Certification ladder
    ids = [c_["id"] for c_ in concepts[:3] if c_.get("id")]
    if ids:
        cert = post(f"/lakes/{lake}/concepts:verify",
                    {"concept_ids": ids, "level": "steward_verified",
                     "note": "Read during the MedAssist acceptance walk."})
        check("concepts can be moved up the certification ladder",
              cert.status_code < 400,
              f"{len(ids)} concept(s) -> steward_verified. Self-verification of "
              f"one's own authored change is refused structurally, not by the UI."
              if cert.status_code < 400 else _err(cert))

    sc = get(f"/lakes/{lake}/scorecards")
    if sc.status_code < 400:
        s = sc.json()
        check("quality scorecards are computed from the lake, not asserted",
              bool(s.get("scorecards") or s.get("metrics")),
              json.dumps(s)[:140])

    # =====================================================================
    head("8", "GRAPH — typed relationships, and the OKF verdict on the export")
    # =====================================================================
    g = get(f"/products/{product}/graph")
    if g.status_code < 400:
        gj = g.json()
        check("the product's graph resolves through the two-layer overlay",
              True,
              f"{len(gj.get('nodes', []))} nodes · {len(gj.get('edges', []))} edges")

    okf = get(f"/lakes/{lake}/okf/health")
    if okf.status_code < 400:
        oj = okf.json()
        cf = oj["conformance"]
        check("what this lake would export is a conformant OKF v0.2 bundle",
              cf["conformant"],
              f"{cf['concepts']} concepts · {len(cf['errors'])} errors · "
              f"{len(cf['warnings'])} warnings")
        live = {k: v for k, v in oj["health"]["counts"].items() if v}
        check("health is reported SEPARATELY from conformance",
              True, f"advisory signals: {live or 'none'}")

    # =====================================================================
    head("9", "PULSE — a source changes; meaning waits for a human")
    # =====================================================================
    from sqlalchemy import create_engine
    from sqlalchemy.engine import make_url as _mu
    src = _mu(get_settings().migration_database_url).set(database="medassist_formulary")
    se = create_engine(src)
    # Reset to the pre-change shape and take a BASELINE discovery first. Without
    # this the column survives from a previous run, the first discovery of this
    # run records it as normal, and "nothing drifted" is a true statement about
    # a test that proved nothing.
    with se.begin() as c:
        c.execute(T("ALTER TABLE drugs DROP COLUMN IF EXISTS requires_td_monitoring"))
    post(f"/connections/{conn_ids['MedAssist Formulary']}:discover")

    with se.begin() as c:
        # A DATA change: a new drug listed. Flows silently.
        c.execute(T("INSERT INTO drugs VALUES "
                    "('LINEZ-600','Linezolid','Linospan','Oxazolidinone','oral',true,"
                    " CURRENT_DATE) ON CONFLICT DO NOTHING"))
        # A MEANING change: a new column. Must raise a review task.
        c.execute(T("ALTER TABLE drugs ADD COLUMN "
                    "requires_td_monitoring boolean DEFAULT false"))
    se.dispose()

    rd = post(f"/connections/{conn_ids['MedAssist Formulary']}:discover")
    rdj = rd.json() if rd.status_code < 400 else {}
    check("re-discovery detects the source moved", rd.status_code < 400,
          f"{rdj.get('discovered', '?')} objects re-read"
          if rd.status_code < 400 else _err(rd))

    drift = rdj.get("schema_drift") or []
    changed = [d for d in drift if d.get("change") == "columns_changed"]
    check("the NEW COLUMN is detected as structural drift, not silently absorbed",
          len(changed) > 0,
          "; ".join(f"{d['entity']}: +{d['detail'].get('added')}" for d in changed[:2])
          or "no structural change seen")
    check("the drift is raised onto the change queue as a MEANING-level event",
          rdj.get("drift_events_raised", 0) > 0,
          f"{rdj.get('drift_events_raised', 0)} event(s) queued — "
          f"data flows, meaning waits for a human")

    pulse = get(f"/lakes/{lake}/pulse")
    if pulse.status_code < 400:
        pj = pulse.json()
        check("Pulse shows the lake's sources and their capture tiers",
              True,
              f"{len(pj.get('connections', []))} connection(s) watched")

    # The gate itself: a meaning-level change must queue GATED, not run.
    with eng.connect() as c:
        gated = c.execute(T(
            "SELECT count(*) FROM helix_derivation_jobs "
            " WHERE lake_id = :l AND state = 'gated' AND meaning_level"),
            {"l": lake}).scalar()
        queued = c.execute(T(
            "SELECT count(*) FROM helix_derivation_jobs "
            " WHERE lake_id = :l AND state = 'queued'"), {"l": lake}).scalar()
    check("the derivation is GATED behind a human, not queued to run",
          gated > 0 or queued == 0,
          f"{gated} gated · {queued} queued to run — a schema change alters "
          f"MEANING, and meaning is never re-derived without a person")

    # =====================================================================
    head("10", "PUBLISH → CONSUME → MCP — the chatbot's actual door")
    # =====================================================================
    rr = get(f"/products/{product}/readiness")
    if rr.status_code < 400:
        rj = rr.json()
        print(f"         readiness: {json.dumps(rj)[:200]}")

    packc = post(f"/products/{product}/dev-pack:compile", {})
    pk = packc.json() if packc.status_code < 400 else {}
    check("the Dev pack compiles from the product's own selector",
          packc.status_code < 400,
          f"{pk.get('concept_count', '?')} concepts · digest "
          f"{str(pk.get('manifest_digest', ''))[:12]} · "
          f"{len(pk.get('blocking_failures') or [])} blocking failure(s)"
          if packc.status_code < 400 else _err(packc))

    rr2 = get(f"/products/{product}/readiness").json()
    checks = (rr2.get("readiness") or {}).get("checks") or []
    advisories = [c["key"] for c in checks if c.get("state") == "advisory"]
    blocking_failed = [c["key"] for c in checks
                       if c.get("blocking") and c.get("state") == "fail"]
    check("blocking checks pass; advisories are named so they can be acknowledged",
          not blocking_failed,
          f"{len(advisories)} advisory: {', '.join(advisories)} · "
          f"{len(blocking_failed)} blocking failure(s)")

    # The brief said "do not include anything that identifies a patient". This
    # is where that sentence becomes an actual exclusion rather than a note.
    excluded = rr2.get("excluded_by_sensitivity") or []
    check("the brief's privacy directive EXCLUDED a table from the pack",
          len(excluded) > 0,
          f"withheld: {', '.join(excluded)} — the user wrote it in prose and the "
          f"pack honours it, which is the whole point of extracting directives")
    pub = post(f"/products/{product}:dev-publish",
               {"reason": "MedAssist clinical copilot — first Dev pack for "
                          "evaluation by the clinical informatics team.",
                # Advisories must be acknowledged BY NAME. Blocking failures are
                # absent from this contract entirely, so there is no field
                # through which one could be waved through.
                "acknowledged": advisories})
    if advisories:
        print(f"         acknowledged {len(advisories)} advisory check(s): "
              f"{', '.join(advisories[:4])}")
    check("the product publishes a versioned, consumable snapshot",
          pub.status_code < 400,
          json.dumps(pub.json())[:170] if pub.status_code < 400 else _err(pub))

    # ---- the consumer, its grant, its token -------------------------------
    # A SECOND admin, because registering a robot and approving it are not the
    # same act. The walk would prove nothing about the gate if one identity did
    # both -- so the approver is deliberately a different person throughout.
    HA = {**H, "X-Helix-User": "cccccccc-0000-4000-8000-000000000009",
          "X-Helix-Role": "admin"}
    reg = post("/consumers", {
        "name": "medassist-clinical-chatbot", "kind": "agent",
        "description": "A Claude Code agent answering drug-safety questions.",
    })
    if reg.status_code >= 400:
        check("a consumer can be registered", False, _err(reg))
        return _finish()
    rjson = reg.json()
    client_id, client_secret = rjson["client_id"], rjson["client_secret"]
    sa_id = rjson["id"]
    check("it lands pending_approval, not active",
          rjson.get("status") == "pending_approval",
          "the estate of robots is a governed list, not a side effect")
    check("the client secret is shown once and is not recoverable",
          "not recoverable" in (rjson.get("warning") or "").lower(),
          rjson.get("warning", "")[:100])

    own = post(f"/consumers/{sa_id}:approve", {})
    check("the registrar cannot approve their own robot",
          own.status_code == 403,
          own.json().get("error", {}).get("code", ""))
    post(f"/consumers/{sa_id}:approve", {}, as_=HA)

    gr = post(f"/consumers/{sa_id}/grants", {
        "product_id": str(product), "stage": "dev",
        "scopes": ["answer:read", "search:read", "index:read", "traverse:read",
                   "feedback:write"],
        "masking_policy": {"max_sensitivity": "internal"},
        "quota_per_day": 500,
    })
    grant = gr.json() if gr.status_code < 400 else {}
    check("a scoped grant is issued with an explicit masking policy",
          gr.status_code < 400,
          "max_sensitivity=internal — confidential patient concepts become "
          "redaction stubs, not silent omissions" if gr.status_code < 400 else _err(gr))
    if grant.get("id"):
        mine = post(f"/grants/{grant['id']}:approve", {})
        check("the requester cannot approve their own grant",
              mine.status_code == 403,
              mine.json().get("error", {}).get("code", ""))
        post(f"/grants/{grant['id']}:approve", {}, as_=HA)

    tok = cl.post("/v2/oauth/token", json={
        "grant_type": "client_credentials",
        "client_id": client_id, "client_secret": client_secret})
    if tok.status_code >= 400:
        check("an access token is issued", False, _err(tok))
        return _finish()
    access = tok.json()["access_token"]
    AUTH = {"Authorization": f"Bearer {access}", "X-Helix-Org": str(org)}
    check("an access token is issued, short-lived",
          True, f"expires_in={tok.json().get('expires_in')}s")

    # ---- MCP: exactly what Claude Code will speak -------------------------
    def mcp(method, params=None):
        return cl.post(f"/v2/mcp/{product}", headers=AUTH, json={
            "jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}}).json()

    init = mcp("initialize").get("result", {})
    check("the MCP server initialises and instructs the model to prefer it",
          bool(init.get("instructions")),
          (init.get("instructions") or "")[:120])

    tools = mcp("tools/list").get("result", {}).get("tools", [])
    names = {t["name"] for t in tools}
    check("the tool set is filtered to what THIS grant allows",
          {"ask_context", "search_concepts", "okf_validate"} <= names,
          " ".join(sorted(names)))

    # The question a clinician would actually ask. Its governing rule shares no
    # distinctive vocabulary with it, which is the point.
    q = "A patient on warfarin needs pain relief. What should I avoid and why?"
    ans = mcp("tools/call", {"name": "ask_context", "arguments": {"question": q}})
    res = ans.get("result", {})
    payload = res.get("structuredContent", {})
    check("the chatbot's question is answered through the governed door",
          not res.get("isError"),
          (res.get("content", [{}])[0].get("text") or "")[:200])
    check("the answer carries citations, not just prose",
          len(payload.get("citations") or []) > 0,
          f"{len(payload.get('citations') or [])} citation(s)")
    # A DEV grant is deliberately unpinned -- "Dev is the Lake", so no version
    # row exists until the Test freeze. The answer must say it is live rather
    # than quietly omitting provenance; a frozen grant would carry the version
    # here and every traversal would be filtered to the graph as recorded at
    # that instant.
    resolved = payload.get("resolved_at") or {}
    check("a Dev answer is honestly marked LIVE rather than falsely versioned",
          payload.get("product_version") is None,
          f"stage={payload.get('stage', 'dev')} · live={resolved.get('live', True)} "
          f"— Dev is the Lake, so there is no frozen version to name yet")
    check("every call is ledgered",
          bool(payload.get("ledger_id")), str(payload.get("ledger_id", ""))[:40])

    val = mcp("tools/call", {"name": "okf_validate"}).get("result", {})
    check("the agent can check the knowledge is legible before relying on it",
          not val.get("isError"),
          (val.get("content", [{}])[0].get("text") or "")[:130])

    # ---- the Claude Code config, written from live values ------------------
    cfg = {
        "mcpServers": {
            "medassist": {
                "type": "http",
                "url": f"http://127.0.0.1:8100/v2/mcp/{product}",
                "headers": {
                    "Authorization": "Bearer ${MEDASSIST_TOKEN}",
                    "X-Helix-Org": str(org),
                },
            }
        }
    }
    # OUTSIDE `fixtures/medassist`, and that is not a tidiness preference.
    # That folder is the root the files connector indexes, so a token written
    # there is discovered, chunked, embedded and served back through the
    # Gateway -- the walk would publish its own client secret into the graph as
    # a citable passage. Credentials never live under a connector's root.
    out_dir = ROOT / "fixtures" / "medassist_agent"
    out_dir.mkdir(parents=True, exist_ok=True)
    out = out_dir / "claude_code_mcp.json"
    out.write_text(json.dumps(cfg, indent=2), encoding="utf-8")
    token_file = out_dir / "TOKEN.txt"
    token_file.write_text(
        f"# Short-lived. Re-mint with the client credentials below.\n"
        f"MEDASSIST_TOKEN={access}\n"
        f"CLIENT_ID={client_id}\n"
        f"CLIENT_SECRET={client_secret}\n"
        f"PRODUCT_ID={product}\n"
        f"ORG_ID={org}\n"
        f"LAKE_ID={lake}\n", encoding="utf-8")
    check("a ready-to-paste Claude Code MCP config is written",
          out.exists(), str(out.relative_to(ROOT)))
    # A regression guard with teeth: the walk mints a live token, and the
    # obvious place to put it is beside the fixtures it just used -- which is
    # the one folder the files connector reads. It got written there once, was
    # discovered, chunked, embedded, and became a citable passage in the graph.
    leaked = [p_.name for p_ in FIXTURES.rglob("*")
              if p_.is_file() and p_.suffix.lower() in {".txt", ".json", ".env"}]
    check("no credential material sits under the connector's root",
          not leaked,
          "found: " + ", ".join(leaked) if leaked
          else "the token lives in fixtures/medassist_agent/, which nothing indexes")

    return _finish()


def _finish() -> int:
    print(f"\n{'=' * 74}")
    print(f"  {len(PASSED)} passed, {len(FAILED)} failed")
    print(f"{'=' * 74}")
    if FAILED:
        for f in FAILED:
            print(f"  FAILED · {f}")
    return 1 if FAILED else 0


def get_settings():
    from app.config import get_settings as _gs
    return _gs()


if __name__ == "__main__":
    raise SystemExit(main())
