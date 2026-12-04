"""Unit and mock tests for the Snowflake connector.

`snowflake.connector.connect` is mocked at the module level, same convention
`test_gcs.py`/`test_bigquery.py` use for their own vendor clients -- a
`MagicMock` connection whose `.cursor()` returns a `MagicMock` cursor with
`.description`/`.fetchall()` wired per test.
"""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest

from app.connect.errors import AuthFailed, NotSupported
from app.connect.snowflake import SnowflakeConnector, _identifier, _qualified, _quote


def _cursor(rows, columns):
    """A MagicMock cursor whose `.description`/`.fetchall()` answer one query.
    `columns` is the list of column names `SHOW`/`DESCRIBE` would report."""
    cur = MagicMock()
    cur.description = [(c,) for c in columns]
    cur.fetchall.return_value = rows
    return cur


def _config(**extra) -> dict:
    """The base fields `_client()` needs before it ever reaches
    `snowflake.connector.connect` -- `workload_identity` is used because it's
    the one auth method with no secret to also mock (`cryptography`'s real
    key-parsing path is covered separately in the private-key tests above)."""
    return {
        "account": "orgname-account",
        "user": "helix_reader",
        "auth_method": "workload_identity",
        "workload_identity_provider": "AWS",
        **extra,
    }


def test_capabilities_and_auth_methods():
    conn = SnowflakeConnector()
    caps = conn.capabilities()
    assert caps.capture_tier == "T1"
    assert caps.change_feed is True
    assert caps.deletes_detectable is True

    methods = {m.key: m for m in conn.auth_methods()}
    # No password-based method, anywhere -- the doc's "do not build a
    # password-first UI" taken literally: not even as a legacy fallback.
    assert not any("password" in k for k in methods)
    assert set(methods) == {
        "key_pair", "workload_identity", "programmatic_access_token", "oauth_client_credentials",
    }
    assert methods["workload_identity"].secretless is True
    assert methods["key_pair"].secretless is False
    for method in methods.values():
        names = {f["name"] for f in method.fields}
        assert {"account", "user", "warehouse", "database"} <= names


# --------------------------------------------------------------------------- #
#  Pure helpers — no mocking needed
# --------------------------------------------------------------------------- #

def test_identifier_rejects_unsafe_input():
    assert _identifier("ORDERS") == "ORDERS"
    with pytest.raises(ValueError):
        _identifier("ORDERS; DROP TABLE X")
    with pytest.raises(ValueError):
        _identifier("")


def test_quote_and_qualified():
    assert _quote("ORDERS") == '"ORDERS"'
    assert _quote('WEIRD"NAME') == '"WEIRD""NAME"'
    assert _qualified("DB", "SCHEMA", "TBL") == '"DB"."SCHEMA"."TBL"'


def test_generate_grant_script_covers_required_and_optional_sections():
    conn = SnowflakeConnector()
    script = conn.generate_grant_script({"database": "ANALYTICS", "schema": "PUBLIC", "warehouse": "WH_XS"})
    # Required section — FUTURE clauses present, not point-in-time only.
    assert "GRANT USAGE  ON FUTURE SCHEMAS" in script
    assert "GRANT SELECT ON FUTURE TABLES" in script
    assert "GRANT SELECT ON FUTURE VIEWS" in script
    # Optional section — separately quoted database/schema, never one
    # quoted string containing a literal dot.
    assert 'GRANT CREATE STREAM ON SCHEMA "ANALYTICS"."PUBLIC"' in script
    assert "CHANGE_TRACKING = TRUE" in script


# --------------------------------------------------------------------------- #
#  Private key parsing
# --------------------------------------------------------------------------- #

def _pkcs8_pem() -> str:
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    return key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    ).decode()


def test_der_private_key_parses_valid_pkcs8():
    conn = SnowflakeConnector()
    der = conn._der_private_key({"private_key": _pkcs8_pem()})
    assert isinstance(der, bytes) and len(der) > 0


def test_der_private_key_rejects_malformed_input():
    conn = SnowflakeConnector()
    with pytest.raises(AuthFailed, match="PKCS#8"):
        conn._der_private_key({"private_key": "not a real key"})


def test_der_private_key_requires_the_field():
    conn = SnowflakeConnector()
    with pytest.raises(AuthFailed):
        conn._der_private_key({})


# --------------------------------------------------------------------------- #
#  discover() — free SHOW/DESCRIBE path
# --------------------------------------------------------------------------- #

@patch("snowflake.connector.connect")
def test_discover_uses_show_and_describe(mock_connect):
    mock_conn = MagicMock()
    mock_cur = MagicMock()
    mock_conn.cursor.return_value = mock_cur
    mock_connect.return_value = mock_conn

    show_tables_cols = ["created_on", "name", "database_name", "schema_name", "kind", "rows", "bytes"]
    show_tables_rows = [("2026-01-01", "ORDERS", "ANALYTICS", "PUBLIC", "TABLE", 42, 4096)]
    show_views_cols = ["created_on", "name", "database_name", "schema_name"]
    show_views_rows = []
    describe_cols = ["name", "type", "kind", "null?"]
    describe_rows = [("ID", "NUMBER(38,0)", "COLUMN", "N"), ("EMAIL", "VARCHAR", "COLUMN", "Y")]

    # Sequenced per call: SHOW TABLES, SHOW VIEWS, DESCRIBE TABLE(orders)
    def execute_side_effect(sql, *a, **kw):
        if sql.startswith("SHOW TABLES"):
            mock_cur.description = [(c,) for c in show_tables_cols]
            mock_cur.fetchall.return_value = show_tables_rows
        elif sql.startswith("SHOW VIEWS"):
            mock_cur.description = [(c,) for c in show_views_cols]
            mock_cur.fetchall.return_value = show_views_rows
        elif sql.startswith("DESCRIBE TABLE"):
            mock_cur.description = [(c,) for c in describe_cols]
            mock_cur.fetchall.return_value = describe_rows
        return None

    mock_cur.execute.side_effect = execute_side_effect

    conn = SnowflakeConnector()
    objs = conn.discover(_config(database="ANALYTICS", schema="PUBLIC"))

    assert len(objs) == 1
    assert objs[0].object_name == "ORDERS"
    assert objs[0].schema_name == "PUBLIC"
    assert objs[0].row_count_estimate == 42
    col_names = [c["name"] for c in objs[0].columns]
    assert col_names == ["ID", "EMAIL"]
    assert objs[0].columns[1]["nullable"] is True
    assert objs[0].columns[0]["nullable"] is False
    mock_conn.close.assert_called_once()


# --------------------------------------------------------------------------- #
#  capture() — stream staleness and the temp-table consumption path
# --------------------------------------------------------------------------- #

@patch("snowflake.connector.connect")
def test_capture_raises_when_no_stream_exists(mock_connect):
    mock_conn = MagicMock()
    mock_cur = _cursor(rows=[], columns=["created_on", "name", "stale"])
    mock_conn.cursor.return_value = mock_cur
    mock_connect.return_value = mock_conn

    conn = SnowflakeConnector()
    with pytest.raises(NotSupported) as exc_info:
        list(conn.capture(
            _config(database="ANALYTICS", schema="PUBLIC", entity="ORDERS"), None
        ))
    assert exc_info.value.capability == "change_feed"
    assert "No stream exists" in str(exc_info.value)


@patch("snowflake.connector.connect")
def test_capture_raises_when_stream_is_stale(mock_connect):
    mock_conn = MagicMock()
    mock_cur = _cursor(
        rows=[("2026-01-01", "HELIX_STREAM_ORDERS", "true")],
        columns=["created_on", "name", "stale"],
    )
    mock_conn.cursor.return_value = mock_cur
    mock_connect.return_value = mock_conn

    conn = SnowflakeConnector()
    with pytest.raises(NotSupported) as exc_info:
        list(conn.capture(
            _config(database="ANALYTICS", schema="PUBLIC", entity="ORDERS"), None
        ))
    assert exc_info.value.capability == "change_feed"
    assert "stale" in str(exc_info.value).lower()


@patch("snowflake.connector.connect")
def test_capture_consumes_via_temporary_table_when_fresh(mock_connect):
    mock_conn = MagicMock()
    mock_cur = MagicMock()
    mock_conn.cursor.return_value = mock_cur
    mock_connect.return_value = mock_conn

    show_streams_cols = ["created_on", "name", "stale"]
    show_streams_rows = [("2026-01-01", "HELIX_STREAM_ORDERS", "false")]
    capture_cols = ["ID", "EMAIL", "METADATA$ACTION"]
    capture_rows = [(1, "a@b.com", "INSERT")]

    executed_sql: list[str] = []

    def execute_side_effect(sql, *a, **kw):
        executed_sql.append(sql)
        if sql.startswith("SHOW STREAMS"):
            mock_cur.description = [(c,) for c in show_streams_cols]
            mock_cur.fetchall.return_value = show_streams_rows
        elif sql.startswith("SELECT") and "HELIX_CAPTURE_" in sql:
            mock_cur.description = [(c,) for c in capture_cols]
            mock_cur.fetchall.return_value = capture_rows
        return None

    mock_cur.execute.side_effect = execute_side_effect

    conn = SnowflakeConnector()
    rows = list(conn.capture(
        _config(database="ANALYTICS", schema="PUBLIC", entity="ORDERS"), None
    ))

    assert rows == [{"ID": 1, "EMAIL": "a@b.com", "METADATA$ACTION": "INSERT"}]
    # The full sequence: staleness check, BEGIN, CTAS off the stream, read
    # the temp table, COMMIT — in that order, and the CTAS explicitly reads
    # FROM the real stream object, not some other name.
    assert executed_sql[0].startswith("SHOW STREAMS")
    assert executed_sql[1] == "BEGIN"
    assert "CREATE OR REPLACE TEMPORARY TABLE" in executed_sql[2]
    assert 'FROM "ANALYTICS"."PUBLIC"."HELIX_STREAM_ORDERS"' in executed_sql[2]
    assert executed_sql[3].startswith("SELECT * FROM")
    assert executed_sql[4] == "COMMIT"
    mock_conn.close.assert_called_once()


@patch("snowflake.connector.connect")
def test_capture_rolls_back_on_failure_mid_consumption(mock_connect):
    mock_conn = MagicMock()
    mock_cur = MagicMock()
    mock_conn.cursor.return_value = mock_cur
    mock_connect.return_value = mock_conn

    executed_sql: list[str] = []

    def execute_side_effect(sql, *a, **kw):
        executed_sql.append(sql)
        if sql.startswith("SHOW STREAMS"):
            mock_cur.description = [(c,) for c in ["created_on", "name", "stale"]]
            mock_cur.fetchall.return_value = [("2026-01-01", "HELIX_STREAM_ORDERS", "false")]
        elif sql.startswith("CREATE OR REPLACE TEMPORARY TABLE"):
            raise RuntimeError("simulated failure mid-consumption")
        return None

    mock_cur.execute.side_effect = execute_side_effect

    conn = SnowflakeConnector()
    with pytest.raises(Exception):  # noqa: B017 - mapped to a ConnectorError subclass
        list(conn.capture(
            _config(database="ANALYTICS", schema="PUBLIC", entity="ORDERS"), None
        ))
    assert "ROLLBACK" in executed_sql
    assert "COMMIT" not in executed_sql
