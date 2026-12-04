"""Unit and mock tests for GitHub connector (Batch 5)."""

from __future__ import annotations

import base64
from unittest.mock import MagicMock, patch
import pytest
import httpx

from app.connect.github import GitHubConnector
from app.connect.errors import AuthFailed, RateLimited


def test_github_capabilities_and_auth_methods():
    conn = GitHubConnector()
    caps = conn.capabilities()
    assert caps.incremental is True
    assert caps.change_feed is True
    assert caps.capture_tier == "T4"

    methods = conn.auth_methods()
    keys = [m.key for m in methods]
    assert "personal_access_token" in keys
    assert "oauth2" in keys


@patch("httpx.Client.request")
def test_github_test_success_and_rate_limits(mock_request):
    # Mock /user response
    mock_user_resp = MagicMock(spec=httpx.Response)
    mock_user_resp.status_code = 200
    mock_user_resp.headers = {"x-ratelimit-remaining": "4950", "x-ratelimit-limit": "5000"}
    mock_user_resp.json.return_value = {
        "login": "octocat",
        "name": "The Octocat",
    }

    # Mock /rate_limit response
    mock_rate_resp = MagicMock(spec=httpx.Response)
    mock_rate_resp.status_code = 200
    mock_rate_resp.headers = {}
    mock_rate_resp.json.return_value = {
        "resources": {"core": {"limit": 5000, "remaining": 4950}}
    }

    mock_request.side_effect = [mock_user_resp, mock_rate_resp]

    conn = GitHubConnector()
    test_res = conn.test({"access_token": "ghp_valid_token"})
    assert test_res.ok is True
    assert "@octocat" in test_res.detail
    assert "4950/5000" in test_res.detail


@patch("httpx.Client.request")
def test_github_test_auth_failure_401(mock_request):
    mock_resp = MagicMock(spec=httpx.Response)
    mock_resp.status_code = 401
    mock_resp.headers = {}
    mock_request.return_value = mock_resp

    conn = GitHubConnector()
    test_res = conn.test({"access_token": "ghp_invalid"})
    assert test_res.ok is False
    assert "Bad credentials" in test_res.detail


@patch("httpx.Client.request")
def test_github_discover_repos_and_filtering(mock_request):
    mock_repos_resp = MagicMock(spec=httpx.Response)
    mock_repos_resp.status_code = 200
    mock_repos_resp.headers = {"link": ""}
    mock_repos_resp.json.return_value = [
        {
            "id": 101,
            "name": "helix-core",
            "full_name": "acme/helix-core",
            "default_branch": "main",
            "visibility": "private",
            "open_issues_count": 5,
            "stargazers_count": 12,
            "updated_at": "2026-08-20T10:00:00Z",
        },
        {
            "id": 102,
            "name": "docs-site",
            "full_name": "acme/docs-site",
            "default_branch": "main",
            "visibility": "public",
            "open_issues_count": 2,
            "stargazers_count": 45,
            "updated_at": "2026-08-20T11:00:00Z",
        },
    ]

    mock_request.return_value = mock_repos_resp

    conn = GitHubConnector()

    # 1. Discover all
    discovered = conn.discover({"access_token": "ghp_token"})
    assert len(discovered) == 2
    names = {d.object_name for d in discovered}
    assert "acme/helix-core" in names
    assert "acme/docs-site" in names

    # 2. Discover with filter
    filtered = conn.discover({"access_token": "ghp_token", "repos_filter": "helix-core"})
    assert len(filtered) == 1
    assert filtered[0].object_name == "acme/helix-core"


@patch("httpx.Client.request")
def test_github_read_issues_and_code_files(mock_request):
    # 1. Discovery response
    mock_repos_resp = MagicMock(spec=httpx.Response)
    mock_repos_resp.status_code = 200
    mock_repos_resp.headers = {"link": ""}
    mock_repos_resp.json.return_value = [
        {
            "id": 101,
            "name": "helix-core",
            "full_name": "acme/helix-core",
            "default_branch": "main",
            "open_issues_count": 1,
            "updated_at": "2026-08-20T10:00:00Z",
        }
    ]

    # 2. Issues response
    mock_issues_resp = MagicMock(spec=httpx.Response)
    mock_issues_resp.status_code = 200
    mock_issues_resp.headers = {}
    mock_issues_resp.json.return_value = [
        {
            "number": 42,
            "title": "Add GitHub Connector",
            "body": "Implement Batch 5 GitHub connector for Helix",
            "user": {"login": "developer1"},
            "state": "open",
            "html_url": "https://github.com/acme/helix-core/issues/42",
            "updated_at": "2026-08-20T12:00:00Z",
            "labels": [{"name": "enhancement"}],
            "comments": 1,
        }
    ]

    # 3. Issue comments response
    mock_comments_resp = MagicMock(spec=httpx.Response)
    mock_comments_resp.status_code = 200
    mock_comments_resp.headers = {}
    mock_comments_resp.json.return_value = [
        {"user": {"login": "reviewer"}, "body": "Looks great, ready for testing!"}
    ]

    # 4. Git Tree response
    mock_tree_resp = MagicMock(spec=httpx.Response)
    mock_tree_resp.status_code = 200
    mock_tree_resp.headers = {}
    mock_tree_resp.json.return_value = {
        "tree": [
            {"path": "README.md", "type": "blob", "size": 120},
        ]
    }

    # 5. File content response
    mock_file_resp = MagicMock(spec=httpx.Response)
    mock_file_resp.status_code = 200
    mock_file_resp.headers = {}
    sample_md = "# Acme Helix Core\nEnterprise Context Platform."
    mock_file_resp.json.return_value = {
        "content": base64.b64encode(sample_md.encode("utf-8")).decode("utf-8")
    }

    mock_request.side_effect = [
        mock_repos_resp,     # discover in read()
        mock_issues_resp,    # GET issues
        mock_comments_resp,  # GET comments
        mock_tree_resp,      # GET git tree
        mock_file_resp,      # GET file contents
    ]

    conn = GitHubConnector()
    records = list(conn.read({"access_token": "ghp_test"}, spec={"object_name": "acme/helix-core"}))

    assert len(records) == 2
    issue_rec = next(r for r in records if r["kind"] == "issue")
    assert issue_rec["key"] == "acme/helix-core#42"
    assert issue_rec["title"] == "Add GitHub Connector"
    assert "reviewer" in issue_rec["text"]
    assert issue_rec["url"] == "https://github.com/acme/helix-core/issues/42"

    file_rec = next(r for r in records if r["kind"] == "doc_file")
    assert file_rec["key"] == "acme/helix-core/README.md"
    assert "Acme Helix Core" in file_rec["text"]
    assert file_rec["url"] == "https://github.com/acme/helix-core/blob/main/README.md"
