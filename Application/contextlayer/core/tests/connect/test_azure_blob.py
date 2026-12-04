"""Unit and mock tests for Azure Blob Storage and ADLS Gen2 connector."""

from __future__ import annotations

import os
from unittest.mock import MagicMock, patch
import pytest

from app.connect.azure_blob import AzureBlobConnector


def test_azure_blob_capabilities_and_auth_methods():
    conn = AzureBlobConnector()
    caps = conn.capabilities()
    assert caps.incremental is True
    assert caps.capture_tier == "T5"

    methods = conn.auth_methods()
    keys = [m.key for m in methods]
    assert "account_key" in keys
    assert "connection_string" in keys
    assert "sas_token" in keys
    assert "managed_identity" in keys


@patch("azure.storage.blob.BlobServiceClient.from_connection_string")
def test_azure_blob_test_and_discovery(mock_from_conn_str):
    mock_service = MagicMock()
    mock_container = MagicMock()
    mock_service.get_container_client.return_value = mock_container
    mock_container.exists.return_value = True

    # Mock list_blobs
    blob1 = MagicMock()
    blob1.name = "finance/q1.csv"
    blob1.size = 1024
    blob1.last_modified = None

    blob2 = MagicMock()
    blob2.name = "finance/q2.xlsx"
    blob2.size = 2048
    blob2.last_modified = None

    mock_container.list_blobs.return_value = [blob1, blob2]

    mock_from_conn_str.return_value = mock_service

    conn = AzureBlobConnector()
    config = {
        "auth_method": "connection_string",
        "connection_string": "DefaultEndpointsProtocol=https;AccountName=test;AccountKey=test;EndpointSuffix=core.windows.net",
        "container": "finance-data",
    }

    test_res = conn.test(config)
    assert test_res.ok is True
    assert "finance-data" in test_res.detail

    # ONE OBJECT PER BLOB, NOT ONE PER FOLDER.
    #
    # This asserted the opposite — a single `prefix` object per virtual
    # directory with the files as columns — and that shape is what stopped
    # Azure Blob documents ever compiling. The planner selects documents by
    # object KIND (`DOCUMENT_KINDS` in autopilot/compose.py is
    # {document, text, spreadsheet}); a folder is none of those, so a container
    # of policy PDFs was planned as neither a document nor a table and the
    # compile skipped it with "not mapped by the approved plan".
    discovered = conn.discover(config)
    assert len(discovered) == 2, "one discovered object per blob"
    by_name = {o.object_name: o for o in discovered}
    assert set(by_name) == {"q1.csv", "q2.xlsx"}

    # The kind has to be one the planner will actually pick up. Asserted
    # against the planner's own set rather than a literal, so that if the
    # vocabulary moves this fails here instead of going quiet in a compile.
    from app.autopilot.compose import DOCUMENT_KINDS

    assert {o.object_kind for o in discovered} <= DOCUMENT_KINDS
    assert by_name["q1.csv"].object_kind == "spreadsheet"

    # The FOLDER travels in schema_name, because the read path matches on
    # (folder, name): two `policy.pdf` under different prefixes are two
    # documents, and basename alone converts whichever came first under both.
    assert by_name["q1.csv"].schema_name == "finance"

    # A file has no columns; its shape is its metadata — the files connector's
    # convention, so one set of classification rules covers both.
    cols = [c["name"] for c in by_name["q1.csv"].columns]
    assert cols == ["filename", "extension", "size_bytes", "relative_path"]


@patch("azure.storage.blob.BlobServiceClient")
def test_azure_blob_read_streaming(mock_blob_service_cls):
    mock_service = MagicMock()
    mock_container = MagicMock()
    mock_blob = MagicMock()
    mock_blob.name = "docs/policy.pdf"
    mock_blob.size = 500
    mock_blob.last_modified = None

    mock_container.list_blobs.return_value = [mock_blob]
    mock_blob_client = MagicMock()
    mock_blob_client.download_blob.return_value.readall.return_value = b"%PDF-1.4..."
    mock_container.get_blob_client.return_value = mock_blob_client
    mock_service.get_container_client.return_value = mock_container
    mock_blob_service_cls.return_value = mock_service

    conn = AzureBlobConnector()
    config = {
        "auth_method": "account_key",
        "account_name": "testacc",
        "account_key": "testkey",
        "container": "policies",
    }

    # THE SHAPE THE INGEST ACTUALLY CONSUMES.
    #
    # This asserted `key` and `content`, and those keys are the reason Azure
    # Blob documents produced nothing. `graph/compile_stages.py` reads
    # `row["path"]` and `row["text"]` from whatever a connector yields, so a
    # blob that WAS planned would have handed the converter an empty string and
    # been written as a "could not be read" Document — a green run with six
    # unusable concepts.
    #
    # `path` over `text` deliberately: the structured converter works on a file
    # path, and that is what OCRs a scan, keeps a table bound to its headers,
    # and attaches headings to passages. `text` is the plain-decode fallback.
    rows = list(conn.read(config, spec={"object_name": "policy.pdf", "schema_name": "docs"}))
    assert len(rows) == 1
    row = rows[0]
    assert set(row) >= {"object_name", "path", "text", "chars", "extraction"}
    assert row["object_name"] == "policy.pdf"
    assert row["path"], "the converter needs a path, not bytes"
    assert row["extraction"] == "downloaded"

    # A PDF HAS NO TEXT LAYER THE CONNECTOR CAN READ, and saying so is correct
    # rather than a failure: `compile_stages` clears this the moment the
    # converter succeeds. The alternative — inventing text by decoding the
    # bytes — is what put `%PDF-1.4 %...ReportLab...` into the bundle as prose.
    assert row["text"] == ""
    assert row["error"] == "no text layer; the converter reads this format"

    # The blob was fetched by its FULL key, folder included.
    mock_container.get_blob_client.assert_called_with("docs/policy.pdf")

    # THE FILE MUST SURVIVE THE BREAK. This asserted the opposite, and the
    # assertion is what made the bug look tested: `compile_stages` reads one
    # row, `break`s, and converts AFTER the loop. A break closes the generator,
    # so cleaning up in a `finally` deleted the download microseconds before
    # the converter was handed its path — every .docx in a real container came
    # back "listed by discovery and is now gone".
    assert os.path.exists(row["path"]), "the caller converts after break; the file must outlive it"


@patch("azure.storage.blob.BlobServiceClient")
def test_azure_blob_read_matches_the_callers_pattern(mock_blob_service_cls):
    """Read, break, THEN convert — the shape graph/compile_stages.py uses.

    Written because testing the convenient shape (convert inside the loop) is
    what let two bugs through: the temp file was reaped on generator close, and
    binary payloads were decoded with an encoding fallback. Both passed a test
    that never broke out of the loop.
    """
    mock_service = MagicMock()
    mock_container = MagicMock()
    mock_blob_client = MagicMock()
    mock_blob_client.download_blob.return_value.readall.return_value = b"%PDF-1.4 binary\x00\x80bytes"
    mock_blob_client.get_blob_properties.return_value.size = 24
    mock_container.get_blob_client.return_value = mock_blob_client
    mock_service.get_container_client.return_value = mock_container
    mock_blob_service_cls.return_value = mock_service

    conn = AzureBlobConnector()
    cfg = {"auth_method": "account_key", "account_name": "a", "account_key": "k",
           "container": "c"}

    path = ""
    for row in conn.read(cfg, {"object_name": "policy.pdf", "schema_name": "docs"}):
        path = row["path"]
        # NO ENCODING FALLBACK. cp1252 maps almost every byte, so decoding a
        # PDF "succeeds" and returns its container syntax as prose — three
        # policy PDFs reached the bundle as `%PDF-1.4 %...ReportLab...`, with a
        # character count that was really the file's byte count.
        assert row["text"] == "", "binary payloads must not be decoded to text"
        assert row["chars"] == 0
        break

    assert os.path.exists(path), "must outlive the generator being closed"

    # ...and the NEXT read reaps it, so at most one download sits on disk.
    for _ in conn.read(cfg, {"object_name": "other.pdf", "schema_name": "docs"}):
        break
    assert not os.path.exists(path)


@patch("azure.storage.blob.BlobServiceClient")
def test_azure_blob_read_decodes_genuinely_textual_formats(mock_blob_service_cls):
    """A .txt IS text, and must arrive as text even with no converter present."""
    mock_service = MagicMock()
    mock_container = MagicMock()
    mock_blob_client = MagicMock()
    mock_blob_client.download_blob.return_value.readall.return_value = "policy: 21 days".encode()
    mock_blob_client.get_blob_properties.return_value.size = 15
    mock_container.get_blob_client.return_value = mock_blob_client
    mock_service.get_container_client.return_value = mock_container
    mock_blob_service_cls.return_value = mock_service

    conn = AzureBlobConnector()
    rows = list(conn.read(
        {"auth_method": "account_key", "account_name": "a", "account_key": "k", "container": "c"},
        {"object_name": "leave.txt", "schema_name": "(root)"},
    ))
    assert rows[0]["text"] == "policy: 21 days"
    assert rows[0]["extraction"] == "utf-8"
    assert not rows[0]["error"]


@patch("azure.storage.blob.BlobServiceClient")
def test_azure_blob_read_without_an_object_says_so(mock_blob_service_cls):
    """A read with no object name is a caller error, not an empty corpus.

    Yielding nothing here would be indistinguishable from "the file is empty",
    which is the failure mode this connector already had: `read()` treated
    `object_name` as a PREFIX and streamed the whole container for any single
    request, so nothing ever reported that the wrong question had been asked.
    """
    mock_service = MagicMock()
    mock_service.get_container_client.return_value = MagicMock()
    mock_blob_service_cls.return_value = mock_service

    conn = AzureBlobConnector()
    rows = list(
        AzureBlobConnector.read(
            conn,
            {"auth_method": "account_key", "account_name": "a", "account_key": "k",
             "container": "c"},
            spec={},
        )
    )
    assert len(rows) == 1
    assert rows[0]["error"]
    assert rows[0]["path"] == ""
