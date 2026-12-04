#!/usr/bin/env python
"""Live smoke test for `app.connect.snowflake.SnowflakeConnector`.

Same shape and same caveat as `scripts/smoke_test_bigquery.py`: not a pytest
file, hits a real Snowflake account, run by a person on demand, never by CI.

This one exercises the part that matters most to get right against a real
account -- whether `capture()`'s session-scoped TEMPORARY table actually
advances a Stream's offset (see `snowflake.py`'s module docstring, caveat
#1). Run it TWICE in a row against the same table: the second run should
return DIFFERENT (or zero, if nothing changed in between) rows than the
first, not the same rows again -- if it returns the same rows twice, the
consumption mechanism did not advance the stream and that design needs
revisiting before this connector is trusted for anything beyond structural
discovery.

Usage (Workload Identity / secretless):

    export HELIX_SF_ACCOUNT=orgname-account_name
    export HELIX_SF_USER=helix_reader
    export HELIX_SF_WAREHOUSE=WH_XS
    export HELIX_SF_DATABASE=ANALYTICS
    export HELIX_SF_SCHEMA=PUBLIC          # optional -- blank discovers every schema
    export HELIX_SF_AUTH=workload_identity
    export HELIX_SF_WIF_PROVIDER=AWS
    python scripts/smoke_test_snowflake.py

Usage (key-pair):

    export HELIX_SF_AUTH=key_pair
    export HELIX_SF_PRIVATE_KEY_FILE=/path/to/rsa_key.p8

Set HELIX_SF_CAPTURE_TABLE to a table with CHANGE_TRACKING enabled and a
HELIX_STREAM_<TABLE> stream already created (see generate_grant_script()'s
optional section) to exercise capture(); otherwise that phase is skipped.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.connect.snowflake import SnowflakeConnector  # noqa: E402


def _config() -> dict:
    account = os.environ.get("HELIX_SF_ACCOUNT")
    user = os.environ.get("HELIX_SF_USER")
    if not account or not user:
        print("Set HELIX_SF_ACCOUNT and HELIX_SF_USER first. See this "
              "script's docstring for the full list of env vars.")
        sys.exit(1)

    cfg = {
        "account": account,
        "user": user,
        "warehouse": os.environ.get("HELIX_SF_WAREHOUSE", ""),
        "database": os.environ.get("HELIX_SF_DATABASE", ""),
        "schema": os.environ.get("HELIX_SF_SCHEMA", ""),
        "role": os.environ.get("HELIX_SF_ROLE", ""),
        "auth_method": os.environ.get("HELIX_SF_AUTH", "workload_identity"),
    }
    if cfg["auth_method"] == "key_pair":
        key_path = os.environ.get("HELIX_SF_PRIVATE_KEY_FILE")
        if not key_path:
            print("HELIX_SF_AUTH=key_pair requires HELIX_SF_PRIVATE_KEY_FILE.")
            sys.exit(1)
        cfg["private_key"] = Path(key_path).read_text(encoding="utf-8")
        pwd = os.environ.get("HELIX_SF_PRIVATE_KEY_PWD")
        if pwd:
            cfg["private_key_pwd"] = pwd
    elif cfg["auth_method"] == "workload_identity":
        cfg["workload_identity_provider"] = os.environ.get("HELIX_SF_WIF_PROVIDER", "AWS")
    elif cfg["auth_method"] == "programmatic_access_token":
        cfg["token"] = os.environ.get("HELIX_SF_TOKEN", "")
    elif cfg["auth_method"] == "oauth_client_credentials":
        cfg["oauth_client_id"] = os.environ.get("HELIX_SF_OAUTH_CLIENT_ID", "")
        cfg["oauth_client_secret"] = os.environ.get("HELIX_SF_OAUTH_CLIENT_SECRET", "")
    return cfg


def main() -> None:
    conn = SnowflakeConnector()
    config = _config()
    print(f"=== Snowflake smoke test — account={config['account']!r} "
          f"auth={config['auth_method']!r} database={config['database']!r} ===\n")

    # --- 1. test() -------------------------------------------------------
    print("--- test() ---")
    result = conn.test(config)
    print(f"ok={result.ok}  detail={result.detail}")
    if not result.ok:
        print("\nStopping here — fix reachability/auth before continuing. "
              "The grant script below is what an account admin needs to run:\n")
        print(conn.generate_grant_script(config))
        return
    print()

    # --- 2. discover() -----------------------------------------------------
    print("--- discover() ---")
    try:
        objects = conn.discover(config)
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

    # --- 4. capture() — the part that most needs a real account ------------
    table = os.environ.get("HELIX_SF_CAPTURE_TABLE")
    if table:
        print(f"--- capture() on {config['database']}.{config['schema']}.{table} ---")
        cap_config = {**config, "entity": table}
        try:
            first_pass = list(conn.capture(cap_config, None))
            print(f"first call: {len(first_pass)} change row(s)")
            for row in first_pass[:3]:
                print(f"  {row}")

            second_pass = list(conn.capture(cap_config, None))
            print(f"second call (immediately after): {len(second_pass)} change row(s)")
            if first_pass and second_pass == first_pass:
                print(
                    "\n*** WARNING: the second call returned the SAME rows as "
                    "the first. That means the temp-table CTAS did NOT "
                    "advance the stream's offset — capture() would re-yield "
                    "every pending change on every call forever. This is the "
                    "single most important thing this script exists to check "
                    "(see snowflake.py's module docstring, caveat #1). ***"
                )
            elif not second_pass:
                print("second call returned zero rows — consistent with the "
                      "stream having been fully drained by the first call. "
                      "This is the expected, healthy outcome.")
        except Exception as exc:  # noqa: BLE001
            print(f"FAILED: {type(exc).__name__}: {exc}")
        print()
    else:
        print("--- capture() skipped: set HELIX_SF_CAPTURE_TABLE to a table "
              "with CHANGE_TRACKING enabled and a HELIX_STREAM_<TABLE> "
              "stream already created (see generate_grant_script()'s "
              "optional section) ---\n")

    # --- 5. health() -----------------------------------------------------
    print("--- health() ---")
    h = conn.health(config)
    print(f"reachable={h.reachable}  latency_ms={h.latency_ms}  detail={h.detail}")
    print()

    print("=== done ===")


if __name__ == "__main__":
    main()
