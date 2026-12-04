"""The lifecycle walk: an empty lake to a consumed release.

`walk_end_to_end.py` drives the governance surfaces — refusals, caps, the ledger
chain. It never builds anything. This walks the path a customer actually takes:

    create a lake  →  connect a source  →  discover it  →  create a product
      →  choose its sources  →  BUILD (the context agent runs)
      →  freeze a version  →  promote it  →  consume it over the Gateway

Every step prints the claim it proves, so a failure names *which claim broke*
rather than which assertion did.

**It builds in a lake it creates and deletes nothing.** The lake is namespaced
with a run id so a failed walk leaves inspectable wreckage instead of poisoning
the next run — and so this can be run against a live deployment without touching
anything a person is using.

**The model is real.** The build resolves `graph.induct` through the task-slot
mapping like any other call, so a run here exercises the same allowlist, ledger
and credential path as production. If no model is bound the build still runs and
degrades to schema induction; the walk reports which happened rather than
treating a degraded run as a pass.

Usage::

    uvicorn app.main:app --port 8100        # in one terminal
    python scripts/walk_product_lifecycle.py
"""
from __future__ import annotations

import json
import os
import sys
import time
import uuid
from typing import Any

import httpx

BASE = os.environ.get("HELIX_WALK_BASE", "http://127.0.0.1:8100/helix/api/v1")
ORG = "aaaaaaaa-0000-4000-8000-000000000001"
WORKSPACE = "aaaaaaaa-1111-4000-8000-000000000001"
STEWARD = "aaaaaaaa-3333-4000-8000-000000000001"
#: A SECOND person. Freeze and promote are maker/checker: the steward who froze
#: a candidate cannot promote it, and a walk that used one identity throughout
#: would report that refusal as a failure of the walk rather than of its author.
APPROVER = "aaaaaaaa-3333-4000-8000-000000000002"

#: The source the walk builds from. Defaults to this deployment's own database,
#: which is the one source every deployment is guaranteed to have — and building
#: a context product over the platform's own schema is a real exercise, not a
#: fixture.
SOURCE_DSN = os.environ.get("HELIX_WALK_SOURCE_DSN") or os.environ.get(
    "HELIX_DATABASE_URL", ""
)

RUN = uuid.uuid4().hex[:8]
BUILD_TIMEOUT = int(os.environ.get("HELIX_WALK_BUILD_TIMEOUT", "900"))

results: list[tuple[bool, str, str]] = []
_step = ""


def headers(role: str = "creator", user: str = STEWARD) -> dict[str, str]:
    return {
        "X-Helix-Org": ORG,
        "X-Helix-User": user,
        "X-Helix-Role": role,
        "X-Helix-Scopes": "org_a,org_a.hr",
    }


def step(title: str, claim: str) -> None:
    global _step
    _step = title
    print(f"\n{title}\n  claim: {claim}")


def check(ok: bool, detail: str) -> None:
    results.append((bool(ok), _step, detail))
    print(f"  {'PASS' if ok else 'FAIL'}  {detail}")


def note(detail: str) -> None:
    """An observation that is not a pass/fail — reported, never scored."""
    print(f"  note  {detail}")


def _body(r: httpx.Response) -> Any:
    try:
        return r.json()
    except Exception:  # noqa: BLE001
        return r.text[:400]


def main() -> int:  # noqa: PLR0915
    c = httpx.Client(timeout=120.0)

    # ---------------------------------------------------------------- 1
    step("Health", "the core is up")
    try:
        r = c.get(BASE.rsplit("/helix", 1)[0] + "/health")
    except Exception as exc:  # noqa: BLE001
        print(f"  FAIL  cannot reach {BASE}: {exc}")
        print("\n  Start it first:  uvicorn app.main:app --port 8100")
        return 2
    check(r.status_code == 200, f"GET /health -> {r.status_code}")
    if r.status_code != 200:
        return 2

    # ---------------------------------------------------------------- 2
    step("Empty lake", "a lake is created with nothing in it")
    r = c.post(f"{BASE}/lakes", headers=headers(),
               json={"name": f"Lifecycle Walk {RUN}", "workspace_id": WORKSPACE})
    check(r.status_code in (200, 201), f"POST /lakes -> {r.status_code} {_body(r) if r.status_code >= 400 else ''}")
    if r.status_code >= 400:
        return 1
    lake_id = _body(r).get("id") or _body(r).get("lake_id")
    check(bool(lake_id), f"lake_id = {lake_id}")

    # ---------------------------------------------------------------- 3
    step("Connect a source", "a connection is registered and its secret vaulted")
    if not SOURCE_DSN:
        check(False, "no source DSN: set HELIX_WALK_SOURCE_DSN or HELIX_DATABASE_URL")
        return 1
    # Config/secret, not a DSN string: the password goes to the vault by
    # reference and never sits in a connection row.
    import re as _re
    m = _re.match(
        r"postgresql\+psycopg://([^:]+):([^@]*)@([^:/]+):?(\d*)/([^?]+)", SOURCE_DSN
    )
    if not m:
        check(False, f"cannot parse HELIX_WALK_SOURCE_DSN / HELIX_DATABASE_URL")
        return 1
    user, pwd, host, port, db = m.groups()
    r = c.post(f"{BASE}/connections", headers=headers(), json={
        "name": f"Walk Source {RUN}",
        "connector_kind": "postgres",
        "auth_method": "password",
        "workspace_id": WORKSPACE,
        "config": {
            "host": host, "port": int(port or 5432), "database": db,
            "username": user, "sslmode": "disable",
        },
        "secret": {"password": pwd},
    })
    check(r.status_code in (200, 201), f"POST /connections -> {r.status_code} {_body(r) if r.status_code >= 400 else ''}")
    if r.status_code >= 400:
        return 1
    conn_id = _body(r).get("id") or _body(r).get("connection_id")
    check(bool(conn_id), f"connection_id = {conn_id}")

    # ---------------------------------------------------------------- 3b
    step("Test the connection", "a source is `draft` until it proves it connects")
    r = c.post(f"{BASE}/connections/{conn_id}:test", headers=headers())
    check(r.status_code == 200, f"POST :test -> {r.status_code} {_body(r) if r.status_code >= 400 else ''}")
    tested = _body(r) if r.status_code == 200 else {}
    check(bool(tested.get("ok")), f"reachable: {tested.get('ok')}")
    note(f"read_only_verified={tested.get('read_only_verified')} — an observation "
         f"about the role, never a gate")

    # ---------------------------------------------------------------- 4
    step("Discover", "the source's STRUCTURE is read; zero objects is a warning, not a pass")
    r = c.post(f"{BASE}/connections/{conn_id}:discover", headers=headers())
    check(r.status_code == 200, f"POST :discover -> {r.status_code}")
    disc = _body(r) if r.status_code == 200 else {}
    raw = (disc.get("objects") if isinstance(disc, dict) else None)
    if raw is None and isinstance(disc, dict):
        raw = disc.get("discovered") or disc.get("object_count")
    n_obj = len(raw) if isinstance(raw, list) else int(raw or 0)
    check(n_obj > 0, f"{n_obj} object(s) discovered")
    if disc.get("warning"):
        note(f"discovery warning: {disc['warning']}")

    # ---------------------------------------------------------------- 5
    step("Context Product", "a product is created inside the lake")
    r = c.post(f"{BASE}/lakes/{lake_id}/products", headers=headers(), json={
        "name": f"Walk Product {RUN}",
        "description": "Created by the lifecycle walk.",
    })
    check(r.status_code in (200, 201), f"POST /lakes/{{id}}/products -> {r.status_code} {_body(r) if r.status_code >= 400 else ''}")
    if r.status_code >= 400:
        return 1
    product_id = _body(r).get("id") or _body(r).get("product_id")
    check(bool(product_id), f"product_id = {product_id}")

    # ---------------------------------------------------------------- 6
    step("Choose sources", "a build over zero sources must be REFUSED, not succeed empty")
    r = c.post(f"{BASE}/products/{product_id}/build", headers=headers())
    refused = r.status_code >= 400
    code = (_body(r) or {}).get("error", {}).get("code") if refused else None
    check(refused, f"build with no sources chosen -> {r.status_code} {code or ''}")
    note("a run over zero sources would succeed and produce an empty graph — "
         "the worst available outcome, because it looks like a pass")

    # Bind to the lake first — a connection is created unbound, and the product
    # picks from what the lake offers.
    rl = c.put(f"{BASE}/lakes/{lake_id}/sources", headers=headers(),
               json={"connection_ids": [conn_id]})
    check(rl.status_code in (200, 204), f"PUT /lakes/{{id}}/sources -> {rl.status_code}")
    r = c.put(f"{BASE}/products/{product_id}/sources", headers=headers(),
              json={"connection_ids": [conn_id]})
    check(r.status_code in (200, 204),
          f"PUT /products/{{id}}/sources -> {r.status_code} {_body(r) if r.status_code >= 400 else ''}")

    # ---------------------------------------------------------------- 7
    step("BUILD", "one call runs the whole agent; a failed stage fails the build")
    t0 = time.monotonic()
    r = c.post(f"{BASE}/products/{product_id}/build", headers=headers())
    check(r.status_code in (200, 201, 202), f"POST :build -> {r.status_code} {_body(r) if r.status_code >= 400 else ''}")
    if r.status_code >= 400:
        return 1
    job_id = _body(r).get("job_id") or _body(r).get("id")
    check(bool(job_id), f"job_id = {job_id}")

    state, phase, last = "", "", None
    while time.monotonic() - t0 < BUILD_TIMEOUT:
        time.sleep(5)
        try:
            jr = c.get(f"{BASE}/jobs/{job_id}/events", headers=headers())
        except Exception:  # noqa: BLE001
            # A dropped connection while polling says nothing about the build,
            # which is running server-side on a job row. Retry rather than
            # reporting a failure the job did not have.
            continue
        if jr.status_code != 200:
            continue
        last = _body(jr)
        events = last.get("events") if isinstance(last, dict) else last
        events = events or []
        # **The state lives under `job`, not at the top level.**
        #
        # `GET /jobs/{id}/events` returns `{"events": [...], "job": {...}}`, and
        # `job.state` is the only place the terminal state appears -- the event
        # objects carry `at/kind/level/message/payload/phase/seq` and no state
        # at all. Reading it top-level yielded "" forever, so the break below
        # never fired: this loop polled a job that had FINISHED for the whole
        # remaining BUILD_TIMEOUT and then failed its own check with an empty
        # state. Observed: a build that completed in 3m20s was still being
        # polled at 14m, printing `?/BUILD` every five seconds.
        job = (last.get("job") if isinstance(last, dict) else None) or {}
        state = (job.get("state") or (last.get("state") if isinstance(last, dict) else "") or "")
        phase = (job.get("phase") or (last.get("phase") if isinstance(last, dict) else "") or "")
        if events:
            e = events[-1]
            phase = phase or e.get("phase", "") or e.get("stage", "")
            state = state or e.get("state", "")
        print(f"    · {int(time.monotonic()-t0):4}s  {state or '?'}/{phase or '?'}"
              f"  ({len(events)} event(s))")
        if state in ("completed", "succeeded", "failed", "blocked", "cancelled"):
            break

    check(state in ("completed", "succeeded"),
          f"build finished in {int(time.monotonic()-t0)}s: state={state} phase={phase}")
    if state != "succeeded" and last:
        note(f"job detail: {json.dumps(last)[:600]}")

    # What the agent actually produced. Reported per stage, because a build that
    # succeeds with every model stage degraded is a real outcome and must not
    # read the same as one where the model ran.
    stages = (last or {}).get("stages") or (last or {}).get("result", {}).get("stages")
    if isinstance(stages, list):
        for s in stages:
            if isinstance(s, dict):
                note(f"stage {s.get('stage','?'):14} "
                     f"proposed={s.get('proposed','-')} verified={s.get('verified','-')} "
                     f"{'DEGRADED' if s.get('degraded_batches') or s.get('error') else ''}")

    # ---------------------------------------------------------------- 8
    step("Concepts exist", "the build wrote a graph, not an empty success")
    r = c.get(f"{BASE}/products/{product_id}/concepts", headers=headers())
    concepts = _body(r).get("concepts") if r.status_code == 200 else []
    check(bool(concepts), f"{len(concepts or [])} concept(s) in the product")

    # ---------------------------------------------------------------- 9
    step("OKF bundle", "the compiled bundle carries concepts AND log.md")
    r = c.get(f"{BASE}/lakes/{lake_id}/bundle",
              headers=headers(), params={"product_id": product_id})
    check(r.status_code == 200, f"GET /lakes/{{id}}/bundle -> {r.status_code}")
    bundle = _body(r) if r.status_code == 200 else {}
    # **The payload is `files` + `counts`, not `concepts`/`log`/`index`.**
    # This asserted three top-level keys the serialiser does not emit, so a
    # bundle of 111 files with 107 concepts and both generated documents
    # present reported three failures. The endpoint's own note says it plainly:
    # "These are the bundle's actual files ... index.md and log.md are
    # generated on render." Reading the wrong key is not a weaker check, it is
    # a check of nothing that fails loudly enough to be believed.
    files = bundle.get("files") or []
    names = {str((f or {}).get("path") or "") for f in files if isinstance(f, dict)}
    counts = bundle.get("counts") or {}
    check(int(counts.get("concepts") or 0) > 0,
          f"{counts.get('concepts')} concept doc(s) of {counts.get('files')} file(s)")
    check("log.md" in names, "log.md present (the release invariant)")
    check("index.md" in names, "index.md present")

    # ---------------------------------------------------------------- 10
    step("Dev pack", "freezing without one would publish an empty product")
    r = c.post(f"{BASE}/products/{product_id}/dev-pack:compile",
               headers=headers(), json={})
    check(r.status_code in (200, 201), f"POST dev-pack:compile -> {r.status_code}")
    pack = _body(r) if r.status_code == 200 else {}
    check(int(pack.get("concept_count") or 0) > 0,
          f"{pack.get('concept_count')} concept(s), digest {pack.get('manifest_digest')}")

    # ---------------------------------------------------------------- 10
    step("Atlas approval", "ONE decision takes the product to Dev")
    note("replaces four gates: settle every identity question at its "
         "recommendation, apply, compile, publish -- under one reason")
    r = c.get(f"{BASE}/products/{product_id}/atlas:approval-status", headers=headers())
    check(r.status_code == 200, f"GET atlas:approval-status -> {r.status_code}")
    before = _body(r) if r.status_code == 200 else {}
    check(before.get("approved") is False, "not approved yet")
    # The count MUST agree with what UNIFY blocks on. When these disagreed, the
    # screen reported a confident zero while eight questions blocked the apply.
    outstanding = int(before.get("questions_outstanding") or 0)
    note(f"{before.get('concept_count')} concept(s), "
         f"{outstanding} question(s) outstanding")

    r = c.post(f"{BASE}/products/{product_id}/atlas:approve", headers=headers(),
               json={"reason": f"lifecycle walk {RUN} -- reviewed and approved"})
    check(r.status_code in (200, 201),
          f"POST atlas:approve -> {r.status_code} "
          f"{_body(r) if r.status_code >= 400 else ''}")
    approved = _body(r) if r.status_code in (200, 201) else {}
    check(approved.get("stage") == "dev", f"stage = {approved.get('stage')}")
    check(approved.get("self_approved") is True, "recorded as a self-approval")
    check(int(approved.get("questions_settled") or 0) == outstanding,
          f"settled {approved.get('questions_settled')} of {outstanding} "
          "(the status count and the act must agree)")
    check(not approved.get("questions_failed"),
          f"no question refused: {approved.get('questions_failed')}")
    # A pack that publishes without its decisions applied sends somebody to the
    # Playground to debug answers against a graph that never received them.
    check(approved.get("meaning_applied") is True,
          f"meaning applied ({approved.get('apply_refusal') or 'no refusal'})")

    r = c.get(f"{BASE}/products/{product_id}/atlas:approval-status", headers=headers())
    after = _body(r) if r.status_code == 200 else {}
    check(after.get("approved") is True, "status now reports approved")
    check(int(after.get("questions_outstanding") or 0) == 0,
          f"{after.get('questions_outstanding')} question(s) left")

    # Idempotence: approving twice must not double-settle or crash.
    r = c.post(f"{BASE}/products/{product_id}/atlas:approve", headers=headers(),
               json={"reason": f"lifecycle walk {RUN} -- second press"})
    check(r.status_code in (200, 201), f"second approve -> {r.status_code}")
    check(int((_body(r) or {}).get("questions_settled") or 0) == 0,
          "second press settles nothing new")

    # ---------------------------------------------------------------- 11
    step("Freeze", "a version is an immutable snapshot with a digest")
    r = c.post(f"{BASE}/products/{product_id}/versions:freeze", headers=headers(),
               json={"reason": f"lifecycle walk {RUN}"})
    check(r.status_code in (200, 201), f"POST :freeze -> {r.status_code} {_body(r) if r.status_code >= 400 else ''}")
    version_id = (_body(r) or {}).get("id") or (_body(r) or {}).get("version_id")
    check(bool(version_id), f"version_id = {version_id}")

    # ---------------------------------------------------------------- 11
    step("Promote", "the version reaches a stage a consumer can be granted")
    if version_id:
        # The creator froze this candidate and does NOT hold `release.approve`,
        # so promotion is out of reach for them entirely -- a capability
        # refusal, before the four-eyes comparison is ever reached.
        r = c.post(f"{BASE}/versions/{version_id}:promote", headers=headers(),
                   json={"stage": "prod", "reason": "self-approval attempt"})
        check(r.status_code >= 400,
              f"the freezer cannot promote -> {r.status_code} "
              f"({(_body(r) or {}).get('error', {}).get('code')})")

        r = c.post(f"{BASE}/versions/{version_id}:promote",
                   headers=headers(role="workspace_admin", user=APPROVER),
                   json={"stage": "prod", "reason": f"lifecycle walk {RUN}"})
        check(r.status_code in (200, 201),
              f"a second person promotes -> {r.status_code} "
              f"stage={(_body(r) or {}).get('stage')}")
        # Four eyes is still the DEFAULT. Self-approval is now representable
        # (0045) but must be reached only when the promoter really is the
        # freezer -- a promotion by a second person that came back flagged
        # would mean the flag had stopped meaning anything.
        check((_body(r) or {}).get("self_approved") is False,
              "a two-person promotion is NOT marked self-approved")
        check(bool((_body(r) or {}).get("promoted_by")),
              f"promoted_by recorded = {(_body(r) or {}).get('promoted_by')}")

    # ---------------------------------------------------------------- 12
    step("Consumable", "the released product answers over the Gateway contract")
    note("the transports share one implementation — see tests/gateway/"
         "test_transport_parity.py; this checks the product is reachable at all")
    # `/products/{id}` has no GET -- only DELETE and PATCH -- so this asked for
    # a route that has never existed and read the 405 as the product being
    # unreachable. What the step means to prove is that the RELEASED product
    # answers, so it asks for the thing a consumer actually reads.
    r = c.get(f"{BASE}/products/{product_id}/concepts", headers=headers())
    check(r.status_code == 200, f"GET /products/{{id}}/concepts -> {r.status_code}")
    served = (_body(r) or {}).get("concepts") or []
    check(bool(served), f"{len(served)} concept(s) readable on the released product")

    # ---------------------------------------------------------------- summary
    passed = sum(1 for ok, _, _ in results if ok)
    failed = [(s, d) for ok, s, d in results if not ok]
    print(f"\n{'='*68}\n  {passed}/{len(results)} checks passed")
    print(f"  lake={lake_id}\n  product={product_id}")
    if failed:
        print("\n  FAILED:")
        for s, d in failed:
            print(f"    · {s}: {d}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
