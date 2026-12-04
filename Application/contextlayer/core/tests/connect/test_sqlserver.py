"""SQL Server is a real connector mode, not a catalogue label.

Same test shape as `test_postgres_azure.py`: `create_engine` is monkeypatched
to capture the URL/connect_args a given config actually produces, so every
auth method's connection-construction logic is checked without needing a
live SQL Server — the thing this connector has never actually opened (see
`app/connect/sqlserver.py`'s module docstring). Methods that need a real
result set (`discover`, `test`, `read`) are checked by source inspection for
the specific correctness properties that matter, the same way
`test_discovery_keeps_schema_in_object_and_foreign_key_identity` checks
`postgres.py` without a database.
"""
from __future__ import annotations

import inspect
import struct
from types import SimpleNamespace

import pytest


def _capture_engine(monkeypatch):
    from app.connect import sqlserver

    captured = {}

    def create(url, **kwargs):
        captured.update(url=url, kwargs=kwargs)
        return SimpleNamespace()

    monkeypatch.setattr(sqlserver, "create_engine", create)
    return sqlserver, captured


def test_password_auth_builds_expected_pyodbc_url(monkeypatch):
    sqlserver, captured = _capture_engine(monkeypatch)
    sqlserver.SqlServerConnector()._engine({
        "auth_method": "password",
        "host": "db.internal",
        "port": 1433,
        "database": "lending",
        "username": "helix_reader",
        "password": "p@ss:/word",
    })
    url = captured["url"]
    assert url.drivername == "mssql+pyodbc"
    assert url.username == "helix_reader"
    assert url.password == "p@ss:/word"
    assert url.host == "db.internal"
    query = dict(url.query)
    assert query["driver"] == "ODBC Driver 18 for SQL Server"
    assert query["Encrypt"] == "yes"
    assert query["TrustServerCertificate"] == "no"
    assert query["ApplicationIntent"] == "ReadOnly"


def test_encrypt_and_trust_are_two_independent_checkboxes(monkeypatch):
    sqlserver, captured = _capture_engine(monkeypatch)
    sqlserver.SqlServerConnector()._engine({
        "auth_method": "password", "host": "localhost", "database": "dev",
        "username": "sa", "password": "x",
        "encrypt": False, "trust_server_certificate": True,
    })
    query = dict(captured["url"].query)
    assert query["Encrypt"] == "no"
    assert query["TrustServerCertificate"] == "yes"


def test_named_instance_omits_port_and_uses_backslash_host(monkeypatch):
    sqlserver, captured = _capture_engine(monkeypatch)
    sqlserver.SqlServerConnector()._engine({
        "auth_method": "password", "host": "sqlbox", "instance_name": "SQLEXPRESS",
        "database": "dev", "username": "sa", "password": "x",
    })
    url = captured["url"]
    assert url.host == "sqlbox\\SQLEXPRESS"
    assert url.port is None


def test_windows_auth_sets_trusted_connection_and_carries_no_credentials(monkeypatch):
    sqlserver, captured = _capture_engine(monkeypatch)
    sqlserver.SqlServerConnector()._engine({
        "auth_method": "windows", "host": "sqlbox", "database": "dev",
    })
    url = captured["url"]
    assert url.username is None
    assert url.password is None
    assert dict(url.query)["trusted_connection"] == "yes"


def test_cloud_iam_attaches_token_not_password(monkeypatch):
    sqlserver, captured = _capture_engine(monkeypatch)
    monkeypatch.setattr(sqlserver, "fetch_azure_token", lambda config, *, scope: "the-token")

    sqlserver.SqlServerConnector()._engine({
        "auth_method": "cloud_iam", "host": "srv.database.windows.net", "database": "prod",
        "tenant_id": "t", "client_id": "c", "client_secret": "s",
    })

    url = captured["url"]
    assert url.username is None
    assert url.password is None
    attrs = captured["kwargs"]["connect_args"]["attrs_before"]
    packed = attrs[sqlserver._SQL_COPT_SS_ACCESS_TOKEN]
    encoded = "the-token".encode("utf-16-le")
    assert packed == struct.pack(f"<I{len(encoded)}s", len(encoded), encoded)


def test_cloud_iam_requests_the_sql_scope_not_the_postgres_scope(monkeypatch):
    sqlserver, _ = _capture_engine(monkeypatch)
    seen = {}

    def fake_fetch(config, *, scope):
        seen["scope"] = scope
        return "tok"

    monkeypatch.setattr(sqlserver, "fetch_azure_token", fake_fetch)
    sqlserver.SqlServerConnector()._engine({
        "auth_method": "cloud_iam", "host": "srv.database.windows.net", "database": "prod",
        "tenant_id": "t", "client_id": "c", "client_secret": "s",
    })
    assert seen["scope"] == "https://database.windows.net/.default"
    assert seen["scope"] != "https://ossrdbms-aad.database.windows.net/.default"


def test_managed_identity_uses_correct_scope_and_token_struct(monkeypatch):
    sqlserver, captured = _capture_engine(monkeypatch)
    connector = sqlserver.SqlServerConnector()
    seen = {}

    def fake_token(config, *, scope):
        seen["scope"] = scope
        return "mi-token"

    monkeypatch.setattr(connector, "_managed_identity_token", fake_token)
    connector._engine({
        "auth_method": "managed_identity", "host": "srv.database.windows.net", "database": "prod",
    })
    assert seen["scope"] == "https://database.windows.net/.default"
    attrs = captured["kwargs"]["connect_args"]["attrs_before"]
    encoded = "mi-token".encode("utf-16-le")
    assert attrs[sqlserver._SQL_COPT_SS_ACCESS_TOKEN] == struct.pack(
        f"<I{len(encoded)}s", len(encoded), encoded
    )


def test_password_auth_requires_username(monkeypatch):
    sqlserver, _ = _capture_engine(monkeypatch)
    with pytest.raises(ValueError):
        sqlserver.SqlServerConnector()._engine({
            "auth_method": "password", "host": "sqlbox", "database": "dev",
        })


class TestIdentifierSafety:
    def test_rejects_injection_attempt(self):
        from app.connect.sqlserver import _identifier

        with pytest.raises(ValueError):
            _identifier("orders]; DROP TABLE orders; --")

    def test_accepts_ordinary_identifier(self):
        from app.connect.sqlserver import _identifier

        assert _identifier("orders_2026") == "orders_2026"

    def test_bracket_escapes_embedded_closing_bracket(self):
        from app.connect.sqlserver import _bracket

        # `_bracket` does not validate — `_identifier` is the gate. This
        # checks the escaping rule itself: a `]` inside a name that reached
        # `_bracket` some other way must not close the identifier early.
        assert _bracket("weird]name") == "[weird]]name]"


class TestCursorEncoding:
    def test_roundtrips_ordinary_watermark(self):
        from app.connect.sqlserver import _decode_cursor, _encode_cursor

        cursor = _encode_cursor("2026-08-18T00:00:00", "42")
        assert _decode_cursor(cursor) == ("2026-08-18T00:00:00", "42")

    def test_null_watermark_resumes_without_raising(self):
        from app.connect.sqlserver import _decode_cursor, _encode_cursor

        cursor = _encode_cursor(None, "7")
        wm, key = _decode_cursor(cursor)
        assert key == "7"
        assert wm == "\u0000null"

    def test_bare_scalar_cursor_is_still_accepted(self):
        from app.connect.sqlserver import _decode_cursor

        assert _decode_cursor("2026-08-18") == ("2026-08-18", None)

    def test_empty_cursor_decodes_to_none(self):
        from app.connect.sqlserver import _decode_cursor

        assert _decode_cursor(None) == (None, None)
        assert _decode_cursor("") == (None, None)


def test_grant_script_grants_at_schema_level_not_per_table():
    from app.connect.sqlserver import SqlServerConnector

    script = SqlServerConnector().generate_grant_script({
        "auth_method": "password", "username": "helix_reader",
        "database": "rice-operations", "schemas": "procurement,quality",
    })
    assert "GRANT SELECT ON SCHEMA :: [procurement] TO [helix_reader]" in script
    assert "GRANT SELECT ON SCHEMA :: [quality] TO [helix_reader]" in script
    assert "CREATE LOGIN [helix_reader] WITH PASSWORD" in script


def test_grant_script_cdc_is_separate_and_optional():
    from app.connect.sqlserver import SqlServerConnector

    script = SqlServerConnector().generate_grant_script({
        "auth_method": "password", "username": "helix_reader", "database": "ops",
    })
    assert "Optional, and NOT required for polling" in script
    assert "sp_cdc_enable_table" in script


def test_grant_script_managed_identity_creates_no_password(monkeypatch):
    from app.connect.sqlserver import SqlServerConnector

    script = SqlServerConnector().generate_grant_script({
        "auth_method": "managed_identity", "grant_role": "helix-reader", "database": "ops",
    })
    assert "FROM EXTERNAL PROVIDER" in script
    assert "PASSWORD" not in script


def test_grant_script_windows_auth_creates_login_from_windows():
    from app.connect.sqlserver import SqlServerConnector

    script = SqlServerConnector().generate_grant_script({
        "auth_method": "windows", "grant_role": "helix_reader", "database": "ops",
    })
    assert "FROM WINDOWS" in script


class TestSourceInspection:
    """Mirrors `test_postgres_azure.py`'s `test_discovery_keeps_schema_in_object_and_foreign_key_identity` —
    checking properties source-level where a live server is not available."""

    def test_discover_reads_sys_catalog_not_information_schema_for_foreign_keys(self):
        from app.connect.sqlserver import SqlServerConnector

        src = inspect.getsource(SqlServerConnector.discover)
        # INFORMATION_SCHEMA's constraint views are owner-filtered and return
        # zero rows for a least-privilege reader on a real customer database —
        # the same trap `postgres.py` avoids by reading `pg_constraint`.
        assert "sys.foreign_keys" in src
        assert "INFORMATION_SCHEMA.CONSTRAINT_COLUMN_USAGE" not in src

    def test_discover_excludes_shipped_system_schemas(self):
        from app.connect.sqlserver import SqlServerConnector

        src = inspect.getsource(SqlServerConnector.discover)
        assert "db_datareader" in src  # a fixed system role, not a customer schema

    def test_read_uses_or_form_not_row_value_comparison(self):
        from app.connect.sqlserver import SqlServerConnector

        src = inspect.getsource(SqlServerConnector.read)
        # T-SQL has no `(a, b) > (:x, :y)`; using it here would be a syntax
        # error against a real server, not merely a style choice.
        assert "OR (" in src

    def test_capture_raises_not_supported_rather_than_returning_silently(self):
        from app.connect.sqlserver import SqlServerConnector

        src = inspect.getsource(SqlServerConnector.capture)
        assert "NotSupported" in src
        assert "change_feed" in src

    def test_test_uses_fn_my_permissions_not_a_write_attempt(self):
        from app.connect.sqlserver import SqlServerConnector

        src = inspect.getsource(SqlServerConnector.test)
        assert "fn_my_permissions" in src
        assert "INSERT INTO" not in src
