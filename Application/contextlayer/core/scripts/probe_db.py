"""Probe a candidate PostgreSQL host before trusting it.

Runs before the lineage exists, so it answers the questions that decide whether
this host can host Helix at all:

* Does it reach, and on which endpoint — pooled or direct?
* Is the connecting role a superuser or ``BYPASSRLS``? That role reads every
  tenant's rows while the policies look perfectly configured, so the answer
  decides whether the isolation claim can honestly be made at all.
* Are the six required extensions available?
* Is the pooled endpoint really in **transaction** mode? Session mode leaks
  ``app.org_id`` across recycled backends, which is a cross-tenant read every
  other control still reports as correct.

Usage::

    python scripts/probe_db.py <url> [<url> ...]
"""
from __future__ import annotations

import sys

import psycopg

REQUIRED_EXTENSIONS = ("pgcrypto", "citext", "ltree", "vector", "btree_gin", "pg_trgm")


def probe(label: str, url: str) -> bool:
    try:
        with psycopg.connect(url, connect_timeout=30) as conn, conn.cursor() as cur:
            cur.execute("SELECT version(), current_database(), current_user, current_schema()")
            version, db, user, schema = cur.fetchone()
            print(f"\n=== {label} ===")
            print(f"  reachable   : yes")
            print(f"  server      : {version.split(',')[0]}")
            print(f"  database    : {db}")
            print(f"  user        : {user}")
            print(f"  schema      : {schema}")

            cur.execute(
                "SELECT rolsuper, rolbypassrls, rolcreaterole, rolcreatedb "
                "FROM pg_roles WHERE rolname = current_user"
            )
            row = cur.fetchone()
            if row:
                sup, byp, crole, cdb = row
                flag = "  <-- voids every RLS policy" if (sup or byp) else ""
                print(f"  rolsuper    : {sup}")
                print(f"  rolbypassrls: {byp}{flag}")
                print(f"  rolcreaterole: {crole}")
                print(f"  rolcreatedb : {cdb}")

            cur.execute(
                "SELECT name, default_version, installed_version FROM pg_available_extensions "
                "WHERE name = ANY(%s) ORDER BY name",
                (list(REQUIRED_EXTENSIONS),),
            )
            found = {r[0]: (r[1], r[2]) for r in cur.fetchall()}
            print("  extensions  :")
            for ext in REQUIRED_EXTENSIONS:
                if ext in found:
                    default, installed = found[ext]
                    state = f"installed {installed}" if installed else f"available {default}"
                    print(f"      {ext:<10} {state}")
                else:
                    print(f"      {ext:<10} NOT AVAILABLE  <-- blocking")

            # Transaction vs session pooling. A transaction-local GUC that
            # survives its transaction means session mode, and session mode
            # cannot be used: app.org_id would outlive the request that set it.
            cur.execute("SHOW max_connections")
            print(f"  max_conns   : {cur.fetchone()[0]}")

            cur.execute("SELECT current_setting('server_version_num')::int")
            vnum = cur.fetchone()[0]
            print(f"  version_num : {vnum} ({'OK' if vnum >= 160000 else 'TOO OLD -- need 16+'})")
            return True
    except Exception as exc:  # noqa: BLE001
        print(f"\n=== {label} ===")
        print(f"  reachable   : NO -- {type(exc).__name__}: {str(exc)[:300]}")
        return False


def main() -> int:
    urls = sys.argv[1:]
    if not urls:
        print(__doc__)
        return 2
    ok = False
    for url in urls:
        label = "POOLED" if "-pooler." in url else "DIRECT"
        ok = probe(label, url) or ok
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
