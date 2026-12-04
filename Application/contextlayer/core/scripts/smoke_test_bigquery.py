#!/usr/bin/env python
"""Live smoke test for `app.connect.bigquery.BigQueryConnector`.

Not a pytest file, and deliberately not discovered by `pytest` — this hits a
real BigQuery project and spends real (tiny) money on the dry-run/profile
calls, which is exactly what `tests/connect/` is NOT supposed to do (no
connector test file in this catalogue touches a live source; see
`test_oracle.py`/`test_gcs.py`'s own mocked-only convention). This script is
the live counterpart, run by a person on demand, not by CI.

Usage:

    export HELIX_BQ_PROJECT=my-gcp-project
    export HELIX_BQ_LOCATION=US
    # Optional: a specific dataset to scope to. Left unset, the first smoke
    # test below points at BigQuery's own public Shakespeare dataset, which
    # needs no setup in YOUR project at all -- only a `dataViewer`+`jobUser`
    # grant on the project doing the querying.
    export HELIX_BQ_DATASET=""
    # Optional: path to a service-account JSON key. Left unset, falls back to
    # Application Default Credentials (`gcloud auth application-default login`).
    export HELIX_BQ_CREDENTIALS_FILE=/path/to/key.json

    python scripts/smoke_test_bigquery.py

Each phase is independent and prints what it found. A phase that fails prints
the error and the script continues to the next one, so one broken permission
does not hide whether everything else works.
"""
from __future__ import annotations

import json
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.connect.bigquery import BigQueryConnector  # noqa: E402


def _config() -> dict:
    project = os.environ.get("HELIX_BQ_PROJECT")
    if not project:
        print("Set HELIX_BQ_PROJECT to your GCP project ID first. See this "
              "script's docstring for the full list of env vars.")
        sys.exit(1)

    cfg = {
        "project_id": project,
        "location": os.environ.get("HELIX_BQ_LOCATION", "US"),
        "dataset": os.environ.get("HELIX_BQ_DATASET", ""),
    }
    key_path = os.environ.get("HELIX_BQ_CREDENTIALS_FILE")
    if key_path:
        cfg["credentials_json"] = Path(key_path).read_text(encoding="utf-8")
    return cfg


def main() -> None:
    conn = BigQueryConnector()
    config = _config()
    auth = "service_account (credentials_json)" if config.get("credentials_json") else "adc"
    print(f"=== BigQuery smoke test — project={config['project_id']!r} "
          f"location={config['location']!r} auth={auth} ===\n")

    # --- 1. test() -------------------------------------------------------
    print("--- test() ---")
    result = conn.test(config)
    print(f"ok={result.ok}  detail={result.detail}")
    if not result.ok:
        print("Stopping here — fix reachability/auth before continuing. "
              "The grant script below is what a project admin needs to run:\n")
        print(conn.generate_grant_script(config))
        return
    print()

    # --- 2. discover() -----------------------------------------------------
    # No dataset configured -> point at BigQuery's own public dataset, which
    # needs zero setup in the caller's project beyond the jobUser/dataViewer
    # grant `test()` above already confirmed.
    discover_config = dict(config)
    if not discover_config.get("dataset"):
        discover_config = {**config, "project_id": "bigquery-public-data",
                            "dataset": "samples"}
        print("--- discover() [no dataset configured -> "
              "bigquery-public-data.samples, needs no setup] ---")
    else:
        print("--- discover() ---")
    try:
        objects = conn.discover(discover_config)
        print(f"found {len(objects)} table(s)/view(s)")
        for obj in objects[:5]:
            print(f"  {obj.schema_name}.{obj.object_name}  "
                  f"({len(obj.columns)} columns, "
                  f"~{obj.row_count_estimate or 0:,} rows)")
        if len(objects) > 5:
            print(f"  ... and {len(objects) - 5} more")
    except Exception as exc:  # noqa: BLE001
        print(f"FAILED: {type(exc).__name__}: {exc}")
        objects = []
    print()

    # --- 3. profile() with a deliberately tiny budget ----------------------
    print("--- profile() with max_bytes_scanned_per_run=100 (should SKIP, not run) ---")
    if objects:
        # Prefer the small, well-known `shakespeare` table over whatever
        # `objects[0]` happens to be — some public sample tables (`gsod`,
        # `github_nested`) are multi-GB, and `SELECT *` bills by columns
        # touched regardless of the LIMIT clause, not by rows returned.
        preferred = next(
            (o for o in objects if o.object_name == "shakespeare"), objects[0]
        )
        target = f"{preferred.schema_name}.{preferred.object_name}"
        cheap_config = {**discover_config, "max_bytes_scanned_per_run": 100}
        try:
            results = conn.profile(cheap_config, objects=[target])
            if results:
                print(f"UNEXPECTED: profile() ran anyway for {target} — "
                      f"the budget gate did not fire. Check the logs above "
                      f"for a warning; if there is none, this is a real bug.")
            else:
                print(f"correctly skipped {target} — see the WARNING-level "
                      f"log line above for the estimated bytes.")
        except Exception as exc:  # noqa: BLE001
            print(f"FAILED: {type(exc).__name__}: {exc}")
        print()

        print("--- profile() with a real budget (should RUN) ---")
        real_config = {**discover_config, "max_bytes_scanned_per_run": 10_000_000_000}
        try:
            results = conn.profile(real_config, objects=[target])
            for r in results:
                print(f"  {r.object_name}: row_count={r.row_count}, "
                      f"sample={r.sample_values[:1]}")
        except Exception as exc:  # noqa: BLE001
            print(f"FAILED: {type(exc).__name__}: {exc}")
        print()

    # --- 4. read() -----------------------------------------------------
    if objects:
        print("--- read() ---")
        spec = {
            "schema_name": preferred.schema_name,
            "object": preferred.object_name,
            "limit": 3,
        }
        try:
            rows = list(conn.read(discover_config, spec))
            print(f"read {len(rows)} row(s):")
            for row in rows:
                print(f"  {row}")
        except Exception as exc:  # noqa: BLE001
            print(f"FAILED: {type(exc).__name__}: {exc}")
        print()

    # --- 5. capture() — both paths: fresh cursor and a deliberately stale one -
    if config.get("dataset"):
        table = os.environ.get("HELIX_BQ_CAPTURE_TABLE")
        if table:
            print(f"--- capture() on {config['dataset']}.{table} — fresh cursor ---")
            cap_config = {**config, "entity": table}
            fresh = (datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat()
            try:
                changes = list(conn.capture(cap_config, fresh))
                print(f"{len(changes)} change row(s) in the last 5 minutes")
            except Exception as exc:  # noqa: BLE001
                print(f"FAILED: {type(exc).__name__}: {exc}")
            print()

            print("--- capture() — deliberately stale (10-day-old) cursor, "
                  "should raise NotSupported by name, not return silently ---")
            stale = (datetime.now(timezone.utc) - timedelta(days=10)).isoformat()
            try:
                list(conn.capture(cap_config, stale))
                print("UNEXPECTED: no error raised for a stale cursor — real bug.")
            except Exception as exc:  # noqa: BLE001
                print(f"correctly raised {type(exc).__name__}: {exc}")
        else:
            print("--- capture() skipped: set HELIX_BQ_CAPTURE_TABLE to a "
                  "table name in your own dataset to exercise this (public "
                  "datasets are read-only and CHANGES() needs recent write "
                  "activity to show anything meaningful anyway) ---")
        print()

    # --- 6. health() -----------------------------------------------------
    print("--- health() ---")
    h = conn.health(config)
    print(f"reachable={h.reachable}  latency_ms={h.latency_ms}  detail={h.detail}")
    print()

    print("=== done ===")


if __name__ == "__main__":
    main()
