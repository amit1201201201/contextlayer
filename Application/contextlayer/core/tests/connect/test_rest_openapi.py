"""Tests for Generic REST & OpenAPI Connector."""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest

from app.connect.errors import AuthFailed, PermissionDenied, RateLimited, Unreachable
from app.connect.rest import RestConnector


SAMPLE_OPENAPI_SPEC = {
    "openapi": "3.0.0",
    "info": {"title": "Sample Store API", "version": "1.0.0"},
    "paths": {
        "/customers": {
            "get": {
                "operationId": "listCustomers",
                "summary": "List customers",
                "responses": {
                    "200": {
                        "description": "A list of customers",
                        "content": {
                            "application/json": {
                                "schema": {
                                    "type": "array",
                                    "items": {"$ref": "#/components/schemas/Customer"},
                                }
                            }
                        },
                    }
                },
            }
        },
        "/orders": {
            "get": {
                "operationId": "listOrders",
                "summary": "List orders",
                "responses": {
                    "200": {
                        "description": "A list of orders",
                        "content": {
                            "application/json": {
                                "schema": {
                                    "type": "object",
                                    "properties": {
                                        "items": {
                                            "type": "array",
                                            "items": {"$ref": "#/components/schemas/Order"},
                                        }
                                    },
                                }
                            }
                        },
                    }
                },
            }
        },
    },
    "components": {
        "schemas": {
            "Customer": {
                "type": "object",
                "properties": {
                    "id": {"type": "integer"},
                    "name": {"type": "string"},
                    "is_active": {"type": "boolean"},
                    "created_at": {"type": "string", "format": "date-time"},
                },
            },
            "Order": {
                "type": "object",
                "properties": {
                    "order_id": {"type": "string"},
                    "amount": {"type": "number"},
                    "metadata": {"type": "object"},
                },
            },
        }
    },
}


def test_rest_connector_capabilities_and_auth_methods():
    conn = RestConnector()
    caps = conn.capabilities()
    assert caps.incremental is True
    assert caps.capture_tier == "T4"
    assert caps.pushdown is True

    auth_keys = {m.key for m in conn.auth_methods()}
    assert "none" in auth_keys
    assert "api_key_header" in auth_keys
    assert "bearer_token" in auth_keys
    assert "basic" in auth_keys
    assert "oauth2_client_credentials" in auth_keys


def test_rest_connector_test_endpoint_success(monkeypatch: pytest.MonkeyPatch):
    conn = RestConnector()

    def mock_request(self, method, url, **kwargs):
        return httpx.Response(200, json={"status": "ok"}, request=httpx.Request("GET", url))

    monkeypatch.setattr(httpx.Client, "request", mock_request)

    res = conn.test({
        "base_url": "https://api.example.com/v1",
        "auth_method": "bearer_token",
        "credentials": {"token": "secret-token-123"},
    })
    assert res.ok is True
    assert "HTTP 200" in res.detail


def test_rest_connector_test_endpoint_auth_failed(monkeypatch: pytest.MonkeyPatch):
    conn = RestConnector()

    def mock_request(self, method, url, **kwargs):
        return httpx.Response(401, text="Unauthorized", request=httpx.Request("GET", url))

    monkeypatch.setattr(httpx.Client, "request", mock_request)

    res = conn.test({
        "base_url": "https://api.example.com/v1",
        "auth_method": "api_key_header",
        "credentials": {"api_key": "bad-key"},
    })
    assert res.ok is False
    assert "Authentication failed" in res.detail



def test_rest_connector_openapi_discovery():
    conn = RestConnector()
    discovered = conn.discover({
        "base_url": "https://api.example.com",
        "openapi_spec": SAMPLE_OPENAPI_SPEC,
    })

    names = {obj.object_name for obj in discovered}
    assert "listCustomers" in names
    assert "listOrders" in names

    cust_obj = next(o for o in discovered if o.object_name == "listCustomers")
    col_map = {c["name"]: c["type"] for c in cust_obj.columns}
    assert col_map["id"] == "integer"
    assert col_map["name"] == "text"
    assert col_map["is_active"] == "boolean"
    assert col_map["created_at"] == "timestamp"

    order_obj = next(o for o in discovered if o.object_name == "listOrders")
    order_col_map = {c["name"]: c["type"] for c in order_obj.columns}
    assert order_col_map["order_id"] == "text"
    assert order_col_map["amount"] == "numeric"
    assert order_col_map["metadata"] == "json"


def test_rest_connector_manual_endpoints_discovery():
    conn = RestConnector()
    discovered = conn.discover({
        "base_url": "https://api.example.com",
        "endpoints": [
            {"name": "users", "path": "/api/users"},
            {"name": "logs", "path": "/api/logs"},
        ],
    })

    names = [o.object_name for o in discovered]
    assert names == ["users", "logs"]


def test_rest_connector_read_page_number_pagination(monkeypatch: pytest.MonkeyPatch):
    conn = RestConnector()
    pages = {
        "1": {"items": [{"id": 1, "name": "Alice"}, {"id": 2, "name": "Bob"}]},
        "2": {"items": [{"id": 3, "name": "Charlie"}]},
    }

    def mock_request(self, method, url, **kwargs):
        params = kwargs.get("params", {})
        page = str(params.get("page", "1"))
        data = pages.get(page, {"items": []})
        return httpx.Response(200, json=data, request=httpx.Request("GET", url))

    monkeypatch.setattr(httpx.Client, "request", mock_request)

    rows = list(conn.read(
        config={"base_url": "https://api.example.com", "pagination_type": "page_number", "page_size": 2, "data_path": "items"},
        spec={"path": "/users"},
    ))

    assert len(rows) == 3
    assert rows[0]["name"] == "Alice"
    assert rows[1]["name"] == "Bob"
    assert rows[2]["name"] == "Charlie"


def test_rest_connector_read_cursor_pagination(monkeypatch: pytest.MonkeyPatch):
    conn = RestConnector()
    data_by_cursor = {
        "": {"data": [{"id": 101}], "next_cursor": "cur_2"},
        "cur_2": {"data": [{"id": 102}], "next_cursor": None},
    }

    def mock_request(self, method, url, **kwargs):
        params = kwargs.get("params", {})
        cursor = params.get("cursor", "")
        data = data_by_cursor.get(cursor, {"data": [], "next_cursor": None})
        return httpx.Response(200, json=data, request=httpx.Request("GET", url))

    monkeypatch.setattr(httpx.Client, "request", mock_request)

    rows = list(conn.read(
        config={
            "base_url": "https://api.example.com",
            "pagination_type": "cursor",
            "cursor_param": "cursor",
            "cursor_path": "next_cursor",
            "data_path": "data",
            "page_size": 1,
        },
        spec={"path": "/events"},
    ))

    assert len(rows) == 2
    assert rows[0]["id"] == 101
    assert rows[1]["id"] == 102
