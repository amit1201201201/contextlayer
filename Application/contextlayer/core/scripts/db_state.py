"""Show what actually exists in the database.

Useful when a migration reports success and the tables are not there — which
happens more often than it should, because a rolled-back transaction and a
successful one look identical in a log tail.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

import psycopg

REPO_ROOT = Path(__file__).resolve().parents[3]


def _url() -> str:
    raw = os.environ.get("HELIX_MIGRATION_DATABASE_URL")
    if not raw:
        env = REPO_ROOT / ".env"
        for line in env.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line.startswith("HELIX_MIGRATION_DATABASE_URL=") and not line.startswith("#"):
                raw = line.split("=", 1)[1].strip().strip('"').strip("'")
                break
    if not raw:
        raise SystemExit("no HELIX_MIGRATION_DATABASE_URL")
    return raw.replace("postgresql+psycopg://", "postgresql://").replace("-pooler.", ".")


def main() -> int:
    with psycopg.connect(_url(), connect_timeout=30) as conn, conn.cursor() as cur:
        cur.execute(
            """
            SELECT c.relkind, c.relname, c.relrowsecurity, c.relforcerowsecurity
            FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
            WHERE n.nspname = 'public' AND c.relkind IN ('r','p','v','m')
            ORDER BY c.relkind, c.relname
            """
        )
        rows = cur.fetchall()
        tables = [r for r in rows if r[0] in ("r", "p")]
        views = [r for r in rows if r[0] == "v"]
        print(f"tables: {len(tables)}   views: {len(views)}")
        for kind, name, rls, force in tables:
            flag = "RLS+FORCE" if (rls and force) else ("RLS" if rls else "-")
            print(f"  [{kind}] {name:<40} {flag}")
        for kind, name, _, _ in views:
            print(f"  [v] {name}")

        cur.execute(
            "SELECT to_regclass('public.alembic_version_helix') IS NOT NULL, "
            "to_regclass('public.alembic_version') IS NOT NULL, "
            "to_regclass('public.alembic_version_platform') IS NOT NULL"
        )
        h, a, p = cur.fetchone()
        print(f"\nlineage tables — helix:{h} agentcore:{a} platform:{p}")
        if h:
            cur.execute("SELECT version_num FROM alembic_version_helix")
            print("  helix head:", [r[0] for r in cur.fetchall()])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
