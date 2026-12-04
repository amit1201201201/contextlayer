"""One-time unblock: import the shipped default classification ruleset for
every org that has at least one connection.

`helix_classification_rules` ships empty. Discovery now bootstraps the generic
proposal pack for a tenant that has no rules, so this script is retained for
operators who want to seed every existing organisation before its next
discovery run.

Idempotent: `import_ruleset` inserts `ON CONFLICT DO NOTHING`, so running this
again (or after the real import UI exists) just skips rows already present.

Usage::

    python scripts/seed_default_classification_rules.py
"""
from __future__ import annotations

import sys
from pathlib import Path

from sqlalchemy import text as sqltext

CORE_ROOT = Path(__file__).resolve().parents[1]
if str(CORE_ROOT) not in sys.path:
    sys.path.insert(0, str(CORE_ROOT))

from app.connect import classify  # noqa: E402
from app.db.session import Principal, get_engine, unit_of_work  # noqa: E402


def main() -> None:
    rules = classify.load_default_ruleset()

    # Same "who has connections" query the Pulse worker uses to find every org
    # actually in use (`app/jobs/worker.py::sweep_all_tenants`) — the rules a
    # source's discovered objects need are only useful in an org that has a
    # source at all.
    with get_engine().connect() as conn:
        org_ids = conn.execute(
            sqltext("SELECT DISTINCT org_id FROM helix_connections")
        ).scalars().all()

    if not org_ids:
        print("No orgs with connections found — nothing to seed.")
        return

    for org_id in org_ids:
        with unit_of_work(Principal(user_id=None, org_id=org_id)) as scoped:
            result = classify.import_ruleset(
                scoped, rules, provenance="builtin", ruleset_key="helix.generic-signals",
            )
        print(f"org {org_id}: imported {result['imported']}, "
              f"already present {result['skipped_already_present']}")


if __name__ == "__main__":
    main()
