#!/usr/bin/env python3
"""Give the Helix dev sign-in identities the role bindings they never had.

    python scripts/seed_dev_role_bindings.py <database-url>
    python scripts/seed_dev_role_bindings.py <database-url> --revoke
    python scripts/seed_dev_role_bindings.py --selftest

WHY THIS EXISTS

`GET /helix/api/v1/auth/config` advertises five development identities, and
`POST /auth/signin` will happily mint a session for any of them. **None of them
holds a single role binding in the control plane.**

With a control plane configured, `CapabilitiesClient.capabilities_for` asks it
what the subject may do, gets an empty list back, and every route guarded by
`requires(...)` answers:

    capability.denied -- "This identity carries no capabilities in this workspace."

So the advertised way to sign in to a local Helix produces an identity that can
do nothing. `scripts/walk_product_lifecycle.py` -- the repo's own end-to-end
harness -- fails on its second step, creating a lake. It reads as a broken
build or a bug in whatever was last changed; it is neither. The dev-mode
capability map (`_dev_capabilities`) is permissive and would have covered this,
but it is unreachable the moment `HELIX_PLATFORM_BASE_URL` is set, which is the
normal local configuration.

WHAT IT DOES NOT DO

It does not touch identities outside the dev fixture org, so it cannot widen a
real person's authority. It grants each dev identity the Helix role its own
`auth/config` entry already claims it has -- the binding is made to agree with
the advertisement, not the other way round.

`--revoke` removes exactly what this script added, by matching the grant
reason, so a machine can be put back.
"""

from __future__ import annotations

import argparse
import sys
import uuid

#: The fixture org `POST /auth/signin` issues sessions for. Everything below is
#: scoped to it: this script must not be able to touch a real tenant.
DEV_ORG = "aaaaaaaa-0000-4000-8000-000000000001"

#: The scope the dev identities carry (`scope_paths: ["org_a"]` in auth/config).
#: `capabilities_for` sends `principal.scope_paths[0]`, so a binding at any
#: other path resolves to nothing and looks exactly like no binding at all.
DEV_SCOPE = "org_a"

#: dev identity id -> (subject uuid, the `platform_roles.key` it claims)
#: Taken from `auth/config`; the point is to make the binding match the claim.
IDENTITIES: dict[str, tuple[str, str]] = {
    "creator": ("aaaaaaaa-3333-4000-8000-000000000001", "creator"),
    "workspace_admin": ("aaaaaaaa-3333-4000-8000-000000000002", "workspace_admin"),
    "reviewer": ("aaaaaaaa-3333-4000-8000-000000000003", "reviewer"),
    "domain_admin": ("aaaaaaaa-3333-4000-8000-000000000008", "workspace_admin"),
    "super_admin": ("aaaaaaaa-3333-4000-8000-000000000009", "super_admin"),
}

REASON = "local dev fixture: lets the Helix dev sign-in identities act in their own org"


def run(url: str, revoke: bool) -> int:
    import psycopg

    with psycopg.connect(url, autocommit=True) as conn, conn.cursor() as cur:
        if revoke:
            cur.execute(
                "DELETE FROM platform_role_bindings WHERE org_id = %s AND grant_reason = %s",
                (DEV_ORG, REASON),
            )
            print(f"  removed {cur.rowcount} dev binding(s)")
            return 0

        cur.execute("SELECT key, id FROM platform_roles WHERE app = 'helix'")
        roles = dict(cur.fetchall())
        missing = sorted({k for _, k in IDENTITIES.values()} - set(roles))
        if missing:
            print(f"  no such helix role(s): {missing}. Is the catalogue seeded?", file=sys.stderr)
            return 1

        added = 0
        for name, (subject, role_key) in sorted(IDENTITIES.items()):
            cur.execute(
                "SELECT 1 FROM platform_role_bindings "
                "WHERE org_id = %s AND subject_id = %s AND role_id = %s "
                "  AND scope_path = %s AND revoked_at IS NULL",
                (DEV_ORG, subject, roles[role_key], DEV_SCOPE),
            )
            if cur.fetchone():
                print(f"  ok      {name:16} already bound as {role_key}")
                continue
            cur.execute(
                """
                INSERT INTO platform_role_bindings
                    (id, org_id, kind, subject_type, subject_id, role_id,
                     scope_type, scope_path, valid_from, granted_by,
                     grant_reason, source, data_class, created_at)
                VALUES (%s, %s, 'binding', 'user', %s, %s,
                        'org', %s, now(), %s, %s, 'manual',
                        'operational_metadata', now())
                """,
                (str(uuid.uuid4()), DEV_ORG, subject, roles[role_key],
                 DEV_SCOPE, subject, REASON),
            )
            added += 1
            print(f"  bound   {name:16} -> helix {role_key}")

        print(f"\n  {added} binding(s) added. "
              "Sign in at /helix/ with any dev identity; capabilities now resolve.")
    return 0


def selftest() -> None:
    """The guard rails that make this safe to run on a shared machine."""
    # Every identity is inside the fixture org's subject range. A typo that
    # pointed at a real principal is the one way this could do harm.
    for name, (subject, _role) in IDENTITIES.items():
        assert subject.startswith("aaaaaaaa-3333-"), (name, subject)
        uuid.UUID(subject)
    uuid.UUID(DEV_ORG)
    assert DEV_ORG.startswith("aaaaaaaa-0000-"), DEV_ORG

    # The revoke path must match on something this script alone writes, or it
    # would delete bindings somebody made by hand.
    assert "local dev fixture" in REASON

    # The scope has to be the one `auth/config` advertises; a binding at any
    # other path resolves to nothing and is indistinguishable from no binding.
    assert DEV_SCOPE == "org_a"

    print("seed_dev_role_bindings selftest: ok")


if __name__ == "__main__":
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("url", nargs="?", help="PostgreSQL URL holding platform_role_bindings")
    ap.add_argument("--revoke", action="store_true", help="remove what this script added")
    ap.add_argument("--selftest", action="store_true")
    args = ap.parse_args()

    if args.selftest:
        selftest()
        raise SystemExit(0)
    if not args.url:
        ap.error("a database URL is required (or use --selftest)")
    raise SystemExit(run(args.url, args.revoke))
