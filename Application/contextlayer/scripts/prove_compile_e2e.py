"""Prove the Compose path end to end — the segment that got stuck at MEDIATE.

Drives the exact HTTP endpoints the UI drives, over the wire, against the live
server: thread -> brief -> draft plan (LLM) -> approve -> compile (detached)
-> poll to the MEDIATE pause -> decide every identity question -> resume ->
poll to UNIFY/done -> verify concepts written -> index (embed).

Prints every state transition so a stall is visible at the exact step it
happens. Uses a throwaway lake+product on the existing medassist connections,
so it never touches real work and can be re-run.

    python scripts/prove_compile_e2e.py
"""

from __future__ import annotations

import sys
import time

import requests

B = "http://127.0.0.1:8100/helix/api/v1"
H = {
    "X-Helix-Org": "aaaaaaaa-0000-4000-8000-000000000001",
    "X-Helix-User": "cccccccc-0000-4000-8000-000000000003",
    "X-Helix-Role": "creator",
    "X-Helix-Scopes": "root",
    # Point-of-use model choice for REASONING tasks (plan/extraction/naming).
    # Embedding deliberately carries no override — it resolves the sole
    # registered embedding model on its own, which is what a CLI caller wants.
    "X-Helix-Model": "gptmodel",
}
# Embedding must NOT inherit the chat-model override, or it tries to embed with
# a chat model. A header-free copy lets the sole-embedding-model fallback win.
H_EMBED = {k: v for k, v in H.items() if k != "X-Helix-Model"}
ADMIN = {**H, "X-Helix-User": "cccccccc-0000-4000-8000-000000000009", "X-Helix-Role": "admin"}
SUFFIX = str(int(time.time()))[-4:]


def jp(r):
    try:
        return r.json()
    except Exception:  # noqa: BLE001
        return {"_status": r.status_code, "_text": r.text[:200]}


def step(msg):
    print(f"\n>> {msg}")


def main() -> int:
    conns = requests.get(f"{B}/connections", headers=H, timeout=20).json()
    conns = conns.get("connections", conns if isinstance(conns, list) else [])
    ids = [c["id"] for c in conns]
    print(f"connections: {[(c['name'], c['connector_kind']) for c in conns]}")
    if len(ids) < 2:
        print("Need the medassist connections bound first."); return 1

    step(f"create throwaway lake + product (OKF)  suffix={SUFFIX}")
    lake = requests.post(f"{B}/lakes", headers=H, json={
        "name": f"ProveCompile {SUFFIX}",
        "description": "Throwaway lake to prove the MEDIATE->UNIFY->index path.",
    }, timeout=30).json()
    lid = lake.get("id") or lake.get("lake", {}).get("id")
    requests.put(f"{B}/lakes/{lid}/sources", headers=H, json={"connection_ids": ids}, timeout=30)
    prod = requests.post(f"{B}/lakes/{lid}/products", headers=H, json={
        "name": f"ProveProduct {SUFFIX}", "owns_meaning_layer": True,
        "description": "Throwaway product.",
    }, timeout=30).json()
    pid = prod.get("id") or prod.get("product", {}).get("id")
    requests.put(f"{B}/products/{pid}/sources", headers=H, json={"connection_ids": ids}, timeout=30)
    requests.patch(f"{B}/products/{pid}", headers=H, json={"compilation_method": "okf_files"}, timeout=30)
    print(f"   lake={lid[:8]} product={pid[:8]} method=okf_files")

    step("adopt the clinical vocabulary pack (so RECONCILE raises questions -> MEDIATE pauses)")
    imp = requests.post(f"{B}/lakes/{lid}/ontology/imports", headers=H,
                        json={"pack_key": "schemaorg_medical", "product_id": pid}, timeout=180).json()
    import_id = imp.get("id") or imp.get("import_id")
    if import_id:
        ra = requests.post(f"{B}/ontology/imports/{import_id}:accept", headers=H,
                           json={"skip_paths": []}, timeout=240).json()
        print(f"   pack adopted: {ra.get('concepts_written', '?')} concept(s)")
    else:
        print(f"   pack import: {str(imp)[:120]}")

    step("open thread + post brief")
    th = requests.post(f"{B}/lakes/{lid}/autopilot/thread", headers=H,
                       json={"product_id": pid}, timeout=30).json()
    tid = th.get("id") or th.get("thread", {}).get("id") or th.get("thread_id")
    brief = ("ClinicalDB1 is the EHR (patients, encounters, vitals, allergies, prescriptions). "
             "Clinical Db 2 is the formulary (drugs, dosing rules, interactions), authoritative for drugs. "
             "EHR drug_code and formulary agent_code are the same identifier under different names. "
             "The four documents are clinical policy. Model patients, encounters, prescriptions, drugs, vitals. "
             "Do not model billing or insurance.")
    rb = requests.post(f"{B}/lakes/{lid}/autopilot/thread/{tid}/brief", headers=H,
                       json={"prose": brief}, timeout=60)
    print(f"   brief: HTTP {rb.status_code}")

    step("draft the composition plan (LLM extraction + naming)")
    rp = requests.post(f"{B}/lakes/{lid}/autopilot/plan:draft", headers=H, json={
        "thread_id": tid, "connection_ids": ids,
        "compile_scope": "product", "target_product_id": pid,
    }, timeout=180)
    plan = jp(rp)
    plan_id = plan.get("id") or plan.get("plan", {}).get("id") or plan.get("plan_id")
    version = plan.get("version") or plan.get("plan", {}).get("version") or 1
    oqs = plan.get("open_questions") or plan.get("plan", {}).get("open_questions") or []
    print(f"   plan: HTTP {rp.status_code}  plan_id={str(plan_id)[:8]}  v{version}  "
          f"items={len(plan.get('items', plan.get('plan', {}).get('items', [])) or [])}  "
          f"open_questions={len(oqs)}")
    if not plan_id:
        print("   !! no plan id — cannot continue"); print(str(plan)[:400]); return 1

    # Open questions must be answered before approve — same as the Conversation
    # panel. Answer each with a short deterministic reply on the thread.
    for q in oqs:
        txt = q.get("question") or q.get("text") or ""
        ans = "rx_id is the grain." if "grain" in txt.lower() else "Proceed as drafted."
        requests.post(f"{B}/lakes/{lid}/autopilot/thread/{tid}/message", headers=H,
                      json={"prose": f"answering: {txt[:60]} — {ans}"}, timeout=30)
    if oqs:
        # Re-draft so the plan version reflects the answers, then re-read version.
        rp2 = requests.post(f"{B}/lakes/{lid}/autopilot/plan:draft", headers=H, json={
            "thread_id": tid, "connection_ids": ids,
            "compile_scope": "product", "target_product_id": pid,
        }, timeout=180)
        plan = jp(rp2)
        plan_id = plan.get("id") or plan.get("plan_id") or plan_id
        version = plan.get("version") or version + 1
        print(f"   re-drafted after answers: v{version}")

    step("approve the plan")
    ra = requests.post(f"{B}/lakes/{lid}/autopilot/plan/{plan_id}:approve", headers=H,
                       json={"expected_version": version}, timeout=30)
    body = jp(ra)
    print(f"   approve: HTTP {ra.status_code}  state={body.get('state')}  {str(body)[:120]}")
    if ra.status_code >= 400:
        # Version drift — read the live version and retry once.
        det = body.get("error", {}).get("details", {})
        actual = det.get("actual")
        if actual:
            ra = requests.post(f"{B}/lakes/{lid}/autopilot/plan/{plan_id}:approve", headers=H,
                               json={"expected_version": actual}, timeout=30)
            print(f"   approve retry @v{actual}: HTTP {ra.status_code}")

    step("compile (detached) — expect it to reach MEDIATE and pause")
    rc = requests.post(f"{B}/lakes/{lid}/compile?detach=true", headers=H, json={
        "plan_id": plan_id, "thread_id": tid, "product_id": pid, "connection_ids": ids,
    }, timeout=60)
    handle = jp(rc)
    job_id = handle.get("job_id") or handle.get("id") or handle.get("run_id")
    print(f"   compile: HTTP {rc.status_code}  job={str(job_id)[:8]}")

    def job_state():
        j = requests.get(f"{B}/jobs/{job_id}/events", headers=H, timeout=30).json()
        return j.get("job", {})

    step("poll to MEDIATE pause (or terminal)")
    last = -1
    for _ in range(120):
        j = job_state()
        ev = requests.get(f"{B}/jobs/{job_id}/events", headers=H,
                          params={"after_seq": last}, timeout=30).json().get("events", [])
        for e in ev:
            last = max(last, e.get("seq", last))
            tag = e.get("phase", "?")
            print(f"      [{e.get('seq'):>3}] {tag:<9} {str(e.get('message',''))[:96]}")
        st = j.get("state")
        if st in ("blocked", "succeeded", "failed", "completed"):
            print(f"   >>> job state: {st} @ {j.get('phase')}")
            break
        time.sleep(3)

    st = job_state().get("state")
    if st == "blocked":
        step("MEDIATE: decide every identity question (the fixed decide flow)")
        rec = requests.get(f"{B}/lakes/{lid}/reconciliation", headers=H, timeout=30).json()
        openp = [p for p in rec.get("proposals", []) if p.get("state") == "proposed"]
        print(f"   {len(openp)} open identity question(s)")
        for p in openp:
            cost = any(k in str(p.get("right_ref", "")).lower() for k in ("cost", "price"))
            decision = "keep_distinct" if cost else "map"
            rd = requests.post(f"{B}/reconciliation/{p['id']}:decide", headers=H,
                               json={"decision": decision,
                                     "reason": f"prove: {p.get('left_ref')} vs {p.get('right_ref')}"},
                               timeout=30)
            print(f"      {p.get('left_ref')} -> {p.get('right_ref')}: {decision}  "
                  f"(HTTP {rd.status_code})")

        step("resume the compile (refuses if anything still open)")
        rr = requests.post(f"{B}/jobs/{job_id}:resume", headers=H, json={}, timeout=120)
        print(f"   resume: HTTP {rr.status_code}  {str(jp(rr))[:120]}")

        step("poll to UNIFY / done")
        for _ in range(120):
            j = job_state()
            ev = requests.get(f"{B}/jobs/{job_id}/events", headers=H,
                              params={"after_seq": last}, timeout=30).json().get("events", [])
            for e in ev:
                last = max(last, e.get("seq", last))
                print(f"      [{e.get('seq'):>3}] {e.get('phase','?'):<9} {str(e.get('message',''))[:96]}")
            if j.get("state") in ("succeeded", "failed", "completed"):
                print(f"   >>> job state: {j.get('state')} @ {j.get('phase')}")
                break
            time.sleep(3)

    step("verify the meaning layer was written")
    # Check the LAKE graph: EXTRACT writes source-table + document concepts and
    # the adopted pack entities into the lake's SHARED layer, which the product
    # inherits. The product-scoped graph shows only concepts the product OWNS
    # (forks/authored), which is legitimately 0 right after a first compile.
    g = requests.get(f"{B}/lakes/{lid}/graph", headers=H, timeout=30).json()
    ncon, ned = len(g.get("nodes", [])), len(g.get("edges", []))
    print(f"   lake graph: {ncon} concepts · {ned} edges (shared layer the product reads)")

    step("index stage (embed) - the step that comes after UNIFY")
    # No model override: embedding resolves the sole registered embedding model.
    ri = requests.post(f"{B}/lakes/{lid}/index:embed", headers=H_EMBED, json={}, timeout=180)
    ij = jp(ri)
    print(f"   index: ok={ij.get('ok')}  embedded={ij.get('embedded')}  {ij.get('summary','')[:80]}")

    final = job_state().get("state")
    paused_and_resumed = st == "blocked"
    passed = final in ("succeeded", "completed") and ncon >= 3 and ij.get("ok")
    print(f"\n{'='*66}")
    print(f"RESULT: compile finished '{final}', {ncon} concepts written, "
          f"index {'ran' if ij.get('ok') else 'degraded'}, "
          f"MEDIATE pause {'EXERCISED (decide->resume)' if paused_and_resumed else 'not raised this run'}")
    print("PASS - brief -> plan -> approve -> compile -> "
          + ("MEDIATE pause -> decide -> resume -> " if paused_and_resumed else "")
          + "UNIFY -> index all traversed"
          if passed else "INCOMPLETE - see the transitions above")
    print(f"lake={lid}  product={pid}")
    print("="*66)
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main())
