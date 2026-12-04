"""
Verify the Fortis proving ground — every source, and the collisions between them.

Run:
    python scripts/verify_env.py           # exits non-zero if anything is wrong

**What this is for.** Phase 0 exists so that every later claim can be made against
real sources. This script is how "real sources" stops being a claim: it connects
to each one, counts what is there, and asserts the specific properties the demo
depends on.

The section that matters most is COLLIDE. Anyone can seed three databases; the
demo only means something if the *same human* appears in all of them under
different keys, if two different people look confusingly alike, and if one
cross-system reference is wrong. Those are asserted here, so a future edit that
accidentally cleans up the data fails loudly instead of quietly making the
reconciliation demo trivial.

Sources not yet stood up are reported as SKIP with the reason, never omitted. A
verifier that silently ignores what is missing is how a gap survives to a demo.
"""

from __future__ import annotations

import sys
from pathlib import Path

import requests
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "helix" / "core"))

if hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass

CORPUS = ROOT / "deploy" / "sources" / "fortis-documents"
FHIR = "http://127.0.0.1:8200"
FHIR_TOKEN = "fortis-demo-token"

failures: list[str] = []
skips: list[str] = []
checks = 0


def check(label: str, ok: bool, detail: str = "") -> bool:
    global checks
    checks += 1
    print(f"  {'PASS' if ok else 'FAIL'}  {label}{'  — ' + detail if detail else ''}")
    if not ok:
        failures.append(label)
    return ok


def skip(label: str, reason: str) -> None:
    skips.append(label)
    print(f"  SKIP  {label}  — {reason}")


def _engines():
    from app.config import get_settings

    base = make_url(get_settings().migration_database_url)
    return {db: create_engine(base.set(database=db))
            for db in ("fortis_his", "fortis_crm", "fortis_billing")}


def main() -> int:
    print("Fortis proving ground\n")

    # ---------------------------------------------------------------- RELATIONAL
    print("RELATIONAL · three databases, three systems")
    try:
        E = _engines()
    except Exception as exc:  # noqa: BLE001
        check("connect to the source databases", False, str(exc)[:90])
        return _report()

    expected = {
        "fortis_his": {"patients": 400, "visits": 400, "doctors": 6, "hospitals": 3},
        "fortis_crm": {"contacts": 100, "accounts": 6, "opportunities": 10},
        "fortis_billing": {"policies": 7, "claims": 7, "insurers": 3, "tariffs": 7},
    }
    counts: dict[str, dict[str, int]] = {}
    for db, mins in expected.items():
        try:
            with E[db].connect() as c:
                counts[db] = {t: c.execute(text(f"SELECT count(*) FROM {t}")).scalar()
                              for t in mins}
                fks = c.execute(text(
                    "SELECT count(*) FROM information_schema.table_constraints "
                    "WHERE constraint_type='FOREIGN KEY' AND table_schema='public'")).scalar()
            for t, floor in mins.items():
                n = counts[db][t]
                check(f"{db}.{t}", n >= floor, f"{n:,} rows (need ≥{floor})")
            check(f"{db} declares foreign keys", fks > 0, f"{fks} FKs")
        except Exception as exc:  # noqa: BLE001
            check(f"{db} reachable", False, str(exc)[:90])

    # ---------------------------------------------------------------- COLLIDE
    print("\nCOLLIDE · the same humans, disagreeing across systems")
    try:
        with E["fortis_his"].connect() as h, E["fortis_crm"].connect() as m, \
                E["fortis_billing"].connect() as b:

            # One person, three names, three keys.
            his = h.execute(text(
                "SELECT full_name, date_of_birth FROM patients WHERE patient_id='PAT-000145'")).first()
            crm = m.execute(text(
                "SELECT display_name, date_of_birth FROM contacts WHERE client_id='CLI-88213'")).first()
            bil = b.execute(text(
                "SELECT holder_name, holder_dob FROM policies WHERE policy_no='ICL-2026-004417'")).first()
            names = {his[0], crm[0], bil[0]} if all((his, crm, bil)) else set()
            check("Rahul exists in all three systems", len(names) == 3,
                  " / ".join(sorted(names)) if names else "missing from one or more")
            check("...and all three agree on his date of birth",
                  bool(his and crm and bil) and his[1] == crm[1] == bil[1],
                  str(his[1]) if his else "")

            # The near-miss: two people who must NOT be merged.
            nairs = h.execute(text(
                "SELECT patient_id, date_of_birth, city FROM patients "
                "WHERE full_name='Vikram Nair' ORDER BY patient_id")).all()
            check("two distinct Vikram Nairs exist", len(nairs) == 2,
                  ", ".join(f"{r[0]} {r[1]}" for r in nairs))
            check("...same city, different birth dates — a genuine near-miss",
                  len(nairs) == 2 and nairs[0][2] == nairs[1][2] and nairs[0][1] != nairs[1][1])

            # The drift item: one field, two answers, neither obviously wrong.
            hp = h.execute(text("SELECT phone FROM patients WHERE patient_id='PAT-000212'")).scalar()
            cp = m.execute(text("SELECT phone FROM contacts WHERE client_id='CLI-88407'")).scalar()
            check("Anita's phone differs between HIS and CRM", hp != cp, f"{hp} vs {cp}")

            # The wrong external_ref, stated with confidence.
            bad = m.execute(text(
                "SELECT external_ref FROM contacts WHERE client_id='CLI-89902'")).scalar()
            dangling = h.execute(text(
                "SELECT count(*) FROM patients WHERE patient_id=:p"), {"p": bad}).scalar()
            check("one CRM external_ref is dangling", bad is not None and dangling == 0,
                  f"CLI-89902 -> {bad}, {dangling} matching patients")

            # The cross-system reference that is not, and cannot be, a foreign key.
            ref = b.execute(text("SELECT visit_ref FROM claims WHERE claim_id='CLM-700110'")).scalar()
            hit = h.execute(text(
                "SELECT count(*) FROM visits WHERE visit_id=:v"), {"v": ref}).scalar()
            check("claims.visit_ref resolves into the HIS — by inference only",
                  hit == 1, f"'{ref}' matches {hit} visit, with no constraint asserting it")

            # Email cannot carry identity on its own. If this ever reads high,
            # the fixture has been cleaned up and the demo has become trivial.
            pe = {e for e in h.execute(text(
                "SELECT lower(email) FROM patients WHERE email IS NOT NULL")).scalars()}
            ce = {e for e in m.execute(text(
                "SELECT lower(email) FROM contacts WHERE email IS NOT NULL")).scalars()}
            pat_total = counts["fortis_his"]["patients"]
            pct = len(pe & ce) / max(1, pat_total) * 100
            check("email resolves well under half of patients", pct < 50,
                  f"{len(pe & ce)} of {pat_total} patients ({pct:.1f}%) — the rest need a human")
    except Exception as exc:  # noqa: BLE001
        check("cross-source collision checks", False, str(exc)[:100])
    finally:
        for e in E.values():
            e.dispose()

    # ---------------------------------------------------------------- DOCUMENTS
    print("\nDOCUMENTS · the unstructured corpus")
    if not CORPUS.exists():
        check("corpus present", False, "run scripts/seed_fortis_files.py")
    else:
        files = [f for f in CORPUS.rglob("*") if f.is_file()]
        by_ext: dict[str, int] = {}
        for f in files:
            by_ext[f.suffix.lower()] = by_ext.get(f.suffix.lower(), 0) + 1
        check("corpus populated", len(files) >= 15,
              f"{len(files)} files · " + " ".join(f"{k}×{v}" for k, v in sorted(by_ext.items())))
        check("scanned PDFs present", len(list((CORPUS / "policies" / "scanned").glob("*.pdf"))) >= 2)
        check("an unreadable file is present", (CORPUS / "unreadable").exists(),
              "so refusal-with-a-reason can be tested")
        print("       (run scripts/verify_corpus.py for the 26 content-level assertions)")

    # ---------------------------------------------------------------- FHIR
    print("\nFHIR · the API-shaped source")
    hdr = {"Authorization": f"Bearer {FHIR_TOKEN}"}
    try:
        health = requests.get(f"{FHIR}/health", timeout=8).json()
        check("service is up", health.get("status") == "ok",
              " ".join(f"{k}={v}" for k, v in health.get("resources", {}).items()))

        anon = requests.get(f"{FHIR}/fhir/R4/Patient", timeout=8)
        check("unauthenticated requests are refused", anon.status_code == 401,
              f"HTTP {anon.status_code}")
        check("...with a FHIR OperationOutcome, not a bare error",
              anon.json().get("resourceType") == "OperationOutcome")

        cap = requests.get(f"{FHIR}/fhir/R4/metadata", timeout=8).json()
        params = {p["name"] for r in cap["rest"][0]["resource"] for p in r["searchParam"]}
        check("CapabilityStatement declares _lastUpdated", "_lastUpdated" in params,
              "so incremental capture is a fact about the server, not an assumption")

        first = requests.get(f"{FHIR}/fhir/R4/Encounter?_count=5&_offset=0",
                             headers=hdr, timeout=8).json()
        last = requests.get(f"{FHIR}/fhir/R4/Encounter?_count=5&_offset=10",
                            headers=hdr, timeout=8).json()
        check("paging emits a next cursor",
              any(l["relation"] == "next" for l in first["link"]))
        check("...and stops emitting it on the last page",
              all(l["relation"] != "next" for l in last["link"]),
              "a connector that never sees the end never terminates")

        # The watermark round trip, end to end.
        from datetime import datetime, timezone
        mark = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
        before = requests.get(f"{FHIR}/fhir/R4/Patient?_lastUpdated=gt{mark}",
                              headers=hdr, timeout=8).json()["total"]
        rid = "7f3c1a92-5d4e-4b21-9c8a-11ee20b41a03"
        requests.post(f"{FHIR}/admin/touch", params={"resource_id": rid}, headers=hdr, timeout=8)
        after = requests.get(f"{FHIR}/fhir/R4/Patient?_lastUpdated=gt{mark}",
                             headers=hdr, timeout=8).json()["total"]
        check("a modification is detectable by watermark", before == 0 and after == 1,
              f"{before} changed before the touch, {after} after")
    except requests.RequestException as exc:
        skip("FHIR service", f"not running — start it with "
                             f"`python deploy/sources/fhir_service/app.py` ({type(exc).__name__})")

    # ---------------------------------------------------------------- DEFERRED
    print("\nDEFERRED · sources whose connectors are not built yet")
    print("  These are reported, not hidden. Each is stood up when its connector")
    print("  phase begins, rather than installed now and left unused.")
    skip("MinIO (object storage)", "single Windows binary; needed at Phase 3.4")
    skip("MongoDB (schemaless discovery)", "native installer; needed at Phase 3.6")
    skip("Redpanda (change feed, tier T1)", "needs a container runtime; Phase 3.7")

    return _report()


def _report() -> int:
    print()
    if failures:
        print(f"{len(failures)} of {checks} checks FAILED:")
        for f in failures:
            print(f"  · {f}")
        return 1
    print(f"all {checks} checks passed" + (f" · {len(skips)} skipped" if skips else ""))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
