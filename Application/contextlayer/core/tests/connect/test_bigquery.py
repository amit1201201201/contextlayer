"""Unit and mock tests for the BigQuery connector.

Follows `test_gcs.py`'s pattern — `BigQueryConnector` wraps a vendor client
(`google.cloud.bigquery.Client`), not a SQLAlchemy engine, so it is mocked
the same way `test_gcs.py` mocks `google.cloud.storage.Client`, not the way
`test_oracle.py`/`test_sqlserver.py` inspect a lazily-constructed engine URL.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, patch

import pytest

from app.connect.bigquery import BigQueryConnector, _flatten_schema, _identifier, _quote, _table_ref
from app.connect.errors import AuthFailed, NotSupported


def test_capabilities_and_auth_methods():
    conn = BigQueryConnector()
    caps = conn.capabilities()
    assert caps.capture_tier == "T1"
    assert caps.change_feed is True
    assert caps.deletes_detectable is True
    assert caps.schema_evolution is True

    methods = conn.auth_methods()
    keys = {m.key: m for m in methods}
    assert "adc" in keys and keys["adc"].secretless is True
    assert "service_account" in keys and keys["service_account"].secretless is False
    for method in methods:
        names = {f["name"] for f in method.fields}
        assert {"project_id", "location"} <= names


# --------------------------------------------------------------------------- #
#  Pure helpers — no mocking needed
# --------------------------------------------------------------------------- #

def test_identifier_rejects_unsafe_input():
    assert _identifier("orders") == "orders"
    with pytest.raises(ValueError):
        _identifier("orders; DROP TABLE x")
    with pytest.raises(ValueError):
        _identifier("")


def test_quote_and_table_ref():
    assert _quote("orders") == "`orders`"
    assert _table_ref("proj", "ds", "tbl") == "`proj.ds.tbl`"


class _FakeField:
    def __init__(self, name, field_type, mode="NULLABLE", fields=()):
        self.name = name
        self.field_type = field_type
        self.mode = mode
        self.fields = fields


def test_flatten_schema_handles_nested_record_and_repeated():
    schema = [
        _FakeField("id", "INTEGER", "REQUIRED"),
        _FakeField("address", "RECORD", "NULLABLE", fields=[
            _FakeField("city", "STRING"),
            _FakeField("zip", "STRING"),
        ]),
        _FakeField("tags", "STRING", "REPEATED"),
    ]
    flat = {c["name"]: c for c in _flatten_schema(schema)}
    assert set(flat) == {"id", "address", "address.city", "address.zip", "tags"}
    assert flat["id"]["nullable"] is False
    assert flat["address.city"]["nullable"] is True
    assert flat["tags"]["repeated"] is True


# --------------------------------------------------------------------------- #
#  capture() — the 7-day CHANGES() retention trap
# --------------------------------------------------------------------------- #

def test_capture_raises_before_touching_the_client_when_cursor_is_stale():
    """A cursor older than 7 days must fail with the specific, named reason
    -- and must fail BEFORE any client/network work, so the diagnosis is
    never masked by an unrelated "no google-cloud-bigquery installed" error
    in an environment where the optional dependency happens to be missing."""
    stale_cursor = (datetime.now(timezone.utc) - timedelta(days=10)).isoformat()
    conn = BigQueryConnector()
    with pytest.raises(NotSupported) as exc_info:
        list(conn.capture(
            {"project_id": "p", "dataset": "d", "entity": "orders"}, stale_cursor
        ))
    assert exc_info.value.capability == "change_feed"
    assert "orders" in str(exc_info.value)


@patch("google.cloud.bigquery.Client")
@patch("google.auth.default")
def test_capture_within_window_calls_changes_tvf(mock_default, mock_client_cls):
    mock_default.return_value = (MagicMock(), "proj")
    mock_client = MagicMock()
    mock_client.project = "proj"
    mock_row = MagicMock()
    mock_row.items.return_value = [("id", 1), ("_CHANGE_TYPE", "INSERT")]
    mock_job = MagicMock()
    mock_job.result.return_value = [mock_row]
    mock_client.query.return_value = mock_job
    mock_client_cls.return_value = mock_client

    fresh_cursor = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
    conn = BigQueryConnector()
    rows = list(conn.capture(
        {"project_id": "proj", "dataset": "d", "location": "US", "entity": "orders"},
        fresh_cursor,
    ))
    assert rows == [{"id": 1, "_CHANGE_TYPE": "INSERT"}]
    sql_arg = mock_client.query.call_args[0][0]
    assert "CHANGES(TABLE" in sql_arg
    assert "`proj.d.orders`" in sql_arg


# --------------------------------------------------------------------------- #
#  discover() — free metadata path only, nested schema flattened
# --------------------------------------------------------------------------- #

@patch("google.cloud.bigquery.Client")
@patch("google.auth.default")
def test_discover_uses_free_metadata_not_information_schema(mock_default, mock_client_cls):
    mock_default.return_value = (MagicMock(), "proj")
    mock_client = MagicMock()
    mock_client.project = "proj"

    mock_table_item = MagicMock()
    mock_table_item.reference = "proj.sales.orders"

    mock_table = MagicMock()
    mock_table.table_id = "orders"
    mock_table.table_type = "TABLE"
    mock_table.num_rows = 42
    mock_table.schema = [_FakeField("id", "INTEGER", "REQUIRED")]

    mock_client.list_tables.return_value = [mock_table_item]
    mock_client.get_table.return_value = mock_table
    mock_client_cls.return_value = mock_client

    conn = BigQueryConnector()
    objs = conn.discover({"project_id": "proj", "dataset": "sales", "location": "US"})

    assert len(objs) == 1
    assert objs[0].object_name == "orders"
    assert objs[0].schema_name == "sales"
    assert objs[0].row_count_estimate == 42
    assert [c["name"] for c in objs[0].columns] == ["id"]
    # Never queried INFORMATION_SCHEMA -- discovery is metadata-list calls only.
    mock_client.query.assert_not_called()


# --------------------------------------------------------------------------- #
#  profile() — dry-run budget gate
# --------------------------------------------------------------------------- #

@patch("google.cloud.bigquery.Client")
@patch("google.auth.default")
def test_profile_skips_query_over_the_configured_byte_budget(mock_default, mock_client_cls):
    mock_default.return_value = (MagicMock(), "proj")
    mock_client = MagicMock()
    mock_client.project = "proj"

    dry_run_job = MagicMock()
    dry_run_job.total_bytes_processed = 10_000_000_000  # 10 GB
    mock_client.query.return_value = dry_run_job
    mock_client_cls.return_value = mock_client

    conn = BigQueryConnector()
    results = conn.profile(
        {
            "project_id": "proj", "dataset": "sales", "location": "US",
            "max_bytes_scanned_per_run": 1_000_000,  # 1 MB cap, far under the dry-run estimate
        },
        objects=["sales.orders"],
    )
    assert results == []
    # Only the dry-run call happened -- never the real (billed) query.
    assert mock_client.query.call_count == 1
    _, kwargs = mock_client.query.call_args
    assert kwargs["job_config"].dry_run is True


@patch("google.cloud.bigquery.Client")
@patch("google.auth.default")
def test_profile_runs_query_within_budget(mock_default, mock_client_cls):
    mock_default.return_value = (MagicMock(), "proj")
    mock_client = MagicMock()
    mock_client.project = "proj"

    dry_run_job = MagicMock()
    dry_run_job.total_bytes_processed = 100  # tiny
    real_row = MagicMock()
    real_row.items.return_value = [("id", 1)]
    real_job = MagicMock()
    real_job.result.return_value = [real_row]
    mock_client.query.side_effect = [dry_run_job, real_job]
    mock_client_cls.return_value = mock_client

    conn = BigQueryConnector()
    results = conn.profile(
        {
            "project_id": "proj", "dataset": "sales", "location": "US",
            "max_bytes_scanned_per_run": 1_000_000,
        },
        objects=["sales.orders"],
    )
    assert len(results) == 1
    assert results[0].row_count == 1
    assert mock_client.query.call_count == 2


# --------------------------------------------------------------------------- #
#  Auth — explicit JSON vs ADC fallback
# --------------------------------------------------------------------------- #

@patch("google.auth.load_credentials_from_dict")
def test_credentials_uses_explicit_json_when_given(mock_load):
    mock_load.return_value = (MagicMock(), "proj")
    conn = BigQueryConnector()
    conn._credentials({"credentials_json": '{"type": "service_account"}'})
    mock_load.assert_called_once()


@patch("google.auth.default")
def test_credentials_falls_back_to_adc_when_no_json_given(mock_default):
    mock_default.return_value = (MagicMock(), "proj")
    conn = BigQueryConnector()
    conn._credentials({})
    mock_default.assert_called_once()


def test_credentials_raises_auth_failed_on_bad_json():
    conn = BigQueryConnector()
    with pytest.raises(AuthFailed):
        conn._credentials({"credentials_json": "not valid json"})


def test_generate_grant_script_covers_both_required_roles():
    conn = BigQueryConnector()
    script = conn.generate_grant_script({"project_id": "my-proj"})
    assert "roles/bigquery.dataViewer" in script
    assert "roles/bigquery.jobUser" in script
    assert "my-proj" in script
