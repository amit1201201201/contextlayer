"""Unit, mock, and edge-case tests for Amazon S3 and MinIO connector."""

from __future__ import annotations

import boto3
import pytest
from moto import mock_aws

from app.connect.objectstore import ObjectStoreConnector


def test_s3_capabilities_and_auth_methods():
    conn = ObjectStoreConnector()
    caps = conn.capabilities()
    assert caps.incremental is True
    assert caps.capture_tier == "T5"

    methods = conn.auth_methods()
    keys = [m.key for m in methods]
    assert "access_key" in keys
    assert "iam_role" in keys
    assert "anonymous" in keys


@mock_aws
def test_s3_test_and_discovery():
    s3 = boto3.client("s3", region_name="us-east-1")
    bucket = "helix-test-bucket"
    s3.create_bucket(Bucket=bucket)

    # Put sample objects
    s3.put_object(Bucket=bucket, Key="inbound/reports/q1.csv", Body=b"id,val\n1,100")
    s3.put_object(Bucket=bucket, Key="inbound/reports/q2.xlsx", Body=b"PK...")
    s3.put_object(Bucket=bucket, Key="inbound/archive/old.txt", Body=b"legacy data")

    conn = ObjectStoreConnector()
    config = {
        "bucket": bucket,
        "region": "us-east-1",
        "access_key_id": "test",
        "secret_access_key": "test",
    }

    test_res = conn.test(config)
    assert test_res.ok is True
    assert "Connected to 'helix-test-bucket'" in test_res.detail

    discovered = conn.discover(config)
    assert len(discovered) >= 2
    folders = {d.object_name for d in discovered}
    assert "inbound/reports" in folders
    assert "inbound/archive" in folders

    # Check columns/file metadata
    reports_obj = next(d for d in discovered if d.object_name == "inbound/reports")
    file_names = [c["name"] for c in reports_obj.columns]
    assert "q1.csv" in file_names
    assert "q2.xlsx" in file_names


@mock_aws
def test_s3_read_streaming():
    s3 = boto3.client("s3", region_name="us-east-1")
    bucket = "helix-stream-bucket"
    s3.create_bucket(Bucket=bucket)
    s3.put_object(Bucket=bucket, Key="data/doc1.txt", Body=b"Hello Context Helix")

    conn = ObjectStoreConnector()
    config = {"bucket": bucket, "region": "us-east-1", "access_key_id": "test", "secret_access_key": "test"}

    rows = list(conn.read(config, spec={"prefix": "data/"}))
    assert len(rows) == 1
    assert rows[0]["key"] == "data/doc1.txt"
    assert rows[0]["content"] == b"Hello Context Helix"


@mock_aws
def test_s3_profile_method():
    s3 = boto3.client("s3", region_name="us-east-1")
    bucket = "helix-profile-bucket"
    s3.create_bucket(Bucket=bucket)
    s3.put_object(Bucket=bucket, Key="logs/app.log", Body=b"log entry")

    conn = ObjectStoreConnector()
    config = {"bucket": bucket, "region": "us-east-1", "access_key_id": "test", "secret_access_key": "test"}

    prof = conn.profile(config, objects=["logs"])
    assert len(prof) == 1
    assert prof[0].row_count == 1
