#!/usr/bin/env python3
"""Two organisations. Does the database actually refuse to mix them?

    PLATFORM_DATABASE_URL=postgresql://... python platform/backend/tests/test_tenant_isolation.py

THIS IS THE TEST THE WHOLE DESIGN RESTS ON. Everything else in this programme —
the prefixes, the nine roles, FORCE ROW LEVEL SECURITY on 90 tables, the
composite foreign keys, the fail-closed accessor — exists so that this test
passes for a reason other than luck.

It connects as `platform_app_rw`, NOT as postgres. That distinction is the
entire point:

  * postgres is a SUPERUSER, and a superuser bypasses row-level security
    unconditionally. FORCE does not help. Running this as postgres would pass
    every assertion below while proving nothing whatsoever.
  * platform_app_rw owns no table, so the owner exemption cannot apply, and is
    NOBYPASSRLS, so the policies genuinely bind it.

That is also exactly why decision 001 matters: if AgentCore connects to
production as the Flexible Server administrator, its side of this boundary has
the property `postgres` has here, and no test on this side can tell you.
"""

from __future__ import annotations

import asyncio
import os
import sys
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import _loop_policy  # noqa: F401,E402  -- psycopg + Windows; see the module

from sqlalchemy import event, text  # noqa: E402

from app.db.session import build_engine, operator_tx, tenant_tx  # noqa: E402

ORG_A = uuid.UUID("aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa")
ORG_B = uuid.UUID("bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb")

PASSED: list[str] = []
FAILED: list[str] = []


def ok(what: str) -> None:
    PASSED.append(what)
    print(f"  ok    {what}")


def bad(what: str, detail: str = "") -> None:
    FAILED.append(what)
    print(f"  FAIL  {what}")
    if detail:
        print(f"        {detail}")


async def seed(admin_engine) -> None:
    """Create two orgs and one workspace in each, as the platform operator."""
    async with operator_tx(admin_engine) as conn:
        for org, slug in ((ORG_A, "org-a"), (ORG_B, "org-b")):
            await conn.execute(text("""
                INSERT INTO platform_organizations
                  (id, name, tier)
                VALUES (:id, :name, 'enterprise')
                ON CONFLICT (id) DO NOTHING
            """), {"id": org, "slug": slug, "name": slug.upper()})

    # The workspaces are tenant-owned, so each is written inside its own
    # tenant transaction -- which is itself part of what is under test.
    for org, key in ((ORG_A, "finance"), (ORG_B, "finance")):
        async with tenant_tx(admin_engine, org) as conn:
            await conn.execute(text("""
                INSERT INTO platform_org_units (org_id, kind, key, name, scope_path, status)
                VALUES (:org, 'workspace', :key, :name, :path, 'active')
                ON CONFLICT (org_id, kind, key) DO NOTHING
            """), {"org": org, "key": key, "name": f"{key} ({org})",
                   "path": f"org.{'a' if org == ORG_A else 'b'}.{key}"})


APP_ROLE = "platform_app_rw"


async def _is_superuser(engine) -> bool:
    async with engine.connect() as conn:
        return bool((await conn.execute(text(
            "SELECT rolsuper FROM pg_roles WHERE rolname = current_user"))).scalar())


def _as_app_role(engine):
    """Every connection of this engine runs as the application role."""
    @event.listens_for(engine.sync_engine, "connect")
    def _switch(dbapi_conn, _record):  # noqa: ANN001
        async def run(raw):  # noqa: ANN001
            await raw.execute(f"SET ROLE {APP_ROLE}")
            if hasattr(raw, "commit"):  # psycopg opens a transaction; asyncpg runs it outside one
                await raw.commit()
        dbapi_conn.run_async(run)
    return engine


async def main() -> int:
    dsn = os.environ.get("PLATFORM_DATABASE_URL")
    if not dsn:
        print("SKIP: PLATFORM_DATABASE_URL is not set.")
        print("      This is the test the design rests on; it cannot run without a database.")
        return 0

    admin = build_engine(dsn)
    await seed(admin)

    # Connect as the APPLICATION role. See the module docstring for why running
    # this as postgres would pass while proving nothing.
    app_dsn = os.environ.get("PLATFORM_APP_DATABASE_URL")
    if app_dsn:
        app = build_engine(app_dsn)
    elif await _is_superuser(admin):
        # No app-role credentials (a local database): a superuser can BECOME
        # the role, which binds it exactly as logging in as it would (G9).
        app = _as_app_role(build_engine(dsn))
    else:
        print("SKIP: PLATFORM_APP_DATABASE_URL is not set (must connect as platform_app_rw).")
        print("      Running as postgres would pass every assertion and prove nothing:")
        print("      a superuser bypasses RLS unconditionally and FORCE does not help.")
        await admin.dispose()
        return 0

    print("\n=== 1 · each org sees exactly its own rows ===")
    for org, other in ((ORG_A, ORG_B), (ORG_B, ORG_A)):
        async with tenant_tx(app, org) as conn:
            rows = (await conn.execute(
                text("SELECT org_id FROM platform_org_units"))).scalars().all()
        if rows and all(r == org for r in rows):
            ok(f"org {str(org)[:8]} sees {len(rows)} row(s), all its own")
        else:
            bad(f"org {str(org)[:8]} saw foreign rows", f"{rows}")

    print("\n=== 2 · a targeted read of the OTHER org's row returns nothing ===")
    async with tenant_tx(app, ORG_A) as conn:
        n = (await conn.execute(
            text("SELECT count(*) FROM platform_org_units WHERE org_id = :o"),
            {"o": ORG_B})).scalar()
    if n == 0:
        ok("explicitly asking for org B's rows, as org A, returns 0")
    else:
        bad("org A could read org B by naming it", f"count={n}")

    print("\n=== 3 · writing a row STAMPED for another org is refused ===")
    # WITH CHECK on the tenant_isolation policy is what stops this. Without it
    # a tenant could write INTO another tenant, which is worse than reading.
    async with tenant_tx(app, ORG_A) as conn:
        try:
            await conn.execute(text("""
                INSERT INTO platform_org_units (org_id, kind, key, name, scope_path, status)
                VALUES (:o, 'workspace', 'smuggled', 'x', 'org.b.smuggled', 'active')
            """), {"o": ORG_B})
            bad("org A inserted a row owned by org B")
        except Exception as exc:  # noqa: BLE001
            if "policy" in str(exc).lower() or "violates" in str(exc).lower():
                ok("org A cannot insert a row stamped for org B (WITH CHECK)")
            else:
                bad("insert failed for the wrong reason", str(exc)[:160])

    print("\n=== 4 · no tenant context at all -> fail CLOSED, not empty ===")
    try:
        async with operator_tx(app) as conn:
            await conn.execute(text("SELECT count(*) FROM platform_org_units"))
        bad("an unscoped read of a tenant table succeeded")
    except Exception as exc:  # noqa: BLE001
        if "tenant context not set" in str(exc):
            ok("unscoped read RAISES 'tenant context not set' rather than returning 0")
        else:
            bad("unscoped read failed for the wrong reason", str(exc)[:160])

    print("\n=== 5 · the role itself is not privileged ===")
    async with operator_tx(app) as conn:
        row = (await conn.execute(text(
            "SELECT current_user, rolsuper, rolbypassrls FROM pg_roles "
            "WHERE rolname = current_user"))).one()
    who, is_super, bypass = row
    if who.startswith("platform_") and not is_super and not bypass:
        ok(f"connected as {who}: not SUPERUSER, not BYPASSRLS")
    else:
        bad(f"connected as {who}", f"super={is_super} bypassrls={bypass}")
    if who == "postgres":
        bad("THIS RUN PROVED NOTHING — postgres bypasses RLS unconditionally")

    print("\n=== 6 · the app role cannot reach the other products ===")
    for foreign in ("helix_lakes", "agentcore_user"):
        async with operator_tx(app) as conn:
            exists = (await conn.execute(
                text("SELECT to_regclass(:t) IS NOT NULL"), {"t": foreign})).scalar()
            if not exists:
                continue
            try:
                await conn.execute(text(f"SELECT 1 FROM {foreign} LIMIT 1"))  # noqa: S608
                bad(f"platform role could read {foreign}")
            except Exception as exc:  # noqa: BLE001
                if "permission denied" in str(exc).lower():
                    ok(f"permission denied on {foreign}")
                else:
                    bad(f"{foreign} failed for the wrong reason", str(exc)[:120])

    await app.dispose()
    # The two orgs are test fixtures; left behind they show up in every org list.
    async with operator_tx(admin) as conn:
        await conn.execute(text("DELETE FROM platform_org_units WHERE org_id IN (:a, :b)"), {"a": ORG_A, "b": ORG_B})
        await conn.execute(text("DELETE FROM platform_organizations WHERE id IN (:a, :b)"), {"a": ORG_A, "b": ORG_B})
    await admin.dispose()

    print(f"\n{len(PASSED)} passed, {len(FAILED)} failed")
    return 1 if FAILED else 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
