"""An agent's API key is created only on request (Agent Control Panel -> API), never automatically.

Publishing, promoting and approving each used to create a key nobody ever saw, and the run API handed a new key to
the first caller of a version that had none -- which made that version open to anyone who knew the agent's id.
"""
from contextlib import asynccontextmanager
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi import HTTPException

from conftest import requires_agentcore_api, run_async

CORE = Path(__file__).resolve().parents[1] / "backend" / "base" / "agentcore"


def test_publishing_promoting_and_approving_create_no_key():
    for rel in ("api/publish.py", "api/approvals.py", "api/control_panel.py"):
        assert "generate_agent_api_key(" not in (CORE / rel).read_text(encoding="utf-8"), rel


@requires_agentcore_api
def test_a_version_without_a_key_is_refused_not_given_one(monkeypatch):
    from agentcore.api import endpoints

    class Rows:
        def first(self):
            return None          # this version has no key

    class Session:
        async def exec(self, _query):
            return Rows()

        def add(self, _row):
            raise AssertionError("no key may be created for a caller")

    @asynccontextmanager
    async def scope():
        yield Session()

    monkeypatch.setattr(endpoints, "session_scope", scope)
    with pytest.raises(HTTPException) as refused:
        run_async(endpoints._enforce_agent_api_key(None, uuid4(), endpoints.RunEnvironment.UAT, uuid4(), "v1"))
    assert refused.value.status_code == 401
    assert "no API key yet" in refused.value.detail
