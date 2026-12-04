"""Run ``helix_reconcile_grants()`` out of band.

Normally this is the last statement of every migration — that is what converts
*"somebody must remember to write the permission when they add a table"* into
*"the migration does it, and the build fails if it did not."*

This script exists for the case the standing rule cannot cover: an object
created outside the migration path (an emergency fix, an operator at a console)
gets whatever the defaults happen to give it, and nobody reviews that.
"""
from __future__ import annotations

import sys

import psycopg


def main() -> int:
    if len(sys.argv) < 2:
        print("usage: reconcile_grants.py <owner_url>", file=sys.stderr)
        return 2
    url = sys.argv[1].replace("-pooler.", ".")
    with psycopg.connect(url, autocommit=True, connect_timeout=30) as conn, conn.cursor() as cur:
        cur.execute("SELECT helix_reconcile_grants()")
        print(f"relations reconciled: {cur.fetchone()[0]}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
