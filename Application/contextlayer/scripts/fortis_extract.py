"""
Connect the three Fortis databases and run EXTRACT, so reconciliation has
something real to reconcile.

Run:
    python scripts/fortis_extract.py

`helix_mediation_checkpoints` has never had a row, and the reason turned out not
to be that the reconciler was broken — it is that **nothing had ever been
extracted from more than one source into one lake**. `cheap_pass` skips
same-namespace pairs by design, so with one namespace it correctly returns
nothing, and with only test probes in it there is nothing to match. The
reconciler was being blamed for an empty input.

This script produces that input the honest way: three real PostgreSQL databases
on Neon, discovered through the actual connector, extracted through the actual
compile stage. Every namespace here comes from a connection that was tested, not
from a fixture.

**EXTRACT makes zero cross-source guesses.** At the end of this script the three
sub-ontologies are strangers — which is the invariant that makes the next step
meaningful, because every link between them will have been proposed, measured
and decided by a person.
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

from sqlalchemy import text as T  # noqa: E402

from app.connect import vault  # noqa: E402
from app.db.session import Principal, get_migration_engine, unit_of_work  # noqa: E402
from app.graph.compile_stages import CompileScope, extract  # noqa: E402
from app.ledger import Actor  # noqa: E402

LAKE_KEY = "fortis_patient_360"
LAKE_NAME = "Fortis · Patient 360"

#: The three systems the fixture seeded, each with foreign keys WITHIN it and
#: none BETWEEN them — which is what makes the identity question real rather
#: than answerable by reading a join.
#: Matched on the DATABASE each connection points at, not on a key I invent.
#: An earlier version created `fortis_his` alongside the existing `fortis-his`,
#: giving two connections to one database — and since discovered objects are
#: keyed by schema and table name, `public.patients` then resolved ambiguously
#: between them.
SOURCES = [
    ("fortis_his", "Fortis HIS", "The hospital information system: patients, "
     "encounters, diagnoses, observations."),
    ("fortis_crm", "Fortis CRM", "Contacts, insurers and corporate clients."),
    ("fortis_billing", "Fortis Billing", "Invoices and insurance claims."),
]


def _base_url() -> str:
    """The Neon connection string, with the database name stripped."""
    import os

    raw = os.environ.get("HELIX_MIGRATION_DATABASE_URL") or ""
    if not raw:
        env = ROOT / ".env"
        for line in env.read_text(encoding="utf-8").splitlines():
            if line.strip().startswith("HELIX_MIGRATION_DATABASE_URL="):
                raw = line.split("=", 1)[1].strip().strip('"').strip("'")
                break
    return raw


def _split_dsn(dsn: str, database: str) -> dict:
    """Break a DSN into the fields the connector's auth method asks for.

    Method-first, not string-first: the connector wants host, port, database,
    user and password, because that is what a person filling in a form has. A
    pasted connection string is how credentials end up in a text column.
    """
    from urllib.parse import unquote, urlparse

    u = urlparse(dsn.replace("postgresql+psycopg://", "postgresql://"))
    return {
        # `username`, not `user`. The connector's own manifest declares the
        # field, and a mismatch here surfaces as `password authentication
        # failed for user 'None'` — an error that reads like a wrong password
        # rather than like a wrong key name.
        "host": u.hostname or "", "port": u.port or 5432, "database": database,
        "username": unquote(u.username or ""), "password": unquote(u.password or ""),
        "sslmode": "require",
    }


def main() -> int:
    dsn = _base_url()
    if not dsn:
        print("No HELIX_MIGRATION_DATABASE_URL — cannot reach the Fortis databases.")
        return 1

    with get_migration_engine().connect() as c:
        org, ws, scope_root = c.execute(T(
            "SELECT org_id, workspace_id, subltree(scope_path, 0, 1)::text "
            "  FROM helix_lakes LIMIT 1")).one()
    pr = Principal(user_id=uuid.UUID("bbbbbbbb-0000-4000-8000-000000000001"),
                   org_id=org, scope_paths=("root",), actor_kind="user")
    actor = Actor.user(pr.user_id)

    # ---- the lake ---------------------------------------------------------
    with unit_of_work(pr) as s:
        lake = s.session.execute(
            T("SELECT id FROM helix_lakes WHERE org_id=:o AND key=:k"),
            {"o": org, "k": LAKE_KEY}).scalar()
        if lake is None:
            lake = uuid.uuid4()
            s.session.execute(
                T("""INSERT INTO helix_lakes
                       (id, org_id, workspace_id, key, name, description,
                        scope_path, sensitivity_label, owner_user_id, status)
                     VALUES (:id,:o,:w,:k,:n,:d,CAST(:sp AS ltree),
                             'confidential',:by,'active')"""),
                {"id": lake, "o": org, "w": ws, "k": LAKE_KEY, "n": LAKE_NAME,
                 "d": "Three hospital systems that share patients and no keys.",
                 "sp": f"{scope_root}.{LAKE_KEY}", "by": pr.user_id})
            print(f"Created lake {LAKE_NAME}")
        else:
            print(f"Reusing lake {LAKE_NAME}")

    # ---- one connection per source ---------------------------------------
    conn_ids: list[uuid.UUID] = []
    for db, name, purpose in SOURCES:
        with unit_of_work(pr) as s:
            # Match on the database the connection actually reads, so an
            # existing connection is reused whatever key it was given.
            existing = s.session.execute(
                T("""SELECT id FROM helix_connections
                      WHERE org_id=:o AND connector_kind='postgres'
                        AND config->>'database' = :db
                      ORDER BY created_at LIMIT 1"""),
                {"o": org, "db": db}).scalar()
            if existing:
                conn_ids.append(existing)
                print(f"  {name:<18} already connected")
                continue

            ref = vault.put(s, scope="connection", material=_split_dsn(dsn, db))
            cid = uuid.uuid4()
            s.session.execute(
                T("""INSERT INTO helix_connections
                       (id, org_id, workspace_id, key, name, connector_kind,
                        connector_version, auth_method, credential_ref, config,
                        capabilities, capture_tier, permitted_operations,
                        read_only_verified, status, activated_at)
                     VALUES (:id,:o,:w,:k,:n,'postgres','1.0.0','password',:c,
                             CAST(:cfg AS jsonb), CAST(:cap AS jsonb), 'T2',
                             CAST(:ops AS jsonb), false, 'active', now())"""),
                {"id": cid, "o": org, "w": ws, "k": db, "n": name, "c": ref,
                 "cfg": f'{{"database": "{db}", "schema": "public", '
                        f'"purpose": "{purpose}"}}',
                 # Honest flags. `deletes_detectable` false is the one teams
                 # forget, and it is the one that silently corrupts a lake.
                 "cap": '{"incremental": true, "change_feed": false, '
                        '"pushdown": true, "schema_evolution": true, '
                        '"deletes_detectable": false}',
                 "ops": '["select"]'})
            conn_ids.append(cid)
            print(f"  {name:<18} connected -> {db}")

    # ---- test + discover, through the real HTTP surface -------------------
    #
    # Not by calling the connector directly. Discovery PERSISTS through the
    # route — classification rules, the silent-failure check, and the idempotent
    # upsert that preserves `first_seen_at` all live there — and a script that
    # reached past it would prove the connector works while proving nothing
    # about the platform. EXTRACT reads what discovery persisted, which is why
    # the first run of this script produced three namespaces and zero concepts.
    from fastapi.testclient import TestClient  # noqa: PLC0415

    from app.main import app  # noqa: PLC0415

    client = TestClient(app)
    H = {"X-Helix-Org": str(org), "X-Helix-User": str(pr.user_id),
         "X-Helix-Role": "steward", "X-Helix-Scopes": "root"}
    B = "/helix/api/v1"

    print("\nTEST + DISCOVER")
    for (db, name, _), cid in zip(SOURCES, conn_ids, strict=True):
        t = client.post(f"{B}/connections/{cid}:test", headers=H)
        ok = t.json().get("ok") if t.status_code < 400 else f"HTTP {t.status_code}"
        d = client.post(f"{B}/connections/{cid}:discover", headers=H)
        if d.status_code >= 400:
            print(f"  {name:<18} DISCOVER FAILED {d.status_code}: {d.text[:130]}")
            continue
        body = d.json()
        n = body.get("object_count", len(body.get("objects", [])))
        warn = body.get("warning")
        print(f"  {name:<18} test_ok={ok}  discovered {n} objects"
              + (f"  [{warn[:56]}]" if warn else ""))

    print("\nEXTRACT — one namespace per source, zero cross-source guesses")
    scope = CompileScope(lake_id=lake, connection_ids=conn_ids)
    with unit_of_work(pr) as s:
        result = extract(s, scope, actor=actor, stream=lambda m: print(f"    {m}"))
    print(f"\n  {result}")

    # ---- what landed ------------------------------------------------------
    with unit_of_work(pr) as s:
        print("\nSub-ontologies (strangers, by design):")
        for r in s.session.execute(
            T("""SELECT c.namespace, count(*) FROM helix_concepts c
                  WHERE c.org_id=:o AND c.lake_id=:l AND c.recorded_to IS NULL
                    AND c.namespace IS NOT NULL GROUP BY 1 ORDER BY 2 DESC"""),
            {"o": org, "l": lake},
        ):
            print(f"    {r[0]:<26} {r[1]:>4} concepts")

        cross = s.session.execute(
            T("""SELECT count(*) FROM helix_edges e
                  JOIN helix_concepts a ON a.id=e.from_concept_id AND a.org_id=e.org_id
                  JOIN helix_concepts b ON b.id=e.to_concept_id   AND b.org_id=e.org_id
                 WHERE e.org_id=:o AND e.lake_id=:l AND e.recorded_to IS NULL
                   AND a.namespace IS DISTINCT FROM b.namespace"""),
            {"o": org, "l": lake}).scalar()
        print(f"\n  cross-namespace edges after EXTRACT: {cross}")
        if cross:
            print("  *** EXTRACT made a cross-source guess. That is the one thing "
                  "it must never do.")
            return 1
        print("  Correct — the sources are strangers until a human links them.")

    print(f"\nLake id: {lake}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
