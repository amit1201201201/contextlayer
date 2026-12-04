"""Unit and mock tests for the Dropbox connector."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

from app.connect.dropbox_connector import DropboxConnector
from app.connect.errors import AuthFailed, RateLimited


class FileMetadata:
    """Stand-in for `dropbox.files.FileMetadata` -- production code
    discriminates entries by `type(entry).__name__`, so the class must
    literally be named this, not just quack like it."""

    def __init__(self, **kw):
        self.__dict__.update(kw)


def _config(**extra) -> dict:
    return {
        "app_key": "key", "app_secret": "secret", "refresh_token": "rtok",
        **extra,
    }


def test_capabilities_and_auth_methods():
    conn = DropboxConnector()
    caps = conn.capabilities()
    assert caps.capture_tier == "T5"
    assert caps.change_feed is False

    methods = conn.auth_methods()
    assert [m.key for m in methods] == ["refresh_token"]
    names = {f["name"] for f in methods[0].fields}
    assert {"app_key", "app_secret", "refresh_token", "member_id", "root_path"} <= names


def test_client_requires_all_three_core_fields():
    conn = DropboxConnector()
    try:
        conn._client({"app_key": "x"})
        assert False, "should have raised"
    except AuthFailed:
        pass


def test_grant_script_adds_team_scope_only_when_member_id_given():
    conn = DropboxConnector()
    base = conn.generate_grant_script(_config())
    assert "team_data.member" not in base
    team = conn.generate_grant_script(_config(member_id="dbmid:123"))
    assert "team_data.member" in team


def test_map_error_classifies_rate_limit():
    conn = DropboxConnector()
    limited = Exception("429 too_many_requests")
    assert isinstance(conn._map_error(limited), RateLimited)


@patch("dropbox.Dropbox")
def test_discover_groups_files_by_folder_and_flags_readable(mock_dbx_cls):
    mock_client = MagicMock()
    mock_dbx_cls.return_value = mock_client

    entry = FileMetadata(
        name="report.pdf", path_display="/reports/report.pdf",
        path_lower="/reports/report.pdf", size=4096,
        server_modified="2026-01-01T00:00:00Z",
    )

    result = MagicMock()
    result.entries = [entry]
    result.has_more = False
    mock_client.files_list_folder.return_value = result

    conn = DropboxConnector()
    discovered = conn.discover(_config())

    assert len(discovered) == 1
    assert discovered[0].object_name == "/reports"
    cols = discovered[0].columns
    assert cols[0]["name"] == "report.pdf"
    assert cols[0]["readable"] is True


@patch("dropbox.Dropbox")
def test_read_downloads_file_content(mock_dbx_cls):
    mock_client = MagicMock()
    mock_dbx_cls.return_value = mock_client

    entry = FileMetadata(
        name="data.csv", path_lower="/data.csv", path_display="/data.csv",
        size=128, server_modified="2026-01-01T00:00:00Z",
    )

    result = MagicMock()
    result.entries = [entry]
    mock_client.files_list_folder.return_value = result

    response = MagicMock()
    response.content = b"a,b\n1,2\n"
    mock_client.files_download.return_value = (MagicMock(), response)

    conn = DropboxConnector()
    rows = list(conn.read(_config(), spec={"object_name": "(root)"}))

    assert len(rows) == 1
    assert rows[0]["key"] == "/data.csv"
    assert rows[0]["content"] == b"a,b\n1,2\n"


@patch("dropbox.DropboxTeam")
def test_client_uses_team_as_user_when_member_id_given(mock_team_cls):
    mock_team = MagicMock()
    mock_team_cls.return_value = mock_team
    impersonated = MagicMock()
    mock_team.as_user.return_value = impersonated

    conn = DropboxConnector()
    result = conn._client(_config(member_id="dbmid:123"))

    mock_team.as_user.assert_called_once_with("dbmid:123")
    assert result is impersonated
