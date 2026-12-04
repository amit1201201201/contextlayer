"""Unit and mock tests for GitLab SaaS and Self-Managed connector."""

from __future__ import annotations

from unittest.mock import MagicMock, patch
import pytest

from app.connect.errors import AuthFailed, RateLimited
from app.connect.gitlab import GitLabConnector


def test_gitlab_capabilities_and_auth_methods():
    conn = GitLabConnector()
    caps = conn.capabilities()
    assert caps.incremental is True
    assert caps.change_feed is True
    assert caps.capture_tier == "T4"

    methods = conn.auth_methods()
    keys = [m.key for m in methods]
    assert "personal_access_token" in keys
    assert "oauth2" in keys

    pat_method = next(m for m in methods if m.key == "personal_access_token")
    field_names = [f["name"] for f in pat_method.fields]
    assert "token" in field_names
    assert "api_url" in field_names
    assert "projects_filter" in field_names
    assert "include_issues" in field_names
    assert "include_merge_requests" in field_names
    assert "include_code_files" in field_names


def test_gitlab_test_success_and_version_check():
    conn = GitLabConnector()
    config = {
        "auth_method": "personal_access_token",
        "token": "glpat-test-valid-token-12345",
    }

    mock_user_resp = MagicMock()
    mock_user_resp.status_code = 200
    mock_user_resp.json.return_value = {
        "id": 42,
        "username": "tanuki_dev",
        "name": "Tanuki Developer",
    }

    mock_ver_resp = MagicMock()
    mock_ver_resp.status_code = 200
    mock_ver_resp.json.return_value = {
        "version": "17.3.0-ee",
        "revision": "c0ffee123",
    }

    with patch("httpx.Client.request") as mock_req:
        mock_req.side_effect = [mock_user_resp, mock_ver_resp]
        res = conn.test(config)

    assert res.ok is True
    assert "@tanuki_dev" in res.detail
    assert "17.3.0-ee" in res.detail


def test_gitlab_test_auth_failure_401():
    conn = GitLabConnector()
    config = {
        "auth_method": "personal_access_token",
        "token": "glpat-expired-token",
    }

    mock_resp = MagicMock()
    mock_resp.status_code = 401
    mock_resp.text = '{"message": "401 Unauthorized"}'

    with patch("httpx.Client.request", return_value=mock_resp):
        res = conn.test(config)

    assert res.ok is False
    assert "Authentication failed" in res.detail or "401" in res.detail


def test_gitlab_project_discovery_and_filtering():
    conn = GitLabConnector()
    config = {
        "token": "glpat-test-token",
        "projects_filter": "core-group/service-alpha, 999",
    }

    mock_projects = [
        {
            "id": 101,
            "name": "service-alpha",
            "path_with_namespace": "core-group/service-alpha",
            "default_branch": "main",
            "visibility": "private",
            "web_url": "https://gitlab.com/core-group/service-alpha",
            "star_count": 5,
            "open_issues_count": 12,
            "last_activity_at": "2026-08-20T10:00:00Z",
        },
        {
            "id": 999,
            "name": "service-beta",
            "path_with_namespace": "core-group/service-beta",
            "default_branch": "master",
            "visibility": "internal",
            "web_url": "https://gitlab.com/core-group/service-beta",
            "star_count": 2,
            "open_issues_count": 4,
            "last_activity_at": "2026-08-19T10:00:00Z",
        },
        {
            "id": 202,
            "name": "service-gamma",
            "path_with_namespace": "other-group/service-gamma",
            "default_branch": "main",
            "visibility": "public",
            "open_issues_count": 0,
        },
    ]

    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.json.return_value = mock_projects
    mock_resp.headers = {"X-Next-Page": ""}

    with patch("httpx.Client.request", return_value=mock_resp):
        discovered = conn.discover(config)

    # Only project 101 and 999 should pass whitelist filter
    assert len(discovered) == 2
    names = [d.object_name for d in discovered]
    assert "core-group/service-alpha" in names
    assert "core-group/service-beta" in names

    alpha = next(d for d in discovered if d.object_name == "core-group/service-alpha")
    col_map = {c["name"]: c.get("value") for c in alpha.columns}
    assert col_map["project_id"] == 101
    assert col_map["default_branch"] == "main"
    assert col_map["star_count"] == 5
    assert alpha.row_count_estimate == 12


def test_gitlab_read_issues_mrs_and_markdown_docs():
    conn = GitLabConnector()
    config = {
        "token": "glpat-test-token",
        "include_issues": True,
        "include_merge_requests": True,
        "include_code_files": True,
        "file_extensions": ".md,.py",
    }

    # Mock Discover
    mock_project = {
        "id": 500,
        "name": "helix-pipeline",
        "path_with_namespace": "pwc/helix-pipeline",
        "default_branch": "main",
        "web_url": "https://gitlab.com/pwc/helix-pipeline",
        "open_issues_count": 1,
    }

    mock_discover_resp = MagicMock()
    mock_discover_resp.status_code = 200
    mock_discover_resp.json.return_value = [mock_project]
    mock_discover_resp.headers = {"X-Next-Page": ""}

    # Mock Issue & Notes
    mock_issue = {
        "id": 1001,
        "iid": 1,
        "title": "Resolve ingestion watermark lag",
        "state": "opened",
        "author": {"username": "ather_eng"},
        "labels": ["backend", "performance"],
        "created_at": "2026-08-15T12:00:00Z",
        "updated_at": "2026-08-16T12:00:00Z",
        "description": "Ensure watermarks handle microsecond timestamps correctly.",
    }
    mock_issues_resp = MagicMock()
    mock_issues_resp.status_code = 200
    mock_issues_resp.json.return_value = [mock_issue]
    mock_issues_resp.headers = {"X-Next-Page": ""}

    mock_note = {
        "author": {"username": "reviewer_alex"},
        "body": "Fixed in PR #42 with ISO-8601 formatting.",
        "created_at": "2026-08-16T14:00:00Z",
        "system": False,
    }
    mock_notes_resp = MagicMock()
    mock_notes_resp.status_code = 200
    mock_notes_resp.json.return_value = [mock_note]

    # Mock Merge Request
    mock_mr = {
        "id": 2001,
        "iid": 42,
        "title": "Fix watermark precision in batch pipeline",
        "state": "merged",
        "author": {"username": "ather_eng"},
        "source_branch": "fix/watermarks",
        "target_branch": "main",
        "created_at": "2026-08-16T12:00:00Z",
        "updated_at": "2026-08-17T12:00:00Z",
        "merged_at": "2026-08-17T12:00:00Z",
        "description": "Passes all 222 test suites.",
        "draft": False,
    }
    mock_mrs_resp = MagicMock()
    mock_mrs_resp.status_code = 200
    mock_mrs_resp.json.return_value = [mock_mr]
    mock_mrs_resp.headers = {"X-Next-Page": ""}

    # Mock Git Tree & File Content
    mock_tree = [
        {"type": "blob", "path": "docs/architecture.md"},
        {"type": "blob", "path": "src/main.py"},
        {"type": "blob", "path": "images/logo.png"},  # Ignored extension
    ]
    mock_tree_resp = MagicMock()
    mock_tree_resp.status_code = 200
    mock_tree_resp.json.return_value = mock_tree
    mock_tree_resp.headers = {"X-Next-Page": ""}

    mock_file_content_1 = MagicMock()
    mock_file_content_1.status_code = 200
    mock_file_content_1.content = b"# Architecture Overview\nContext Helix ingestion system.\nLine 3."

    mock_file_content_2 = MagicMock()
    mock_file_content_2.status_code = 200
    mock_file_content_2.content = b"def run():\n    print('Helix running')\n"

    def _mock_request_router(method, url, **kwargs):
        if url.endswith("/projects"):
            return mock_discover_resp
        if "/issues/" in url and "/notes" in url:
            return mock_notes_resp
        if url.endswith("/issues"):
            return mock_issues_resp
        if url.endswith("/merge_requests"):
            return mock_mrs_resp
        if "/repository/tree" in url:
            return mock_tree_resp
        if "docs%2Farchitecture.md" in url or "architecture.md" in url:
            return mock_file_content_1
        if "src%2Fmain.py" in url or "main.py" in url:
            return mock_file_content_2
        return MagicMock(status_code=404, text="Not Found")

    with patch("httpx.Client.request", side_effect=_mock_request_router):
        records = list(conn.read(config))

    assert len(records) == 4  # 1 issue, 1 MR, 2 files

    # Verify Issue record
    issue_rec = next(r for r in records if r["source_kind"] == "gitlab_issue")
    assert issue_rec["iid"] == 1
    assert issue_rec["title"] == "Resolve ingestion watermark lag"
    assert issue_rec["comments_count"] == 1
    assert issue_rec["comments"][0]["author"] == "reviewer_alex"

    # Verify MR record
    mr_rec = next(r for r in records if r["source_kind"] == "gitlab_merge_request")
    assert mr_rec["iid"] == 42
    assert mr_rec["state"] == "merged"

    # Verify Markdown file record & permalink
    doc_rec = next(r for r in records if r.get("path") == "docs/architecture.md")
    assert doc_rec["line_count"] == 3
    assert doc_rec["permalink"] == "https://gitlab.com/pwc/helix-pipeline/-/blob/main/docs/architecture.md#L1-L3"


def test_gitlab_self_managed_custom_url():
    conn = GitLabConnector()
    config = {
        "auth_method": "oauth2",
        "access_token": "bearer-token-12345",
        "api_url": "https://gitlab.enterprise.internal",
    }

    base_url, headers = conn._build_client_and_headers(config)
    assert base_url == "https://gitlab.enterprise.internal/api/v4"
    assert headers["Authorization"] == "Bearer bearer-token-12345"
    assert "PRIVATE-TOKEN" not in headers


def test_gitlab_grant_script():
    conn = GitLabConnector()
    script = conn.generate_grant_script({})
    assert "read_api" in script
    assert "read_repository" in script
    assert "glpat-" in script
