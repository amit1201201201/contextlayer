"""`/me/orgs?product=X` must return only scopes where X is actually held.

    PLATFORM_DATABASE_URL=... PLATFORM_SERVICE_KEY=... \
      python platform/backend/tests/test_me_orgs_scopes_are_product_scoped.py

WHAT THIS GUARDS. `product` filtered which ORGANISATIONS came back and nothing
else -- the `scope_paths` array inside each one still aggregated every binding
the person held there, from BOTH products. Helix resolves its capabilities at
`scope_paths[0]`, and `array_agg(DISTINCT ...)` sorts, so `[0]` was the
shallowest scope from either product.

WHY THAT WAS INVISIBLE. Nothing errored. A Workspace Admin of
`org.pwc.finance` who was also an AgentCore Department Admin at `org.pwc` got
`[0] = org.pwc`, the control plane correctly answered that they hold no Helix
actions THERE, `_areas_for` turned the empty list into `none` for every area,
and the navigation rail rendered empty -- a product that looked broken to
whoever signed in, with no failure anywhere to find. A Super Admin, whose
Helix binding sits at the shallowest scope they hold, saw everything, which is
what made it read as a permissions quirk rather than a bug.

THE ASSERTION IS THE PROPERTY, NOT A FIXTURE. It reads whoever is really in
the database and requires that every scope returned for a product is one the
person holds a binding of THAT product at. It needs no seeding, mutates
nothing, and it fails the moment the filter is dropped again.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import httpx
from sqlalchemy import create_engine, text

BASE = os.environ.get("PLATFORM_BASE_URL", "http://127.0.0.1:8007").rstrip("/")
KEY = os.environ.get("PLATFORM_SERVICE_KEY", "")
DB = os.environ.get("PLATFORM_DATABASE_URL", "")


def main() -> int:
    if not (KEY and DB):
        print("SKIP: PLATFORM_SERVICE_KEY and PLATFORM_DATABASE_URL are required")
        return 0

    engine = create_engine(DB.replace("+asyncpg", "+psycopg"))
    with engine.begin() as conn:
        # The truth to check the endpoint against: which scopes each person
        # holds a binding at, per product. Keyed by PERSON, because that is
        # what `/me/orgs` takes -- principals are per person per org.
        truth: dict[tuple[str, str], set[str]] = {}
        for row in conn.execute(text("""
            SELECT pr.person_id::text AS person, r.app, b.scope_path::text AS scope
              FROM platform_principals pr
              JOIN platform_role_bindings b
                ON b.subject_id = pr.id AND b.kind = 'binding'
               AND b.revoked_at IS NULL
               AND (b.valid_to IS NULL OR b.valid_to > now())
              JOIN platform_roles r ON r.id = b.role_id
             WHERE pr.deprovisioned_at IS NULL AND b.scope_path IS NOT NULL
               -- A PERSON, because `/me/orgs` is addressed BY person_id. Four
               -- of the nine bindings in a real database belong to service
               -- accounts, which carry no person -- so `truth` collected
               -- `(None, 'helix')` keys and `sorted()` raised comparing None
               -- to a str before a single request went out. The guard could
               -- not run at all on any database that has service accounts,
               -- which is every one of them.
               AND pr.person_id IS NOT NULL
        """)).mappings():
            truth.setdefault((row["person"], row["app"]), set()).add(row["scope"])

    if not truth:
        print("SKIP: no role bindings in this database to check")
        return 0

    failures: list[str] = []
    checked = 0
    with httpx.Client(timeout=10.0, headers={"X-Service-Key": KEY}) as client:
        for (person, app) in sorted(truth):
            res = client.get(f"{BASE}/platform/v1/me/orgs",
                             params={"person_id": person, "product": app})
            res.raise_for_status()
            returned = {s for org in res.json() for s in (org.get("scope_paths") or ())}
            if not returned:
                continue
            checked += 1

            # THE BUG, STATED AS A SET DIFFERENCE. A scope the endpoint hands
            # back for `product=helix` that the person holds no helix binding
            # at is a scope Helix will resolve capabilities at and get nothing
            # from.
            foreign = returned - truth[(person, app)]
            if foreign:
                failures.append(
                    f"  person {person} / product {app}: returned {sorted(foreign)}, "
                    f"but holds {app} bindings only at {sorted(truth[(person, app)])}")

            # And the scope Helix actually uses must be one of them. `[0]` of a
            # sorted array is the shallowest, which is the right default only
            # because a shallower binding genuinely reaches further.
            first = sorted(returned)[0]
            if first not in truth[(person, app)]:
                failures.append(
                    f"  person {person} / product {app}: scope_paths[0] = {first}, "
                    f"which holds no {app} binding -- this is the empty-rail case")

    if failures:
        print(f"FAIL: {len(failures)} problem(s) across {checked} person/product pairs")
        print("\n".join(failures))
        return 1

    print(f"PASS: {checked} person/product pairs, every scope returned is held "
          f"in the product asked for")
    return 0


if __name__ == "__main__":
    sys.exit(main())
