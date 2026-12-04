"""Unit and mock tests for Slack connector (Batch 4 Spike)."""

from __future__ import annotations

from unittest.mock import MagicMock, patch
import pytest

from app.connect.slack import SlackConnector


def test_slack_capabilities_and_auth_methods():
    conn = SlackConnector()
    caps = conn.capabilities()
    assert caps.incremental is True
    assert caps.change_feed is True
    assert caps.capture_tier == "T4"

    methods = conn.auth_methods()
    keys = [m.key for m in methods]
    assert "bot_token" in keys
    assert "oauth2" in keys


@patch("slack_sdk.WebClient")
def test_slack_test_success_and_auth_failure(mock_webclient_cls):
    mock_client = MagicMock()
    mock_webclient_cls.return_value = mock_client

    # Test success
    mock_client.auth_test.return_value = {
        "ok": True,
        "team": "Acme Corp",
        "team_id": "T12345",
        "user": "helix_bot",
        "user_id": "U98765",
    }

    conn = SlackConnector()
    test_res = conn.test({"bot_token": "xoxb-valid-test-token"})
    assert test_res.ok is True
    assert "Acme Corp" in test_res.detail
    assert "@helix_bot" in test_res.detail

    # Test auth failure
    mock_client.auth_test.side_effect = Exception("invalid_auth")
    fail_res = conn.test({"bot_token": "xoxb-invalid"})
    assert fail_res.ok is False
    assert "Invalid token" in fail_res.detail


@patch("slack_sdk.WebClient")
def test_slack_channel_discovery_with_filtering(mock_webclient_cls):
    mock_client = MagicMock()
    mock_webclient_cls.return_value = mock_client

    mock_client.auth_test.return_value = {"ok": True, "team": "Acme Corp"}

    # Mock channels
    ch1 = {"id": "C01", "name": "general", "topic": {"value": "Company wide"}, "num_members": 50, "is_private": False}
    ch2 = {"id": "C02", "name": "random", "topic": {"value": "Off-topic"}, "num_members": 40, "is_private": False}
    ch3 = {"id": "C03", "name": "exec-private", "topic": {"value": "Exec"}, "num_members": 5, "is_private": True}

    mock_client.conversations_list.return_value = {
        "ok": True,
        "channels": [ch1, ch2, ch3],
        "response_metadata": {"next_cursor": ""},
    }

    conn = SlackConnector()
    
    # 1. Discover all
    discovered = conn.discover({"bot_token": "xoxb-test"})
    assert len(discovered) == 3
    names = {d.object_name for d in discovered}
    assert "#general" in names
    assert "#random" in names
    assert "#exec-private" in names

    # 2. Discover with filter
    filtered = conn.discover({"bot_token": "xoxb-test", "channels_filter": "general, random"})
    assert len(filtered) == 2
    f_names = {d.object_name for d in filtered}
    assert "#general" in f_names
    assert "#random" in f_names
    assert "#exec-private" not in f_names


@patch("slack_sdk.WebClient")
def test_slack_read_streaming_and_threads(mock_webclient_cls):
    mock_client = MagicMock()
    mock_webclient_cls.return_value = mock_client

    mock_client.auth_test.return_value = {"ok": True, "team": "Acme Corp"}
    mock_client.users_list.return_value = {
        "ok": True,
        "members": [
            {"id": "U01", "name": "alice", "real_name": "Alice Smith"},
            {"id": "U02", "name": "bob", "real_name": "Bob Jones"},
        ],
    }

    ch1 = {"id": "C01", "name": "engineering", "num_members": 10, "is_private": False}
    mock_client.conversations_list.return_value = {"ok": True, "channels": [ch1]}

    # Parent message with a thread reply
    msg1 = {
        "ts": "1700000100.000100",
        "user": "U01",
        "text": "Starting deployment of v2.5",
        "thread_ts": "1700000100.000100",
        "reply_count": 1,
    }
    mock_client.conversations_history.return_value = {
        "ok": True,
        "messages": [msg1],
        "response_metadata": {"next_cursor": ""},
    }

    # Thread reply
    reply1 = {
        "ts": "1700000150.000200",
        "user": "U02",
        "text": "Deployment verified on staging!",
    }
    mock_client.conversations_replies.return_value = {
        "ok": True,
        "messages": [msg1, reply1],
    }

    conn = SlackConnector()
    rows = list(conn.read({"bot_token": "xoxb-test"}, spec={"object_name": "#engineering"}))

    assert len(rows) == 1
    row = rows[0]
    assert row["key"] == "C01/1700000100.000100"
    assert row["user"] == "Alice Smith"
    assert row["text"] == "Starting deployment of v2.5"
    assert row["reply_count"] == 1
    assert len(row["thread_replies"]) == 1
    assert row["thread_replies"][0]["user"] == "Bob Jones"
    assert row["thread_replies"][0]["text"] == "Deployment verified on staging!"
