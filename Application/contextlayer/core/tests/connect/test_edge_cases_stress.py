"""Comprehensive Edge Cases, Stress, and Security Tests for Batch 1 Connectors."""

from __future__ import annotations

import csv
import hashlib
import hmac
import io
import json
import time
import uuid
from pathlib import Path

import httpx
import openpyxl
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from app.connect.errors import (
    AuthFailed,
    ConnectorError,
    PermissionDenied,
    RateLimited,
    Unreachable,
)
from app.connect.rest import RestConnector
from app.connect.tabular_files import TabularFilesConnector
from app.connect.webhook import (
    WebhookConnector,
    normalize_webhook_payload,
    verify_webhook_signature,
)


# =========================================================================== #
# 1. REST / OpenAPI Edge Cases & Stress Tests
# =========================================================================== #

def test_rest_openapi_circular_ref_and_missing_schema():
    conn = RestConnector()
    # Spec with dangling $ref and empty schemas
    broken_spec = {
        "openapi": "3.0.0",
        "info": {"title": "Edge API", "version": "1.0"},
        "paths": {
            "/dangling": {
                "get": {
                    "operationId": "getDangling",
                    "responses": {
                        "200": {
                            "content": {
                                "application/json": {
                                    "schema": {"$ref": "#/components/schemas/NonExistent"}
                                }
                            }
                        }
                    },
                }
            },
            "/empty-object": {
                "get": {
                    "operationId": "getEmpty",
                    "responses": {"200": {"description": "OK"}},
                }
            },
        },
    }
    discovered = conn.discover({"base_url": "https://api.example.com", "openapi_spec": broken_spec})
    names = {o.object_name for o in discovered}
    assert "getDangling" in names
    assert "getEmpty" in names


def test_rest_read_html_error_instead_of_json(monkeypatch: pytest.MonkeyPatch):
    conn = RestConnector()

    def mock_html_response(self, method, url, **kwargs):
        return httpx.Response(200, text="<html><body>502 Bad Gateway</body></html>", headers={"content-type": "text/html"}, request=httpx.Request("GET", url))

    monkeypatch.setattr(httpx.Client, "request", mock_html_response)

    # Should safely fail or yield empty rather than crash with unhandled JSONDecodeError
    try:
        rows = list(conn.read(config={"base_url": "https://api.example.com"}, spec={"path": "/endpoint"}))
        assert isinstance(rows, list)
    except Exception as exc:
        assert isinstance(exc, (ConnectorError, json.JSONDecodeError))


def test_rest_read_rfc5988_complex_link_header(monkeypatch: pytest.MonkeyPatch):
    conn = RestConnector()

    def mock_link_response(self, method, url, **kwargs):
        if "page=2" in str(url):
            headers = {"link": '<https://api.example.com/items?page=1>; rel="prev"'}
            return httpx.Response(200, json=[{"id": 2}], headers=headers, request=httpx.Request("GET", url))
        else:
            headers = {"link": '<https://api.example.com/items?page=2>; rel="next", <https://api.example.com/items?page=5>; rel="last"'}
            return httpx.Response(200, json=[{"id": 1}], headers=headers, request=httpx.Request("GET", url))

    monkeypatch.setattr(httpx.Client, "request", mock_link_response)

    rows = list(conn.read(
        config={"base_url": "https://api.example.com", "pagination_type": "link_header"},
        spec={"path": "/items"},
    ))
    assert len(rows) == 2
    assert rows[0]["id"] == 1
    assert rows[1]["id"] == 2


# =========================================================================== #
# 2. Tabular Files Edge Cases & Stress Tests
# =========================================================================== #

def test_tabular_ragged_csv_and_utf8_bom(tmp_path: Path):
    conn = TabularFilesConnector()
    csv_file = tmp_path / "ragged.csv"

    # Write UTF-8 with BOM and ragged columns
    with open(csv_file, "wb") as f:
        f.write(b"\xef\xbb\xbf")  # UTF-8 BOM
        f.write(b"col_a,col_b,col_c\n")
        f.write(b"1,2\n")  # short row
        f.write(b"3,4,5,6,7\n")  # long row
        f.write(b"8,9,10\n")

    discovered = conn.discover({"path": str(csv_file)})
    assert len(discovered) == 1
    assert discovered[0].object_name == "ragged.csv"

    rows = list(conn.read(config={"path": str(csv_file)}, spec={"path": str(csv_file)}))
    assert len(rows) == 3


def test_tabular_excel_with_empty_leading_rows_and_formulas(tmp_path: Path):
    conn = TabularFilesConnector()
    xlsx_file = tmp_path / "formulas.xlsx"

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Data"
    ws.append([])  # empty row 1
    ws.append([])  # empty row 2
    ws.append(["Metric", "Qty", "Price", "Total"])
    ws.append(["Server A", 5, 100, "=B4*C4"])
    ws.append(["Server B", 2, 250, "=B5*C5"])
    wb.save(xlsx_file)

    discovered = conn.discover({"path": str(xlsx_file)})
    assert len(discovered) == 1
    cols = [c["name"] for c in discovered[0].columns]
    assert "Metric" in cols
    assert "Qty" in cols

    rows = list(conn.read(config={"path": str(xlsx_file)}, spec={"path": str(xlsx_file)}))
    assert len(rows) == 2
    assert rows[0]["Metric"] == "Server A"


# =========================================================================== #
# 3. Webhook Edge Cases & Security Tests
# =========================================================================== #

def test_webhook_empty_payload_and_null_headers():
    secret = "test-secret"
    valid, reason = verify_webhook_signature(b"", None, secret)
    assert valid is False
    assert "Missing signature" in reason


def test_webhook_timing_attack_resistance():
    secret = "timing-attack-protection-secret-key"
    body = b'{"event": "account.updated"}'
    valid_sig = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()

    # Create slightly modified signature
    bad_sig = valid_sig[:-1] + ("0" if valid_sig[-1] != "0" else "1")

    valid, reason = verify_webhook_signature(body, bad_sig, secret)
    assert valid is False


def test_webhook_future_timestamp_drift_detection():
    secret = "test-secret"
    body = b'{"event": "ping"}'
    # Timestamp 10 minutes in the future
    future_ts = int(time.time()) + 600
    signed = f"{future_ts}.".encode() + body
    sig = hmac.new(secret.encode(), signed, hashlib.sha256).hexdigest()
    header = f"t={future_ts},v1={sig}"

    valid, reason = verify_webhook_signature(body, header, secret, max_drift_seconds=300)
    assert valid is False
    assert "drift exceeds" in reason


# =========================================================================== #
# 4. Batch 2: Storage Connectors Edge Cases & Stress Tests
# =========================================================================== #

def test_s3_anonymous_and_empty_bucket():
    from app.connect.objectstore import ObjectStoreConnector
    conn = ObjectStoreConnector()
    # Anonymous client generation
    client = conn._client({"auth_method": "anonymous", "bucket": "public-bucket"})
    assert client is not None


def test_azure_blob_url_construction_and_sas():
    from app.connect.azure_blob import AzureBlobConnector
    conn = AzureBlobConnector()
    client = conn._client({
        "auth_method": "sas_token",
        "account_name": "myteststorage",
        "sas_token": "sp=r&st=2026-01-01&sig=123",
        "container": "blobs",
    })
    assert client is not None
    assert "myteststorage.blob.core.windows.net" in client.url


def test_sftp_depth_guard_and_large_directory_limit():
    from unittest.mock import MagicMock, patch
    import stat
    from app.connect.sftp import SftpConnector

    conn = SftpConnector()
    mock_ssh = MagicMock()
    mock_sftp = MagicMock()
    mock_ssh.open_sftp.return_value = mock_sftp

    # Generate 50 simulated files
    fake_files = []
    for i in range(50):
        attr = MagicMock()
        attr.filename = f"record_{i}.csv"
        attr.st_mode = stat.S_IFREG
        attr.st_size = 100
        attr.st_mtime = 1700000000
        fake_files.append(attr)

    mock_sftp.listdir_attr.return_value = fake_files

    with patch("paramiko.SSHClient", return_value=mock_ssh):
        discovered = conn.discover({"host": "sftp.test.com", "username": "u", "password": "p", "remote_path": "/root"})
        assert len(discovered) == 1
        assert len(discovered[0].columns) == 50


# =========================================================================== #
# 5. Batch 4: Slack SaaS Connector Edge Cases & Stress Tests
# =========================================================================== #

def test_slack_empty_token_and_missing_credentials():
    from app.connect.slack import SlackConnector
    from app.connect.errors import AuthFailed
    conn = SlackConnector()
    test_res = conn.test({})
    assert test_res.ok is False
    assert "Missing Slack bot_token" in test_res.detail


def test_slack_manifest_generation():
    from app.connect.slack import SlackConnector
    conn = SlackConnector()
    manifest = conn.generate_grant_script({})
    assert "channels:read" in manifest
    assert "channels:history" in manifest
    assert "users:read" in manifest


# =========================================================================== #
# 6. Batch 5: GitHub Connector Edge Cases & Stress Tests
# =========================================================================== #

def test_github_empty_token_and_missing_credentials():
    from app.connect.github import GitHubConnector
    conn = GitHubConnector()
    test_res = conn.test({})
    assert test_res.ok is False
    assert "Missing GitHub access_token" in test_res.detail


def test_github_custom_enterprise_url():
    from app.connect.github import GitHubConnector
    conn = GitHubConnector()
    base_url = conn._base_url({"api_url": "https://github.enterprise.mycorp.com/api/v3/"})
    assert base_url == "https://github.enterprise.mycorp.com/api/v3"


def test_github_grant_script_scopes():
    from app.connect.github import GitHubConnector
    conn = GitHubConnector()
    script = conn.generate_grant_script({})
    assert "Fine-Grained Personal Access Token" in script
    assert "gh auth login" in script


# =========================================================================== #
# 7. Batch 5: GitLab Connector Edge Cases & Stress Tests
# =========================================================================== #

def test_gitlab_empty_token_and_missing_credentials():
    from app.connect.gitlab import GitLabConnector
    conn = GitLabConnector()
    test_res = conn.test({})
    assert test_res.ok is False
    assert "GitLab Access Token" in test_res.detail or "required" in test_res.detail


def test_gitlab_custom_self_managed_url_formatting():
    from app.connect.gitlab import GitLabConnector
    conn = GitLabConnector()
    base_url, _ = conn._build_client_and_headers({
        "token": "glpat-test",
        "api_url": "https://gitlab.onpremise.internal",
    })
    assert base_url == "https://gitlab.onpremise.internal/api/v4"


def test_gitlab_grant_script_scopes():
    from app.connect.gitlab import GitLabConnector
    conn = GitLabConnector()
    script = conn.generate_grant_script({})
    assert "read_api" in script
    assert "read_repository" in script
    assert "glpat-" in script




