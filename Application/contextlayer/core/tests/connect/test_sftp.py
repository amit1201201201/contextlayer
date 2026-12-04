"""Unit and mock tests for SFTP connector."""

from __future__ import annotations

import stat
from unittest.mock import MagicMock, patch
import pytest

from app.connect.sftp import SftpConnector


def test_sftp_capabilities_and_auth_methods():
    conn = SftpConnector()
    caps = conn.capabilities()
    assert caps.incremental is True
    assert caps.capture_tier == "T4"

    methods = conn.auth_methods()
    keys = [m.key for m in methods]
    assert "password" in keys
    assert "private_key" in keys


@patch("paramiko.SSHClient")
def test_sftp_test_and_discovery(mock_ssh_cls):
    mock_ssh = MagicMock()
    mock_sftp = MagicMock()
    mock_ssh.open_sftp.return_value = mock_sftp
    mock_ssh_cls.return_value = mock_ssh

    # Mock listdir_attr
    attr_dir = MagicMock()
    attr_dir.filename = "reports"
    attr_dir.st_mode = stat.S_IFDIR

    attr_file = MagicMock()
    attr_file.filename = "sales.csv"
    attr_file.st_mode = stat.S_IFREG
    attr_file.st_size = 5000
    attr_file.st_mtime = 1700000000

    def mock_listdir_attr(path):
        if path == "/inbound":
            return [attr_dir]
        if path == "/inbound/reports":
            return [attr_file]
        return []

    mock_sftp.listdir_attr.side_effect = mock_listdir_attr
    mock_sftp.listdir.return_value = ["reports"]

    conn = SftpConnector()
    config = {
        "host": "sftp.example.com",
        "username": "tester",
        "password": "secretpassword",
        "remote_path": "/inbound",
    }

    test_res = conn.test(config)
    assert test_res.ok is True
    assert "/inbound" in test_res.detail

    discovered = conn.discover(config)
    assert len(discovered) == 1
    assert discovered[0].object_name == "/inbound/reports"
    cols = [c["name"] for c in discovered[0].columns]
    assert "sales.csv" in cols


@patch("paramiko.SSHClient")
def test_sftp_read_streaming(mock_ssh_cls):
    mock_ssh = MagicMock()
    mock_sftp = MagicMock()
    mock_ssh.open_sftp.return_value = mock_sftp
    mock_ssh_cls.return_value = mock_ssh

    attr_file = MagicMock()
    attr_file.filename = "invoice.pdf"
    attr_file.st_mode = stat.S_IFREG
    attr_file.st_size = 1200
    attr_file.st_mtime = 1700000000

    mock_sftp.listdir_attr.return_value = [attr_file]

    mock_remote_file = MagicMock()
    mock_remote_file.read.return_value = b"%PDF-1.5..."
    mock_remote_file.__enter__.return_value = mock_remote_file
    mock_sftp.open.return_value = mock_remote_file

    conn = SftpConnector()
    config = {
        "host": "sftp.example.com",
        "username": "tester",
        "password": "secretpassword",
        "remote_path": "/files",
    }

    rows = list(conn.read(config, spec={"object_name": "/files"}))
    assert len(rows) == 1
    assert rows[0]["key"] == "/files/invoice.pdf"
    assert rows[0]["content"] == b"%PDF-1.5..."
