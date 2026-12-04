"""
Measure the identity hypotheses against the real databases, and propose.

Run:
    python scripts/fortis_reconcile.py

`cheap_pass` produces hypotheses from names and shapes. This runs the *deep*
pass: for each hypothesis it opens both source databases, counts how far their
identifier values actually overlap, and writes a proposal carrying that number
and the query that produced it.

**No concepts and no edges are written here.** The output is proposals a person
decides on. That is checked at the end rather than asserted: canonical entities
are counted before and after, and the script fails if the number moved.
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

from sqlalchemy import create_engine, text as T  # noqa: E402

from app.connect import vault  # noqa: E402
from app.db.session import Principal, get_migration_engine, unit_of_work  # noqa: E402
from app.graph import overlap, reconcile  # noqa: E402
from app.graph.compile_stages import CompileScope  # noqa: E402
from app.ledger import Actor  # noqa: E402

LAKE_KEY = "fortis_patient_360"


def main() -> int:
    with get_migration_engine().connect() as c:
        org, lake = c.execute(
            T("SELECT org_id, id FROM helix_lakes WHERE key=:k"), {"k": LAKE_KEY}).one()
    pr = Principal(user_id=uuid.UUID("bbbbbbbb-0000-4000-8000-000000000001"),
                   org_id=org, scope_paths=("root",), actor_kind="user")
    actor = Actor.user(pr.user_id)

    engines: dict[uuid.UUID, object] = {}

    def engine_for(scoped, connection_id) -> object:
        """One engine per connection, built from the vaulted credential.

        The reconciler never opens a customer connection itself — it is handed
        this callable. That separation is what lets the whole module be tested
        against a fixture, and what stops a reconciliation bug becoming a
        credential bug.
        """
        if connection_id in engines:
            return engines[connection_id]
        row = scoped.session.execute(
            T("SELECT credential_ref, config FROM helix_connections "
              " WHERE org_id=:o AND id=:i"),
            {"o": org, "i": connection_id}).one()
        # Non-secret connection details live in `config`; ONLY the secret is in
        # the vault. Reading host and port out of the vault works but inverts
        # the design -- it puts a hostname behind an encryption envelope and
        # makes a connection undiagnosable without decrypting it.
        cred = vault.get(scoped, row.credential_ref) or {}
        cfg = row.config or {}
        url = (f"postgresql+psycopg://{cred['username']}:{cred['password']}"
               f"@{cfg.get('host', cred.get('host'))}:{cfg.get('port', cred.get('port', 5432))}"
               f"/{cfg.get('database', cred.get('database'))}"
               f"?sslmode={cfg.get('sslmode', cred.get('sslmode', 'require'))}")
        eng = create_engine(url, pool_pre_ping=True, pool_size=1, max_overflow=0)
        engines[connection_id] = eng
        return eng

    def _grounding(scoped, concept_id) -> dict | None:
        """The source table a concept was extracted from, with its columns.

        Keyed on the OKF `resource` field, which EXTRACT writes as
        ``"<connection name>:<schema>.<table>"``. An earlier version of this
        joined on `frontmatter->>'source_object'` — keys that do not exist — so
        the join matched nothing, `_grounding` returned None for every concept,
        and every hypothesis came back "unmeasured" while looking like a
        legitimate answer.
        """
        resource = scoped.session.execute(
            T("""SELECT frontmatter->>'resource' FROM helix_concepts
                  WHERE org_id=:o AND id=:i AND recorded_to IS NULL"""),
            {"o": org, "i": concept_id}).scalar()
        if not resource or ":" not in resource or "." not in resource:
            return None
        qualified = resource.split(":", 1)[1]
        schema, _, table = qualified.partition(".")

        # Filtered by the CONNECTION the resource names, not by table name
        # alone. `public.patients` exists in more than one connected database,
        # and resolving it by name picks whichever row sorts first -- silently
        # measuring the wrong pair of tables.
        connection_name = resource.split(":", 1)[0]
        row = scoped.session.execute(
            T("""SELECT o.schema_name, o.object_name, o.columns, o.connection_id
                   FROM helix_discovered_objects o
                   JOIN helix_connections k
                     ON k.id = o.connection_id AND k.org_id = o.org_id
                  WHERE o.org_id=:o AND o.schema_name=:s AND o.object_name=:t
                    AND k.name = :cn
                  LIMIT 1"""),
            {"o": org, "s": schema, "t": table, "cn": connection_name}).first()
        if row is None:
            return None
        return {"schema": row.schema_name, "table": row.object_name,
                "columns": row.columns or [], "connection_id": row.connection_id}

    def make_measure(scoped):
        """`deep_pass` calls `measure(candidate)` with ONE argument.

        Passing a two-argument function does not fail loudly: `deep_pass` wraps
        the call in `except Exception` and records the TypeError as
        `measurement_error`, so every hypothesis comes back "unmeasured" and
        reads as a legitimate answer. Closing over the session is what the
        injection point actually asks for.
        """
        return lambda candidate: _measure_one(scoped, candidate)

    def _measure_one(scoped, candidate) -> dict | None:
        left = _grounding(scoped, candidate.left_id)
        right = _grounding(scoped, candidate.right_id)
        if not left or not right:
            return None
        result = overlap.measure(
            left_engine=engine_for(scoped, left["connection_id"]),
            right_engine=engine_for(scoped, right["connection_id"]),
            left=left, right=right)
        return result.as_dict() if result else None

    def canonical_count(scoped) -> int:
        return scoped.session.execute(
            T("""SELECT count(*) FROM helix_concepts
                  WHERE org_id=:o AND lake_id=:l AND recorded_to IS NULL
                    AND namespace IS NULL"""),
            {"o": org, "l": lake}).scalar()

    with unit_of_work(pr) as s:
        before = canonical_count(s)
        print(f"canonical entities BEFORE: {before}")

        candidates = reconcile.cheap_pass(s, CompileScope(lake_id=lake), actor=actor)
        print(f"cheap pass: {len(candidates)} hypothesis(es)\n")

        for c in candidates:
            print(f"  {c.left_ref}  <->  {c.right_ref}")
            print(f"    type       {c.conflict_type}")
            print(f"    signals    {c.signals}")
            m = _measure_one(s, c)
            if m is None:
                print("    MEASURED   no comparable identifier column — reported "
                      "unmeasured, NOT 0%")
            else:
                print(f"    MEASURED   {m['pct']}% on {m['column_pair']}  "
                      f"({m['matched']} of min({m['left_values']}, "
                      f"{m['right_values']}))")
                if m["exceptions"]:
                    print(f"    unmatched  {', '.join(str(e)[:22] for e in m['exceptions'][:4])}")
                if m["note"]:
                    print(f"    note       {m['note']}")
            print()

        proposals = reconcile.deep_pass(s, CompileScope(lake_id=lake), candidates,
                                        actor=actor, measure=make_measure(s))
        print(f"deep pass wrote {len(proposals)} proposal(s)")

    with unit_of_work(pr) as s:
        after = canonical_count(s)
        print(f"canonical entities AFTER : {after}")
        if after != before:
            print("  *** RECONCILIATION WROTE CANONICAL ENTITIES. It must only "
                  "propose. This is a defect, not a result.")
            return 1
        print("  Unchanged — nothing was merged. Every link awaits a human.")

        print("\nOpen proposals:")
        for r in s.session.execute(
            T("""SELECT conflict_type, state, confidence, measured_pct,
                        proposed_action, left_ref, right_ref,
                        evidence->>'measurement_error' AS err,
                        evidence->>'value_overlap_pct' AS overlap,
                        exceptions->'items' AS unmatched
                   FROM helix_graph_proposals
                  WHERE org_id=:o AND lake_id=:l
                  ORDER BY confidence DESC NULLS LAST"""),
            {"o": org, "l": lake},
        ):
            pct = "unmeasured" if r.measured_pct is None else f"{r.measured_pct}%"
            print(f"   [{r.state:<9}] {r.conflict_type:<12} action={r.proposed_action:<14} "
                  f"conf={r.confidence}  overlap={pct}")
            print(f"               {r.left_ref}  <->  {r.right_ref}")
            if r.err:
                print(f"               MEASUREMENT ERROR (not the same as "
                      f"unmeasured): {r.err[:70]}")
            if r.unmatched:
                print(f"               unmatched values: "
                      f"{', '.join(str(x)[:24] for x in r.unmatched[:3])}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
