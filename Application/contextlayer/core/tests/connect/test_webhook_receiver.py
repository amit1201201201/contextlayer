"""Tests for Webhook Receiver and Signature Verification."""

from __future__ import annotations

import hashlib
import hmac
import time
import uuid

import pytest

from app.connect.webhook import (
    WebhookConnector,
    normalize_webhook_payload,
    verify_webhook_signature,
)


def test_webhook_connector_capabilities_and_auth():
    conn = WebhookConnector()
    caps = conn.capabilities()
    assert caps.change_feed is True
    assert caps.capture_tier == "T3"
    assert caps.deletes_detectable is True

    methods = [m.key for m in conn.auth_methods()]
    assert "hmac_sha256" in methods
    assert "bearer_token" in methods
    assert "none" in methods


def test_webhook_verify_hex_hmac_sha256():
    secret = "super-secret-webhook-key-2026"
    body = b'{"event": "customer.created", "customer_id": 42}'

    # Valid hex HMAC
    computed_sig = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    valid, detail = verify_webhook_signature(body, computed_sig, secret)
    assert valid is True
    assert "verified" in detail

    # GitHub-style "sha256=" prefix
    gh_sig = f"sha256={computed_sig}"
    valid, detail = verify_webhook_signature(body, gh_sig, secret)
    assert valid is True

    # Bad signature
    valid, detail = verify_webhook_signature(body, "bad-signature-hex", secret)
    assert valid is False
    assert "mismatch" in detail


def test_webhook_verify_stripe_standard_webhooks_format():
    secret = "whsec_test_secret_abc123"
    body = b'{"type": "invoice.paid", "amount": 9900}'
    now_ts = int(time.time())

    # Valid signature
    signed_payload = f"{now_ts}.".encode() + body
    computed_v1 = hmac.new(secret.encode(), signed_payload, hashlib.sha256).hexdigest()
    header_val = f"t={now_ts},v1={computed_v1}"

    valid, detail = verify_webhook_signature(body, header_val, secret, signature_format="stripe")
    assert valid is True

    # Expired timestamp (replay attack simulation, e.g. 600s old)
    old_ts = now_ts - 600
    old_signed_payload = f"{old_ts}.".encode() + body
    old_v1 = hmac.new(secret.encode(), old_signed_payload, hashlib.sha256).hexdigest()
    old_header = f"t={old_ts},v1={old_v1}"

    valid, detail = verify_webhook_signature(body, old_header, secret, max_drift_seconds=300)
    assert valid is False
    assert "drift exceeds" in detail


def test_normalize_webhook_payload_to_change_event():
    conn_id = uuid.uuid4()
    payload = {
        "action": "created",
        "repository": {"name": "core-backend", "full_name": "org/core-backend"},
        "data": {"id": 100, "status": "active"},
    }

    event = normalize_webhook_payload(payload, conn_id)
    assert event.connection_id == conn_id
    assert event.entity == "org/core-backend"
    assert event.op == "insert"
    assert event.kind == "row_change"
    assert event.capture_tier == "T3"
    assert event.idempotency_key() is not None
    assert len(event.idempotency_key()) > 20


def test_webhook_connector_test_method():
    conn = WebhookConnector()

    res_ok = conn.test({"auth_method": "hmac_sha256", "credentials": {"secret": "abc12345"}})
    assert res_ok.ok is True

    res_fail = conn.test({"auth_method": "hmac_sha256", "credentials": {"secret": ""}})
    assert res_fail.ok is False
