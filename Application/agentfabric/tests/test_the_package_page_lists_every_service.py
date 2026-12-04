"""The Agent Fabric Packages page lists every Agent Fabric service, not only the ones that write rows here.

region-gateway (and any sidecar not sharing this database) reports only to the control plane; the page reads those
reports through it. A service with its own rows here keeps them, and the control plane being down hides nothing else.
"""
import asyncio
from types import SimpleNamespace as NS

from agentcore.api import packages as api

REPORTED = [
    {"name": "fastapi", "service_name": "region-gateway", "version": "0.115.0", "version_spec": ">=0.110",
     "package_type": "managed", "source": None, "required_by": None, "required_by_details": None,
     "snapshot_id": None, "reported_at": "2026-10-28T13:22:01.5+05:30"},
    {"name": "starlette", "service_name": "region-gateway", "version": "0.41.0", "version_spec": None,
     "package_type": "transitive", "source": None, "required_by": ["fastapi"],
     "required_by_details": [{"name": "fastapi", "version": "0.115.0"}], "snapshot_id": None,
     "reported_at": "2026-10-28T13:22:01.5+05:30"},
    {"name": "httpx", "service_name": "backend", "version": "0.28.0", "version_spec": None,
     "package_type": "managed", "source": None, "required_by": None, "required_by_details": None,
     "snapshot_id": None, "reported_at": "2026-10-28T13:22:01.5+05:30"},
]


class _Session:
    async def exec(self, _query):
        return NS(all=lambda: ["backend"])  # the services with rows of their own here


def _client(answer):
    class Client:
        def __init__(self, **_kw):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_a):
            return False

        async def get(self, url, params, headers):
            assert url.endswith("/platform/v1/packages/reported") and params == {"app": "agentcore"}
            assert headers == {"X-Service-Key": "k"}
            if isinstance(answer, Exception):
                raise answer
            return NS(raise_for_status=lambda: None, json=lambda: answer)
    return Client


def _run(monkeypatch, answer, env=True):
    monkeypatch.setattr(api.httpx, "AsyncClient", _client(answer))
    for var in ("PLATFORM_BASE_URL", "AGENTCORE_PLATFORM_BASE_URL", "PLATFORM_SERVICE_KEY",
                "AGENTCORE_PLATFORM_SERVICE_KEY"):
        monkeypatch.delenv(var, raising=False)
    if env:
        monkeypatch.setenv("PLATFORM_BASE_URL", "http://cp/")
        monkeypatch.setenv("PLATFORM_SERVICE_KEY", "k")
    return asyncio.run(api._reported_elsewhere(_Session()))


def test_a_service_known_only_to_the_control_plane_is_listed(monkeypatch):
    rows = _run(monkeypatch, REPORTED)
    assert {(r.service_name, r.name) for r in rows} == {("region-gateway", "fastapi"), ("region-gateway", "starlette")}
    assert all(r.end_date == api.ACTIVE_END_DATE for r in rows)
    assert [r.name for r in api._pick(rows, "transitive", "region-gateway")] == ["starlette"]
    assert api._pick(rows, "managed", "backend") == []


def test_the_control_plane_being_down_hides_nothing_else(monkeypatch):
    assert _run(monkeypatch, ConnectionError("down")) == []


def test_without_a_control_plane_configured_nothing_is_asked(monkeypatch):
    assert _run(monkeypatch, AssertionError("must not be called"), env=False) == []
