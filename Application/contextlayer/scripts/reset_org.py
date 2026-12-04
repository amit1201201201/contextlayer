"""Reset the org to a fresh-install state — the governed way first, then the sweep.

Deletes every lake (force — versions, grants and products go with it), every
connection and every model registration THROUGH THE API, so refusals and
ledger entries happen exactly as they would for a user. Then sweeps residual
org rows from every tenant table EXCEPT the deliberate survivors:

  · helix_ledger_entries        — append-only evidence. The estate can go;
                                  the record that it existed does not.
  · node/edge type registries,
    type constraints            — the platform's type system, not user data.
  · ontology packs + items      — the Catalogue's shelf inventory.
  · classification rules,
    certification/SLA policies,
    control-plane allowlist     — platform configuration.

    python scripts/reset_org.py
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
ORG = "aaaaaaaa-0000-4000-8000-000000000001"

KEEP = {
    "helix_ledger_entries",
    "helix_node_type_registry", "helix_edge_type_registry",
    "helix_type_constraints",
    "helix_ontology_packs", "helix_pack_items",
    "helix_classification_rules", "helix_certification_policies",
    "helix_sla_policies", "helix_queue_assignment_rules",
    "helix_global_control_plane_allowlist",
}


def main() -> int:
    cl = TestClient(app)
    H = {"X-Helix-Org": ORG, "X-Helix-User": "cccccccc-0000-4000-8000-000000000009",
         "X-Helix-Role": "admin", "X-Helix-Scopes": "root"}

    print("== 1 · Lakes (and everything that hangs off them), via the API ==")
    for lake in cl.get(f"{B}/lakes", headers=H).json().get("lakes", []):
        r = cl.delete(f"{B}/lakes/{lake['id']}", headers=H, params={"force": True})
        print(f"  {lake['name']}: {r.status_code}"
              + ("" if r.status_code < 300 else f" — {r.text[:120]}"))

    print("== 2 · Connections, via the API ==")
    conns = cl.get(f"{B}/connections", headers=H).json()
    for c in conns.get("connections", conns if isinstance(conns, list) else []):
        r = cl.delete(f"{B}/connections/{c['id']}", headers=H, params={"force": True})
        print(f"  {c.get('name')}: {r.status_code}"
              + ("" if r.status_code < 300 else f" — {r.text[:120]}"))

    print("== 3 · Model registrations, via the API ==")
    models = cl.get(f"{B}/catalogue/models", headers=H).json()
    for m in models.get("models", models if isinstance(models, list) else []):
        r = cl.delete(f"{B}/catalogue/models/{m['id']}", headers=H)
        print(f"  {m.get('name')}: {r.status_code}"
              + ("" if r.status_code < 300 else f" — {r.text[:120]}"))

    print("== 4 · Residual sweep (org-scoped, FK-safe by repetition) ==")
    eng = get_migration_engine()
    with eng.connect() as c:
        tables = [r[0] for r in c.execute(T(
            "SELECT tablename FROM pg_tables WHERE schemaname='public' "
            "AND tablename LIKE 'helix_%' AND tablename NOT LIKE 'alembic%'"
        ))]
    tables = [t for t in tables if t not in KEEP and t != "alembic_version_helix"]
    total = 0
    for _pass in range(6):
        progress = 0
        for t in tables:
            try:
                with eng.begin() as c:
                    has_org = c.execute(T(
                        "SELECT 1 FROM information_schema.columns "
                        "WHERE table_name=:t AND column_name='org_id'"), {"t": t}).first()
                    if not has_org:
                        continue
                    n = c.execute(T(f"DELETE FROM {t} WHERE org_id = :o"),
                                  {"o": ORG}).rowcount
                    if n:
                        print(f"  swept {t}: {n}")
                        progress += n
            except Exception:  # noqa: BLE001 — FK ordering; the next pass gets it
                continue
        total += progress
        if progress == 0:
            break
    print(f"  swept {total} residual row(s) in total")

    print("== 5 · Verify the fresh-install state ==")
    ok = True
    with eng.connect() as c:
        for t in tables:
            has_org = c.execute(T(
                "SELECT 1 FROM information_schema.columns "
                "WHERE table_name=:t AND column_name='org_id'"), {"t": t}).first()
            if not has_org:
                continue
            n = c.execute(T(f"SELECT count(*) FROM {t} WHERE org_id=:o"),
                          {"o": ORG}).scalar()
            if n:
                ok = False
                print(f"  [RESIDUE] {t}: {n}")
        ledger = c.execute(T(
            "SELECT count(*) FROM helix_ledger_entries WHERE org_id=:o"), {"o": ORG}).scalar()
        packs = c.execute(T("SELECT count(*) FROM helix_ontology_packs")).scalar()
    lakes = cl.get(f"{B}/lakes", headers=H).json().get("lakes", [])
    conns2 = cl.get(f"{B}/connections", headers=H).json()
    conns2 = conns2.get("connections", conns2 if isinstance(conns2, list) else [])
    models2 = cl.get(f"{B}/catalogue/models", headers=H).json()
    models2 = models2.get("models", models2 if isinstance(models2, list) else [])
    print(f"  lakes: {len(lakes)} · connections: {len(conns2)} · models: {len(models2)}")
    print(f"  kept: ledger {ledger} entries (append-only evidence) · "
          f"{packs} ontology packs (Catalogue shelf) · type registries")
    if not lakes and not conns2 and not models2 and ok:
        print("\nFresh-install state confirmed. Start again at Catalogue → Connections.")
        return 0
    print("\nResidue remains — see above.")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
