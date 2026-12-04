#!/usr/bin/env python
"""Live smoke test for `app.connect.databricks.DatabricksConnector`.

Same shape and caveat as `smoke_test_bigquery.py`/`smoke_test_snowflake.py`:
not a pytest file, hits a real Databricks workspace, run by a person on
demand, never CI.

This one's key check is **timing** — the whole reason `discover()` and the
rest of this connector go through two different clients is so that browsing
a catalog never wakes a stopped SQL warehouse. Stop your warehouse before
running this (or just run it while it happens to be stopped) and watch the
printed timings: `discover()` should return in well under a second;
`profile()`'s first call may take up to 5 minutes if the warehouse was
stopped. If `discover()` is also slow, the REST-vs-SQL split isn't achieving
what it's designed for and that's worth investigating before trusting this
connector's cold-start story.

Usage:

    export HELIX_DBX_HOSTNAME=dbc-a1b2c3d4-e5f6.cloud.databricks.com
    export HELIX_DBX_HTTP_PATH=/sql/1.0/warehouses/abc123def456
    export HELIX_DBX_CATALOG=main
    export HELIX_DBX_SCHEMA=""              # optional -- blank discovers every schema
    export HELIX_DBX_AUTH=personal_access_token
    export HELIX_DBX_TOKEN=dapi...
    python scripts/smoke_test_databricks.py

OAuth M2M instead of a PAT:

    export HELIX_DBX_AUTH=oauth_m2m
    export HELIX_DBX_CLIENT_ID=...
    export HELIX_DBX_CLIENT_SECRET=...

Set HELIX_DBX_CAPTURE_TABLE to a table with Change Data Feed enabled
(`ALTER TABLE ... SET TBLPROPERTIES (delta.enableChangeDataFeed = true)`,
see `generate_grant_script()`'s optional section) to exercise capture().
"""
from __future__ import annotations

import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.connect.databricks import DatabricksConnector  # noqa: E402


def _config() -> dict:
    hostname = os.environ.get("HELIX_DBX_HOSTNAME")
    http_path = os.environ.get("HELIX_DBX_HTTP_PATH")
    catalog = os.environ.get("HELIX_DBX_CATALOG")
    if not hostname or not http_path or not catalog:
        print("Set HELIX_DBX_HOSTNAME, HELIX_DBX_HTTP_PATH and HELIX_DBX_CATALOG "
              "first. See this script's docstring for the full list of env vars.")
        sys.exit(1)

    cfg = {
        "server_hostname": hostname,
        "http_path": http_path,
        "catalog": catalog,
        "schema": os.environ.get("HELIX_DBX_SCHEMA", ""),
        "auth_method": os.environ.get("HELIX_DBX_AUTH", "personal_access_token"),
    }
    if cfg["auth_method"] == "oauth_m2m":
        cfg["client_id"] = os.environ.get("HELIX_DBX_CLIENT_ID", "")
        cfg["client_secret"] = os.environ.get("HELIX_DBX_CLIENT_SECRET", "")
    else:
        cfg["token"] = os.environ.get("HELIX_DBX_TOKEN", "")
    return cfg


def main() -> None:
    conn = DatabricksConnector()
    config = _config()
    print(f"=== Databricks smoke test — host={config['server_hostname']!r} "
          f"auth={config['auth_method']!r} catalog={config['catalog']!r} ===\n")

    # --- 1. discover() — should be fast regardless of warehouse state ------
    print("--- discover() [timed: should be fast even if the warehouse is stopped] ---")
    started = time.perf_counter()
    try:
        objects = conn.discover(config)
        elapsed = time.perf_counter() - started
        print(f"found {len(objects)} table(s)/view(s) in {elapsed:.2f}s")
        if elapsed > 5:
            print("*** discover() took more than 5 seconds — if the warehouse "
                  "was stopped, this may mean the REST-vs-SQL split isn't "
                  "actually avoiding the cold start. Worth investigating. ***")
        for obj in objects[:5]:
            print(f"  {obj.schema_name}.{obj.object_name}  ({len(obj.columns)} columns)")
        if len(objects) > 5:
            print(f"  ... and {len(objects) - 5} more")
    except Exception as exc:  # noqa: BLE001
        print(f"FAILED: {type(exc).__name__}: {exc}")
        objects = []
    print()

    # --- 2. test() — via the SQL warehouse, may cold-start ------------------
    print("--- test() [timed: may take up to 5 minutes if the warehouse was stopped] ---")
    started = time.perf_counter()
    result = conn.test(config)
    elapsed = time.perf_counter() - started
    print(f"ok={result.ok}  elapsed={elapsed:.1f}s  detail={result.detail}")
    if not result.ok:
        print("\nStopping here — fix reachability/auth before continuing. "
              "The grant script below is what a workspace admin needs to run:\n")
        print(conn.generate_grant_script(config))
        return
    print()

    # --- 3. profile() and read() -------------------------------------------
    if objects:
        target_schema, target_table = objects[0].schema_name, objects[0].object_name
        target = f"{target_schema}.{target_table}"

        print(f"--- profile({target!r}) ---")
        try:
            results = conn.profile(config, objects=[target])
            for r in results:
                print(f"  {r.object_name}: row_count={r.row_count}, "
                      f"sample={r.sample_values[:1]}")
        except Exception as exc:  # noqa: BLE001
            print(f"FAILED: {type(exc).__name__}: {exc}")
        print()

        print(f"--- read({target!r}) ---")
        spec = {"schema_name": target_schema, "object": target_table, "limit": 3}
        try:
            rows = list(conn.read(config, spec))
            print(f"read {len(rows)} row(s):")
            for row in rows:
                print(f"  {row}")
        except Exception as exc:  # noqa: BLE001
            print(f"FAILED: {type(exc).__name__}: {exc}")
        print()

    # --- 4. capture() --------------------------------------------------
    table = os.environ.get("HELIX_DBX_CAPTURE_TABLE")
    if table:
        print(f"--- capture() on {config['catalog']}.{config['schema']}.{table} ---")
        cap_config = {**config, "entity": table}
        try:
            changes = list(conn.capture(cap_config, None))
            print(f"{len(changes)} change row(s) from the current version forward")
            for row in changes[:3]:
                print(f"  {row}")
        except Exception as exc:  # noqa: BLE001
            print(f"FAILED (check whether this is the VACUUM or CDF-not-enabled "
                  f"path, and whether the message actually matched): "
                  f"{type(exc).__name__}: {exc}")
        print()
    else:
        print("--- capture() skipped: set HELIX_DBX_CAPTURE_TABLE to a table "
              "with Change Data Feed enabled ---\n")

    # --- 5. health() -----------------------------------------------------
    print("--- health() ---")
    h = conn.health(config)
    print(f"reachable={h.reachable}  latency_ms={h.latency_ms}  detail={h.detail}")
    print()

    print("=== done ===")


if __name__ == "__main__":
    main()
