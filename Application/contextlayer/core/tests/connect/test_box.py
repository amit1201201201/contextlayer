"""Unit and mock tests for the Box connector."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

from app.connect.box import BoxConnector
from app.connect.errors import AuthFailed, PermissionDenied, RateLimited


def _config(**extra) -> dict:
    return {
        "client_id": "cid", "client_secret": "secret", "enterprise_id": "ent1",
        **extra,
    }


def test_capabilities_and_auth_methods():
    conn = BoxConnector()
    caps = conn.capabilities()
    assert caps.capture_tier == "T5"
    assert caps.change_feed is False

    methods = conn.auth_methods()
    assert [m.key for m in methods] == ["ccg"]
    names = {f["name"] for f in methods[0].fields}
    assert {"client_id", "client_secret", "enterprise_id", "user_email", "folder_ids"} <= names


def test_client_requires_all_three_core_fields():
    conn = BoxConnector()
    try:
        conn._client({"client_id": "x"})
        assert False, "should have raised"
    except AuthFailed:
        pass


def test_grant_script_adds_manage_users_only_when_impersonating():
    conn = BoxConnector()
    base = conn.generate_grant_script(_config())
    assert "Manage users" not in base
    impersonating = conn.generate_grant_script(_config(user_email="a@b.com"))
    assert "Manage users" in impersonating


def test_map_error_classifies_by_status_and_message():
    conn = BoxConnector()
    unauthorized = Exception("401 unauthorized: invalid_grant")
    assert isinstance(conn._map_error(unauthorized), AuthFailed)
    forbidden = Exception("403 forbidden: access_denied_by_scope")
    assert isinstance(conn._map_error(forbidden), PermissionDenied)
    limited = Exception("429 Too Many Requests")
    assert isinstance(conn._map_error(limited), RateLimited)


@patch("box_sdk_gen.BoxClient")
@patch("box_sdk_gen.BoxCCGAuth")
def test_discover_walks_folders_and_flags_readable_files(mock_auth_cls, mock_client_cls):
    mock_client = MagicMock()
    mock_client_cls.return_value = mock_client

    file_item = MagicMock()
    file_item.type = "file"
    file_item.id = "f1"
    file_item.name = "report.pdf"
    file_item.size = 4096
    file_item.modified_at = "2026-01-01T00:00:00Z"

    listing = MagicMock()
    listing.entries = [file_item]
    mock_client.folders.get_folder_items.return_value = listing

    conn = BoxConnector()
    discovered = conn.discover(_config())

    assert len(discovered) == 1
    assert discovered[0].object_kind == "folder"
    cols = discovered[0].columns
    assert cols[0]["name"] == "report.pdf"
    assert cols[0]["readable"] is True
    assert cols[0]["box_file_id"] == "f1"


@patch("box_sdk_gen.BoxClient")
@patch("box_sdk_gen.BoxCCGAuth")
def test_read_downloads_file_content(mock_auth_cls, mock_client_cls):
    mock_client = MagicMock()
    mock_client_cls.return_value = mock_client

    file_item = MagicMock()
    file_item.type = "file"
    file_item.id = "f1"
    file_item.name = "data.csv"
    file_item.size = 128
    file_item.modified_at = "2026-01-01T00:00:00Z"

    listing = MagicMock()
    listing.entries = [file_item]
    mock_client.folders.get_folder_items.return_value = listing

    stream = MagicMock()
    stream.read.return_value = b"a,b\n1,2\n"
    mock_client.downloads.download_file.return_value = stream

    conn = BoxConnector()
    rows = list(conn.read(_config(), spec={"object_name": "0"}))

    assert len(rows) == 1
    assert rows[0]["key"] == "f1"
    assert rows[0]["content"] == b"a,b\n1,2\n"


@patch("box_sdk_gen.BoxClient")
@patch("box_sdk_gen.BoxCCGAuth")
def test_client_impersonates_when_user_email_given(mock_auth_cls, mock_client_cls):
    mock_client = MagicMock()
    mock_client_cls.return_value = mock_client

    user = MagicMock()
    user.login = "person@example.com"
    user.id = "u123"
    users_page = MagicMock()
    users_page.entries = [user]
    mock_client.users.get_users.return_value = users_page

    impersonated = MagicMock()
    mock_client.with_user_subject.return_value = impersonated

    conn = BoxConnector()
    result = conn._client(_config(user_email="person@example.com"))

    mock_client.with_user_subject.assert_called_once_with("u123")
    assert result is impersonated
