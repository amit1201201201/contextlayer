r"""Seed the source Postgres database (Neon) from sample_data/context_db.sql.

Loads the 31 HR/Finance tables + ~7,297 rows into an EMPTY database. Uses the
repo's bundled `psycopg` (no `psql` needed).

Usage (from the repo root):
    # PowerShell — connection string via env var (recommended):
    $env:NEON_DSN = "postgresql://<user>:<pass>@<host>/context_db?sslmode=require&channel_binding=require"
    .\.venv\Scripts\python.exe scripts\seed_neon.py

    # ...or pass it as an argument:
    .\.venv\Scripts\python.exe scripts\seed_neon.py "postgresql://<user>:<pass>@<host>/context_db?sslmode=require"

Safety: aborts if the target already has tables, so it never clobbers data.
To reseed, drop the tables first (or drop/recreate the database in the Neon console).
"""
from __future__ import annotations

import os
import pathlib
import sys

import psycopg

ROOT = pathlib.Path(__file__).resolve().parents[1]
SQL_FILE = ROOT / "sample_data" / "context_db.sql"


def main() -> int:
    dsn = sys.argv[1] if len(sys.argv) > 1 else os.environ.get("NEON_DSN")
    if not dsn:
        print("ERROR: pass the connection string as the first argument or set NEON_DSN.")
        return 2
    if not SQL_FILE.exists():
        print(f"ERROR: dump not found at {SQL_FILE}")
        return 2

    sql = SQL_FILE.read_text(encoding="utf-8")
    print(f"Loading {SQL_FILE.name} ({len(sql):,} bytes) …")

    try:
        conn = psycopg.connect(dsn, autocommit=True, connect_timeout=25)
    except Exception as e:  # noqa: BLE001
        print("CONNECT FAILED:", type(e).__name__, "-", str(e)[:300])
        return 1

    with conn:
        before = conn.execute(
            "select count(*) from information_schema.tables where table_schema='public'"
        ).fetchone()[0]
        if before:
            print(f"ABORT: target already has {before} public table(s). "
                  "Drop them (or recreate the database) before reseeding.")
            return 3

        res = conn.pgconn.exec_(sql.encode("utf-8"))  # runs the whole multi-statement dump
        if res.error_message:
            print("LOAD ERROR:", res.error_message.decode()[:400])
            return 1

        tables = conn.execute(
            "select count(*) from information_schema.tables where table_schema='public'"
        ).fetchone()[0]
        total = 0
        for (t,) in conn.execute(
            "select table_name from information_schema.tables where table_schema='public'"
        ).fetchall():
            total += conn.execute(f'select count(*) from "{t}"').fetchone()[0]
        print(f"Done. Tables created: {tables} · total rows: {total:,}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
