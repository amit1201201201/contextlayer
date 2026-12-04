"""Create a person once, in both products. DECO-04 / Gate DECO-G2.

    agentfabric/backend/.venv/Scripts/python -m pytest agentcore/tests -q

The properties, in order of how badly getting them wrong would go:

  1. Default OFF makes no network call at all. Every deployment runs this.
  2. A control-plane failure NEVER raises. The user already exists in
     AgentCore; undoing them, or 500-ing a request that succeeded, would be an
     availability regression in a live product.
  3. The person is keyed on the IMMUTABLE Entra oid where one exists. Keying on
     email merges a leaver with whoever inherits their mailbox.
  4. A user with no org_id is skipped and COUNTED -- a rising count means the
     backfill has not run, which is information, not noise.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest

from conftest import code_of, requires_agentcore

USERS_PY = (Path(__file__).resolve().parents[1] / "backend" / "base" /
            "agentcore" / "api" / "users.py")

ORG = uuid4()
PERSON = uuid4()


def _user(**kw):
    base = dict(org_id=ORG, email="priya@pwc.com", display_name="Priya",
                entra_object_id="oid-priya-immutable")
    base.update(kw)
    return SimpleNamespace(**base)


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    from agentcore.services.auth import user_sync as u
    u.reset_user_sync_counters()
    monkeypatch.delenv("USERS_CREATE_VIA_CONTROL_PLANE", raising=False)
    yield
    u.reset_user_sync_counters()


@requires_agentcore
def test_default_off_calls_nobody(monkeypatch):
    """Property 1."""
    from agentcore.services.auth import user_sync as u

    async def _boom(*a, **k):
        raise AssertionError("the control plane must not be called when off")

    monkeypatch.setattr(u, "create_identity", _boom)
    assert asyncio.run(u.sync_new_user(_user())) is None
    assert u.user_sync_counters() == {}, u.user_sync_counters()


@requires_agentcore
def test_on_it_creates_and_returns_the_person_id(monkeypatch):
    from agentcore.services.auth import user_sync as u
    monkeypatch.setenv("USERS_CREATE_VIA_CONTROL_PLANE", "true")

    seen = {}

    async def _create(org_id, *, email, display_name, subject):
        seen.update(org_id=org_id, email=email, subject=subject)
        return PERSON

    monkeypatch.setattr(u, "create_identity", _create)
    assert asyncio.run(u.sync_new_user(_user())) == PERSON
    assert seen["org_id"] == ORG and seen["email"] == "priya@pwc.com"
    assert u.user_sync_counters().get(u.SYNCED) == 1


@requires_agentcore
def test_it_keys_on_the_immutable_oid_not_the_email(monkeypatch):
    """Property 3. Decision 010's whole point, at the write site."""
    from agentcore.services.auth import user_sync as u
    monkeypatch.setenv("USERS_CREATE_VIA_CONTROL_PLANE", "true")

    seen = {}

    async def _create(org_id, *, email, display_name, subject):
        seen["subject"] = subject
        return PERSON

    monkeypatch.setattr(u, "create_identity", _create)
    asyncio.run(u.sync_new_user(_user()))
    assert seen["subject"] == "oid-priya-immutable", (
        "the person was keyed on something other than the Entra oid. An email "
        "is reassignable, so a recycled mailbox merges two different humans.")


@requires_agentcore
def test_a_local_account_gets_a_distinguishable_subject(monkeypatch):
    """No oid: the fallback must not be able to collide with a real one."""
    from agentcore.services.auth import user_sync as u
    monkeypatch.setenv("USERS_CREATE_VIA_CONTROL_PLANE", "true")

    # ASSERT OUTSIDE THE MOCK. A first draft asserted inside it -- and
    # sync_new_user's broad `except Exception` (which exists so a failure never
    # undoes a committed user) swallowed the AssertionError and reported it as
    # a sync failure. The test failed for the right reason with the wrong
    # message, and the real defect was elsewhere: the subject rule lived inside
    # the HTTP call, so mocking the transport skipped it entirely.
    seen = {}

    async def _create(org_id, *, email, display_name, subject):
        seen["subject"] = subject
        return PERSON

    monkeypatch.setattr(u, "create_identity", _create)
    assert asyncio.run(u.sync_new_user(_user(entra_object_id=None))) == PERSON
    assert seen["subject"] == "agentcore:priya@pwc.com", seen


@requires_agentcore
def test_a_failure_never_raises_and_is_counted(monkeypatch):
    """PROPERTY 2 -- the one that matters most.

    The user has already been committed. Raising here would 500 a request that
    succeeded, and the caller would reasonably retry and create a duplicate.
    """
    from agentcore.services.auth import user_sync as u
    monkeypatch.setenv("USERS_CREATE_VIA_CONTROL_PLANE", "true")

    async def _boom(*a, **k):
        raise ConnectionError("control plane is down")

    monkeypatch.setattr(u, "create_identity", _boom)
    assert asyncio.run(u.sync_new_user(_user())) is None, "it must not raise"
    assert u.user_sync_counters().get(u.FAILED) == 1


@requires_agentcore
def test_no_org_is_skipped_and_counted(monkeypatch):
    """Property 4. A rising SKIPPED means the backfill has not run."""
    from agentcore.services.auth import user_sync as u
    monkeypatch.setenv("USERS_CREATE_VIA_CONTROL_PLANE", "true")

    async def _boom(*a, **k):
        raise AssertionError("must not call with no org_id")

    monkeypatch.setattr(u, "create_identity", _boom)
    assert asyncio.run(u.sync_new_user(_user(org_id=None))) is None
    assert u.user_sync_counters().get(u.SKIPPED) == 1


def test_the_endpoint_syncs_AFTER_it_commits() -> None:
    """The ordering IS the availability guarantee.

    Source-level because agentcore.api.users does not import in this venv
    (fastapi/fastapi-pagination). Inside the transaction, a control-plane
    outage would roll back the user and make onboarding impossible whenever
    the control plane is down.
    """
    src = code_of(USERS_PY)
    fn = src[src.index("async def add_user"):]
    fn = fn[:fn.index("\nasync def ", 1)] if "\nasync def " in fn[1:] else fn

    assert "sync_new_user(" in fn, (
        "add_user does not call the dual-write; USERS_CREATE_VIA_CONTROL_PLANE "
        "would be inert")
    # The sync must come after a commit, not before one.
    assert fn.index("session.commit") < fn.index("sync_new_user("), (
        "the control plane is told BEFORE AgentCore commits. A failure would "
        "then roll back a user who should exist, and an outage would stop "
        "onboarding entirely.")
