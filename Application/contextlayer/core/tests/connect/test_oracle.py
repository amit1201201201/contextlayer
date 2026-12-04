"""Oracle is a real connector mode, not a catalogue label.

Same test shape as `test_sqlserver.py`: connection-construction logic is
checked without needing a live Oracle server (the thing this connector has
never actually opened — see `app/connect/oracle.py`'s module docstring).
`_engine()` imports `create_engine`/`URL` locally, the same as `mysql.py`, so
the real (lazy, side-effect-free) `Engine` is inspected via `.url` rather than
monkeypatching `create_engine` itself. Methods that need a real result set
(`discover`, `test`, `capture`) are checked by source inspection for the
specific correctness properties that matter, the same way
`test_sqlserver.py`'s `TestSourceInspection` does.
"""
from __future__ import annotations

import inspect

import pytest


def test_service_name_travels_as_a_query_param_not_the_database_segment():
    from app.connect.oracle import OracleConnector

    engine = OracleConnector()._engine({
        "host": "db.internal", "port": 1521, "service_name": "ORCLPDB1",
        "username": "helix_reader", "password": "p@ss:/word",
    })
    assert engine.url.drivername == "oracle+oracledb"
    assert engine.url.username == "helix_reader"
    assert engine.url.password == "p@ss:/word"
    assert engine.url.host == "db.internal"
    assert dict(engine.url.query)["service_name"] == "ORCLPDB1"
    # A service name is NOT the URL's own database/SID segment — putting it
    # there would build a connect string oracledb reads as a SID instead.
    assert engine.url.database != "ORCLPDB1"


def test_sid_travels_as_the_database_segment():
    from app.connect.oracle import OracleConnector

    engine = OracleConnector()._engine({
        "host": "db.internal", "port": 1521, "sid": "ORCL",
        "username": "helix_reader", "password": "x",
    })
    assert engine.url.database == "ORCL"
    assert "service_name" not in dict(engine.url.query)


def test_neither_service_name_nor_sid_refuses_before_building_a_url():
    from app.connect.oracle import OracleConnector

    with pytest.raises(ValueError):
        OracleConnector()._engine({
            "host": "db.internal", "username": "helix_reader", "password": "x",
        })


def test_password_fields_use_url_object_not_string_interpolation():
    """The same bug class `mysql.py` had until 2026-08-20 — an ordinary
    password containing `@` must not be able to mangle the connect string."""
    from app.connect.oracle import OracleConnector

    engine = OracleConnector()._engine({
        "host": "db.internal", "sid": "ORCL", "username": "reader",
        "password": "p@ss:/word",
    })
    assert engine.url.password == "p@ss:/word"


class TestIdentifierSafety:
    def test_rejects_injection_attempt(self):
        from app.connect.oracle import _identifier

        with pytest.raises(ValueError):
            _identifier('ORDERS"; DROP TABLE ORDERS; --')

    def test_accepts_ordinary_identifier(self):
        from app.connect.oracle import _identifier

        assert _identifier("ORDERS_2026") == "ORDERS_2026"

    def test_quote_escapes_embedded_double_quote(self):
        from app.connect.oracle import _quote

        # `_quote` does not validate — `_identifier` is the gate. This checks
        # the escaping rule itself: a `"` inside a name that reached `_quote`
        # some other way must not close the identifier early.
        assert _quote('weird"name') == '"weird""name"'


class TestCursorEncoding:
    def test_roundtrips_ordinary_watermark(self):
        from app.connect.oracle import _decode_cursor, _encode_cursor

        cursor = _encode_cursor("2026-08-21T00:00:00", "42")
        assert _decode_cursor(cursor) == ("2026-08-21T00:00:00", "42")

    def test_null_watermark_resumes_without_raising(self):
        from app.connect.oracle import _NULL_PHASE, _decode_cursor, _encode_cursor

        cursor = _encode_cursor(None, "7")
        wm, key = _decode_cursor(cursor)
        assert key == "7"
        assert wm == _NULL_PHASE

    def test_bare_scalar_cursor_is_still_accepted(self):
        from app.connect.oracle import _decode_cursor

        assert _decode_cursor("2026-08-21") == ("2026-08-21", None)

    def test_empty_cursor_decodes_to_none(self):
        from app.connect.oracle import _decode_cursor

        assert _decode_cursor(None) == (None, None)
        assert _decode_cursor("") == (None, None)


def test_grant_script_uses_select_any_table_not_a_missing_schema_wide_grant():
    from app.connect.oracle import OracleConnector

    script = OracleConnector().generate_grant_script({
        "username": "helix_reader", "schemas": "procurement,quality",
    })
    assert "GRANT SELECT ANY TABLE TO" in script
    assert 'CREATE USER "HELIX_READER"' in script or "helix_reader" in script.lower()


def test_grant_script_logminer_is_separate_and_optional():
    from app.connect.oracle import OracleConnector

    script = OracleConnector().generate_grant_script({"username": "helix_reader"})
    assert "Optional, and NOT required for polling" in script
    assert "ADD SUPPLEMENTAL LOG DATA" in script


def test_grant_script_no_plaintext_password_literal():
    from app.connect.oracle import OracleConnector

    script = OracleConnector().generate_grant_script({"username": "helix_reader"})
    assert 'IDENTIFIED BY "<set-a-strong-password>"' in script


class TestSourceInspection:
    """Mirrors `test_sqlserver.py`'s `TestSourceInspection` — checking
    properties source-level where a live server is not available."""

    def test_discover_uses_all_tab_columns_not_information_schema(self):
        from app.connect.oracle import OracleConnector

        src = inspect.getsource(OracleConnector.discover)
        # A least-privilege reader on a real customer database sees zero rows
        # through an owner-filtered INFORMATION_SCHEMA-style view — the same
        # trap `postgres.py` and `sqlserver.py` both avoid.
        assert "ALL_TAB_COLUMNS" in src
        assert "ALL_CONSTRAINTS" in src

    def test_discover_prefers_oracle_maintained_flag_over_the_fallback_list(self):
        from app.connect.oracle import OracleConnector

        src = inspect.getsource(OracleConnector.discover)
        assert "ORACLE_MAINTAINED" in src
        assert "FALLBACK_SYSTEM_SCHEMAS" in src

    def test_read_uses_or_form_not_row_value_comparison(self):
        from app.connect.oracle import OracleConnector

        src = inspect.getsource(OracleConnector.read)
        assert "OR (" in src

    def test_read_uses_fetch_first_not_rownum(self):
        from app.connect.oracle import OracleConnector

        src = inspect.getsource(OracleConnector.read)
        # ROWNUM is applied BEFORE ORDER BY, which silently returns the wrong
        # `limit` rows for a cursor-ordered read — FETCH FIRST is the
        # ANSI-standard, order-correct alternative Oracle has supported since
        # 12c.
        assert "FETCH FIRST" in src
        assert "ROWNUM" not in src

    def test_capture_raises_not_supported_rather_than_returning_silently(self):
        from app.connect.oracle import OracleConnector

        src = inspect.getsource(OracleConnector.capture)
        assert "NotSupported" in src
        assert "change_feed" in src

    def test_capture_always_ends_the_logminer_session_even_on_failure(self):
        from app.connect.oracle import OracleConnector

        src = inspect.getsource(OracleConnector.capture)
        assert "END_LOGMNR" in src
        assert "finally" in src

    def test_test_uses_privilege_views_not_a_write_attempt(self):
        from app.connect.oracle import OracleConnector

        src = inspect.getsource(OracleConnector.test)
        assert "ALL_TAB_PRIVS_RECD" in src
        assert "INSERT INTO" not in src
