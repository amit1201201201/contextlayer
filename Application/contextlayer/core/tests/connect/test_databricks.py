"""Unit and mock tests for the Databricks connector.

Two separate clients get mocked, matching the connector's own two-library
split: `databricks.sdk.WorkspaceClient` for `discover()`, `databricks.sql.connect`
for everything that touches the SQL warehouse.
"""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest

from app.connect.databricks import DatabricksConnector, _identifier, _qualified, _quote
from app.connect.errors import AuthFailed, NotSupported


def _config(**extra) -> dict:
    return {
        "server_hostname": "dbc-a1b2c3d4-e5f6.cloud.databricks.com",
        "http_path": "/sql/1.0/warehouses/abc123",
        "catalog": "main",
        "schema": "sales",
        "auth_method": "personal_access_token",
        "token": "dapi-fake-token",
        **extra,
    }


def test_capabilities_and_auth_methods():
    conn = DatabricksConnector()
    caps = conn.capabilities()
    assert caps.capture_tier == "T1"
    assert caps.change_feed is True
    assert caps.deletes_detectable is True

    methods = {m.key: m for m in conn.auth_methods()}
    assert set(methods) == {"oauth_m2m", "personal_access_token"}
    for method in methods.values():
        names = {f["name"] for f in method.fields}
        assert {"server_hostname", "http_path", "catalog"} <= names


# --------------------------------------------------------------------------- #
#  Pure helpers — no mocking needed
# --------------------------------------------------------------------------- #

def test_identifier_rejects_unsafe_input():
    assert _identifier("orders") == "orders"
    with pytest.raises(ValueError):
        _identifier("orders; DROP TABLE x")
    with pytest.raises(ValueError):
        _identifier("")


def test_quote_and_qualified():
    assert _quote("orders") == "`orders`"
    assert _qualified("cat", "sch", "tbl") == "`cat`.`sch`.`tbl`"


def test_generate_grant_script_covers_all_three_sections():
    conn = DatabricksConnector()
    script = conn.generate_grant_script({"catalog": "main", "schema": "sales"})
    assert "GRANT USE CATALOG ON CATALOG `main`" in script
    assert "GRANT USE SCHEMA  ON SCHEMA `main.sales`" in script
    assert "GRANT SELECT      ON SCHEMA `main.sales`" in script
    assert "BROWSE" in script
    assert "delta.enableChangeDataFeed = true" in script


def test_client_requires_auth_fields():
    conn = DatabricksConnector()
    with pytest.raises(AuthFailed):
        conn._sql_client({"server_hostname": "h", "http_path": "/sql/1.0/warehouses/x"})


# --------------------------------------------------------------------------- #
#  discover() — REST/SDK only, never the SQL warehouse
# --------------------------------------------------------------------------- #

@patch("databricks.sql.connect")
@patch("databricks.sdk.WorkspaceClient")
def test_discover_never_touches_the_sql_warehouse(mock_ws_cls, mock_sql_connect):
    mock_ws = MagicMock()
    mock_ws_cls.return_value = mock_ws

    col_id = MagicMock(name="col_id")
    col_id.name = "id"
    col_id.type_name = "BIGINT"
    col_id.nullable = False
    col_email = MagicMock(name="col_email")
    col_email.name = "email"
    col_email.type_name = "STRING"
    col_email.nullable = True

    table = MagicMock()
    table.name = "orders"
    table.table_type = "TABLE"
    table.columns = [col_id, col_email]

    mock_ws.tables.list.return_value = [table]

    conn = DatabricksConnector()
    objs = conn.discover(_config())

    assert len(objs) == 1
    assert objs[0].object_name == "orders"
    assert objs[0].schema_name == "sales"
    col_names = [c["name"] for c in objs[0].columns]
    assert col_names == ["id", "email"]
    assert objs[0].columns[0]["nullable"] is False
    assert objs[0].columns[1]["nullable"] is True

    mock_ws.schemas.list.assert_not_called()  # schema was configured, not discovered
    mock_ws.tables.list.assert_called_once_with(catalog_name="main", schema_name="sales")
    # The proof this design achieves what it claims: discovery never opens
    # a SQL connection to the warehouse at all.
    mock_sql_connect.assert_not_called()


@patch("databricks.sdk.WorkspaceClient")
def test_discover_lists_every_schema_when_none_configured(mock_ws_cls):
    mock_ws = MagicMock()
    mock_ws_cls.return_value = mock_ws

    schema_a = MagicMock(name="schema_a")
    schema_a.name = "sales"
    schema_b = MagicMock(name="schema_b")
    schema_b.name = "marketing"
    mock_ws.schemas.list.return_value = [schema_a, schema_b]
    mock_ws.tables.list.return_value = []

    conn = DatabricksConnector()
    conn.discover(_config(schema=""))

    mock_ws.schemas.list.assert_called_once_with(catalog_name="main")
    assert mock_ws.tables.list.call_count == 2


# --------------------------------------------------------------------------- #
#  capture() — VACUUM / CDF-not-enabled error translation
# --------------------------------------------------------------------------- #

@patch("databricks.sql.connect")
def test_capture_translates_vacuumed_version_error(mock_connect):
    mock_conn = MagicMock()
    mock_cur = MagicMock()
    mock_conn.cursor.return_value = mock_cur
    mock_connect.return_value = mock_conn

    def execute_side_effect(sql, *a, **kw):
        if sql.startswith("DESCRIBE HISTORY"):
            mock_cur.description = [("version",), ("timestamp",)]
            mock_cur.fetchone.return_value = (42, "2026-01-01")
        elif "table_changes" in sql:
            raise RuntimeError("Failed to read table_changes: version has been VACUUMed")
        return None

    mock_cur.execute.side_effect = execute_side_effect

    conn = DatabricksConnector()
    with pytest.raises(NotSupported) as exc_info:
        list(conn.capture(_config(entity="orders"), None))
    assert exc_info.value.capability == "change_feed"
    assert "VACUUM" in str(exc_info.value)


@patch("databricks.sql.connect")
def test_capture_translates_cdf_not_enabled_error(mock_connect):
    mock_conn = MagicMock()
    mock_cur = MagicMock()
    mock_conn.cursor.return_value = mock_cur
    mock_connect.return_value = mock_conn

    def execute_side_effect(sql, *a, **kw):
        if sql.startswith("DESCRIBE HISTORY"):
            mock_cur.description = [("version",)]
            mock_cur.fetchone.return_value = (1,)
        elif "table_changes" in sql:
            raise RuntimeError("Change Data Feed is not enabled on this table")
        return None

    mock_cur.execute.side_effect = execute_side_effect

    conn = DatabricksConnector()
    with pytest.raises(NotSupported) as exc_info:
        list(conn.capture(_config(entity="orders"), "5"))
    assert exc_info.value.capability == "change_feed"
    assert "not enabled" in str(exc_info.value).lower()


@patch("databricks.sql.connect")
def test_capture_yields_rows_when_healthy(mock_connect):
    mock_conn = MagicMock()
    mock_cur = MagicMock()
    mock_conn.cursor.return_value = mock_cur
    mock_connect.return_value = mock_conn

    def execute_side_effect(sql, *a, **kw):
        if "table_changes" in sql:
            mock_cur.description = [("id",), ("_change_type",)]
            mock_cur.fetchall.return_value = [(1, "insert"), (2, "delete")]
        return None

    mock_cur.execute.side_effect = execute_side_effect

    conn = DatabricksConnector()
    rows = list(conn.capture(_config(entity="orders"), "5"))
    assert rows == [
        {"id": 1, "_change_type": "insert"},
        {"id": 2, "_change_type": "delete"},
    ]
    # A cursor was supplied, so DESCRIBE HISTORY (used only to find the
    # CURRENT version when no cursor exists) should never have been called.
    executed = [c.args[0] for c in mock_cur.execute.call_args_list]
    assert not any(sql.startswith("DESCRIBE HISTORY") for sql in executed)
    mock_conn.close.assert_called_once()
