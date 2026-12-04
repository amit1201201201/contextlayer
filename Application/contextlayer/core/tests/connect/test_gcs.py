"""Unit and mock tests for Google Cloud Storage connector."""

from __future__ import annotations

from unittest.mock import MagicMock, patch
import pytest

from app.connect.gcs import GcsConnector


def test_gcs_capabilities_and_auth_methods():
    conn = GcsConnector()
    caps = conn.capabilities()
    assert caps.incremental is True
    assert caps.capture_tier == "T5"

    methods = conn.auth_methods()
    keys = [m.key for m in methods]
    assert "service_account_key" in keys
    assert "google_iam" in keys
    assert "hmac_key" in keys


@patch("google.oauth2.service_account.Credentials.from_service_account_info")
@patch("google.cloud.storage.Client")
def test_gcs_test_and_discovery(mock_client_cls, mock_creds_cls):
    mock_client = MagicMock()
    mock_bucket = MagicMock()
    mock_bucket.versioning_enabled = True

    blob1 = MagicMock()
    blob1.name = "reports/annual_2026.csv"
    blob1.size = 4096
    blob1.updated = None

    mock_client.get_bucket.return_value = mock_bucket
    mock_client.list_blobs.return_value = [blob1]

    mock_client_cls.return_value = mock_client

    conn = GcsConnector()
    config = {
        "auth_method": "service_account_key",
        "service_account_json": '{"type": "service_account", "project_id": "pwc-helix"}',
        "bucket": "pwc-data-lake",
    }

    test_res = conn.test(config)
    assert test_res.ok is True
    assert "pwc-data-lake" in test_res.detail

    discovered = conn.discover(config)
    assert len(discovered) == 1
    assert discovered[0].object_name == "reports"
    cols = [c["name"] for c in discovered[0].columns]
    assert "annual_2026.csv" in cols


@patch("google.oauth2.service_account.Credentials.from_service_account_info")
@patch("google.cloud.storage.Client")
def test_gcs_read_streaming(mock_client_cls, mock_creds_cls):
    mock_client = MagicMock()
    mock_bucket = MagicMock()
    mock_blob = MagicMock()
    mock_blob.name = "data/users.parquet"
    mock_blob.size = 128
    mock_blob.updated = None
    mock_blob.download_as_bytes.return_value = b"PAR1..."

    mock_client.get_bucket.return_value = mock_bucket
    mock_client.list_blobs.return_value = [mock_blob]
    mock_client_cls.return_value = mock_client

    conn = GcsConnector()
    config = {
        "auth_method": "service_account_key",
        "service_account_json": '{"type": "service_account", "project_id": "pwc-helix"}',
        "bucket": "pwc-data-lake",
    }

    rows = list(conn.read(config, spec={"prefix": "data/"}))
    assert len(rows) == 1
    assert rows[0]["key"] == "data/users.parquet"
    assert rows[0]["content"] == b"PAR1..."
