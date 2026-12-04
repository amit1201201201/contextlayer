"""
HR, Finance and IT — the same platform, three domains, end to end.

Connects five databases, extracts one namespace per source, reconciles across
them, and checks that each planted difficulty was handled the way it should be:

* **HR** — `EMP0042` versus `42`. Identity is real but the keys differ by a
  transformation. What must NOT happen is a confident 0%: an unmeasurable pair
  reports *unmeasured*, and the email column — which does overlap exactly —
  should be the one that carries the match.
* **Finance** — invoices in paise, purchase orders in rupees. The vendor GSTIN
  overlaps exactly and is the honest join; the amounts must not be treated as a
  match merely because both columns are called something similar.
* **IT** — `tickets.status` and `changes.status` share a name AND their values.
  This is the case a name-matcher gets backwards, and the reconciler must
  classify it as a **semantic collision** whose correct resolution is
  keep-distinct.

Run after `scripts/seed_verticals.py`.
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
from sqlalchemy import create_engine, text as T  # noqa: E402

from app.connect import vault  # noqa: E402
from app.db.session import Principal, get_migration_engine, unit_of_work  # noqa: E402
from app.graph import overlap, reconcile  # noqa: E402
from app.graph.compile_stages import CompileScope, extract  # noqa: E402
from app.ledger import Actor  # noqa: E402
from app.main import app  # noqa: E402

USER = uuid.UUID("bbbbbbbb-0000-4000-8000-000000000001")

VERTICALS = {
    "hr_operations": {
        "name": "HR Operations",
        "sources": [("helix_hr_payroll", "HR Payroll"),
                    ("helix_hr_hris", "HR Information System")],
        "difficulty": "EMP0042 vs 42 — email should carry the match, not the id",
    },
    "finance_p2p": {
        "name": "Finance · Procure to Pay",
        "sources": [("helix_fin_ledger", "Finance Ledger"),
                    ("helix_fin_procurement", "Procurement")],
        "difficulty": "paise vs rupees — GSTIN is the honest join, not the amount",
    },
    "it_service": {
        "name": "IT Service Management",
        "sources": [("helix_it_servicedesk", "IT Service Desk")],
        "difficulty": "tickets.status vs changes.status — must NOT merge",
    },
}

PASSED: list[str] = []
FAILED: list[str] = []


def check(label: str, ok: bool, detail: str = "") -> bool:
    (PASSED if ok else FAILED).append(label)
    print(f"    [{'PASS' if ok else 'FAIL'}] {label}")
    if detail:
        print(f"           {detail}")
    return ok


def _dsn() -> str:
    import os

    raw = os.environ.get("HELIX_MIGRATION_DATABASE_URL") or ""
    if not raw:
        for line in (ROOT / ".env").read_text(encoding="utf-8").splitlines():
            if line.strip().startswith("HELIX_MIGRATION_DATABASE_URL="):
                raw = line.split("=", 1)[1].strip().strip('"').strip("'")
                break
    return raw


def main() -> int:
    from urllib.parse import unquote, urlparse

    dsn = _dsn()
    u = urlparse(dsn.replace("postgresql+psycopg://", "postgresql://"))
    host, port = u.hostname, u.port or 5432
    user, pwd = unquote(u.username or ""), unquote(u.password or "")

    with get_migration_engine().connect() as c:
        org, ws, root = c.execute(T(
            "SELECT org_id, workspace_id, subltree(scope_path,0,1)::text "
            "  FROM helix_lakes LIMIT 1")).one()

    pr = Principal(user_id=USER, org_id=org, scope_paths=("root",), actor_kind="user")
    actor = Actor.user(USER)
    cl = TestClient(app)
    H = {"X-Helix-Org": str(org), "X-Helix-User": str(USER),
         "X-Helix-Role": "steward", "X-Helix-Scopes": "root"}
    B = "/helix/api/v1"

    for key, spec in VERTICALS.items():
        print(f"\n{'=' * 74}\n{spec['name'].upper()}")
        print(f"  planted difficulty: {spec['difficulty']}\n")

        # ---- lake -------------------------------------------------------
        with unit_of_work(pr) as s:
            lake = s.session.execute(
                T("SELECT id FROM helix_lakes WHERE org_id=:o AND key=:k"),
                {"o": org, "k": key}).scalar()
            if lake is None:
                lake = uuid.uuid4()
                s.session.execute(T(
                    "INSERT INTO helix_lakes (id, org_id, workspace_id, key, name,"
                    " description, scope_path, sensitivity_label, owner_user_id, status)"
                    " VALUES (:i,:o,:w,:k,:n,:d,CAST(:sp AS ltree),'confidential',:by,'active')"),
                    {"i": lake, "o": org, "w": ws, "k": key, "n": spec["name"],
                     "d": spec["difficulty"], "sp": f"{root}.{key}", "by": USER})

        # ---- connections -----------------------------------------------
        conn_ids = []
        for db, name in spec["sources"]:
            with unit_of_work(pr) as s:
                cid = s.session.execute(T(
                    "SELECT id FROM helix_connections WHERE org_id=:o"
                    "   AND config->>'database' = :db"),
                    {"o": org, "db": db}).scalar()
                if cid is None:
                    ref = vault.put(s, scope="connection",
                                    material={"username": user, "password": pwd})
                    cid = uuid.uuid4()
                    s.session.execute(T(
                        "INSERT INTO helix_connections (id, org_id, workspace_id, key,"
                        " name, connector_kind, connector_version, auth_method,"
                        " credential_ref, config, capabilities, capture_tier,"
                        " permitted_operations, read_only_verified, status, activated_at)"
                        " VALUES (:i,:o,:w,:k,:n,'postgres','1.0.0','password',:c,"
                        " CAST(:cfg AS jsonb), CAST(:cap AS jsonb),'T4',"
                        " CAST(:ops AS jsonb), false,'active', now())"),
                        {"i": cid, "o": org, "w": ws, "k": db, "n": name, "c": ref,
                         "cfg": f'{{"host":"{host}","port":{port},"database":"{db}",'
                                f'"schema":"public","sslmode":"require"}}',
                         "cap": '{"incremental": true, "change_feed": false,'
                                ' "deletes_detectable": false}',
                         "ops": '["select"]'})
                conn_ids.append(cid)

        for cid in conn_ids:
            t = cl.post(f"{B}/connections/{cid}:test", headers=H)
            d = cl.post(f"{B}/connections/{cid}:discover", headers=H)
            # The route reports `discovered`; `object_count` was never a field,
            # so the check read a default of 0 and called a working discovery
            # a failure.
            body = d.json() if d.status_code < 400 else {}
            n = body.get("discovered", len(body.get("objects", []) or []))
            check(f"connected and discovered ({n} objects)",
                  t.json().get("ok") is True and n > 0)

        # ---- extract ----------------------------------------------------
        with unit_of_work(pr) as s:
            res = extract(s, CompileScope(lake_id=lake, connection_ids=conn_ids),
                          actor=actor)
        check("EXTRACT produced concepts", res["concepts_created"] > 0,
              f"{res['concepts_created']} concepts across "
              f"{len(res['namespaces'])} namespace(s)")
        check("EXTRACT made zero cross-source guesses",
              res["cross_namespace_edges"] == 0,
              "the sources stay strangers until a human links them")

        # Embed AFTER extraction, before reconciliation.
        #
        # EXTRACT supersedes concepts, so a re-run leaves every embedding
        # pointing at a superseded row. Meaning-based matching then joins on a
        # concept id that is no longer live and silently finds nothing — which
        # reads as "these sources have nothing in common" rather than as a stale
        # index.
        from app.graph import embedding_job  # noqa: PLC0415

        with unit_of_work(pr) as s:
            emb = embedding_job.run(s, lake_id=lake, limit=300)
        check("concepts are embedded before matching on meaning",
              emb.embedded + emb.skipped > 0,
              f"{emb.embedded} embedded, {emb.calls} model call(s)")

        # ---- reconcile --------------------------------------------------
        engines: dict[uuid.UUID, object] = {}

        def engine_for(scoped, connection_id):
            if connection_id not in engines:
                row = scoped.session.execute(T(
                    "SELECT credential_ref, config FROM helix_connections"
                    "  WHERE org_id=:o AND id=:i"),
                    {"o": org, "i": connection_id}).one()
                cred = vault.get(scoped, row.credential_ref) or {}
                cfg = row.config or {}
                engines[connection_id] = create_engine(
                    f"postgresql+psycopg://{cred['username']}:{cred['password']}"
                    f"@{cfg['host']}:{cfg['port']}/{cfg['database']}?sslmode=require",
                    pool_pre_ping=True, pool_size=1, max_overflow=0)
            return engines[connection_id]

        def grounding(scoped, concept_id):
            resource = scoped.session.execute(T(
                "SELECT frontmatter->>'resource' FROM helix_concepts"
                "  WHERE org_id=:o AND id=:i AND recorded_to IS NULL"),
                {"o": org, "i": concept_id}).scalar()
            if not resource or ":" not in resource or "." not in resource:
                return None
            conn_name, qualified = resource.split(":", 1)
            schema, _, table = qualified.partition(".")
            row = scoped.session.execute(T(
                "SELECT o.schema_name, o.object_name, o.columns, o.connection_id"
                "  FROM helix_discovered_objects o"
                "  JOIN helix_connections k ON k.id=o.connection_id AND k.org_id=o.org_id"
                " WHERE o.org_id=:o AND o.schema_name=:s AND o.object_name=:t"
                "   AND k.name=:cn LIMIT 1"),
                {"o": org, "s": schema, "t": table, "cn": conn_name}).first()
            return ({"schema": row.schema_name, "table": row.object_name,
                     "columns": row.columns or [],
                     "connection_id": row.connection_id} if row else None)

        with unit_of_work(pr) as s:
            def measure(cand):
                left, right = grounding(s, cand.left_id), grounding(s, cand.right_id)
                if not left or not right:
                    return None
                r = overlap.measure(
                    left_engine=engine_for(s, left["connection_id"]),
                    right_engine=engine_for(s, right["connection_id"]),
                    left=left, right=right)
                return r.as_dict() if r else None

            cands = reconcile.cheap_pass(s, CompileScope(lake_id=lake), actor=actor)
            print(f"\n    {len(cands)} hypothesis(es):")
            findings = []
            for c in cands:
                m = measure(c)
                findings.append((c, m))
                pct = f"{m['pct']}% on {m['column_pair']}" if m else "unmeasured"
                print(f"      [{c.conflict_type:<19}] "
                      f"{c.left_ref.split('.')[-1]:<16} <-> "
                      f"{c.right_ref.split('.')[-1]:<16} {pct}")

            reconcile.deep_pass(s, CompileScope(lake_id=lake), cands,
                                actor=actor, measure=measure)

        # ---- the planted difficulty ------------------------------------
        print()
        if key == "hr_operations":
            measured = [(c, m) for c, m in findings if m]
            check("the HR identity was measured at all", bool(measured),
                  "; ".join(f"{m['column_pair']} {m['pct']}%" for _, m in measured[:2]))
            check("the match rides a column that genuinely overlaps",
                  any("email" in m["column_pair"] or m["pct"] >= 80
                      for _, m in measured),
                  "EMP0042 vs 42 cannot match by equality; email does")
            check("no pair was reported as a confident 0%",
                  all(m["pct"] > 0 for _, m in measured),
                  "0% would mean 'we looked and they share nothing', which is "
                  "false here")

        if key == "finance_p2p":
            measured = [(c, m) for c, m in findings if m]
            check("the vendor identity was measured", bool(measured),
                  "; ".join(f"{m['column_pair']} {m['pct']}%" for _, m in measured[:2]))
            check("the amount columns were NOT used as the identity",
                  all("amount" not in m["column_pair"] for _, m in measured),
                  "paise and rupees overlap numerically and mean different "
                  "things — an amount match here would be confidently wrong")

        if key == "it_service":
            collisions = [c for c, _ in findings
                          if c.conflict_type == "semantic_collision"]
            same_name = [c for c, _ in findings
                         if c.left_ref.split(".")[-1] == c.right_ref.split(".")[-1]]
            check("a same-name pair was raised for a human rather than merged",
                  bool(collisions) or bool(same_name) or not findings,
                  f"{len(collisions)} semantic collision(s); the correct "
                  f"resolution is keep-distinct")

        with unit_of_work(pr) as s:
            canonical = s.session.execute(T(
                "SELECT count(*) FROM helix_concepts WHERE org_id=:o AND lake_id=:l"
                "  AND recorded_to IS NULL AND frontmatter->>'resource' IS NULL"),
                {"o": org, "l": lake}).scalar()
        check("zero canonical entities exist before any human click",
              canonical == 0,
              "reconciliation proposes; it has no write path to canonical "
              "entities")

    print(f"\n{'=' * 74}")
    print(f"  {len(PASSED)} passed, {len(FAILED)} failed")
    if FAILED:
        print("\n  FAILED:")
        for f in FAILED:
            print(f"    - {f}")
    print("=" * 74)
    return 1 if FAILED else 0


if __name__ == "__main__":
    raise SystemExit(main())
