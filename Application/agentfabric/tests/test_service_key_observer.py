"""The service key observes before it is scoped. DECO-10 / Gate DECO-G4.

    agentfabric/backend/.venv/Scripts/python -m pytest agentcore/tests -q

`backend_service_api_key` resolves to User(role="root", is_superuser=True) and
sits on the GENERIC get_current_user dependency, so it reaches every module
using it -- roughly 40. Scoping it cannot be guessed: too little breaks a
release path exercised only at release cadence, too much fixes nothing.

So this gate OBSERVES first, and these tests assert the two things that make
the observation trustworthy: it changes no behaviour, and it records something
that can actually close into a set.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from conftest import code_of, requires_agentcore
from pathlib import Path

UTILS_PY = (Path(__file__).resolve().parents[1] / "backend" / "base" /
            "agentcore" / "services" / "auth" / "utils.py")


def _request(method: str, template: str | None):
    route = SimpleNamespace(path=template) if template else None
    return SimpleNamespace(method=method, scope={"route": route})


@pytest.fixture(autouse=True)
def _clean():
    from agentcore.services.auth import service_key_observer as o
    o.reset_service_key_observations()
    yield
    o.reset_service_key_observations()


@requires_agentcore
def test_it_records_the_template_not_the_concrete_path():
    """A raw path carries ids: the set would never close and could leak them."""
    from agentcore.services.auth import service_key_observer as o

    o.record_service_key_use(_request("GET", "/api/v1/agents/{agent_id}"))
    o.record_service_key_use(_request("GET", "/api/v1/agents/{agent_id}"))
    obs = o.service_key_observations()

    assert obs == {"GET /api/v1/agents/{agent_id}": 2}, obs
    # The PLACEHOLDER must survive, which is the property that makes the set
    # closeable. (A "no digits" assertion would be wrong -- /api/v1/ has one.)
    assert "{agent_id}" in next(iter(obs)), (
        f"the path parameter was resolved to a concrete value, so the "
        f"observed set can never close: {obs}")


@requires_agentcore
def test_distinct_routes_are_distinct_entries():
    from agentcore.services.auth import service_key_observer as o

    o.record_service_key_use(_request("GET", "/a"))
    o.record_service_key_use(_request("POST", "/a"))
    o.record_service_key_use(_request("GET", "/b"))
    assert set(o.service_key_observations()) == {"GET /a", "POST /a", "GET /b"}


@requires_agentcore
def test_an_unrouted_request_is_recorded_rather_than_dropped():
    """Silence would read as 'the key was not used here'."""
    from agentcore.services.auth import service_key_observer as o

    o.record_service_key_use(_request("GET", None))
    assert "GET <unrouted>" in o.service_key_observations()


@requires_agentcore
def test_observation_never_raises():
    """It sits inside an auth path on a live product."""
    from agentcore.services.auth import service_key_observer as o

    o.record_service_key_use(object())          # no .method, no .scope
    o.record_service_key_use(None)
    assert o.service_key_observations() == {}   # nothing recorded, nothing raised


@requires_agentcore
def test_the_bound_is_announced_rather_than_silent():
    """A cap that quietly stops counting would make the set look closed."""
    from agentcore.services.auth import service_key_observer as o

    for i in range(o.MAX_TRACKED + 5):
        o.record_service_key_use(_request("GET", f"/r{i}"))
    obs = o.service_key_observations()
    assert len(obs) == o.MAX_TRACKED, len(obs)
    # ...and an already-tracked route still counts after the bound is hit.
    o.record_service_key_use(_request("GET", "/r0"))
    assert o.service_key_observations()["GET /r0"] == 2


def test_observation_still_happens_now_that_the_key_is_scoped() -> None:
    """THIS USED TO ASSERT THE OPPOSITE, and was right to.

    While the gate was in shadow it asserted a pure no-op: the observation had
    to be followed IMMEDIATELY by `return service_user`, so that observing could
    not quietly become enforcing. Gate G4 has since closed --
    `service_key_scope.is_in_scope` now stands between the two and refuses
    anything outside the region-gateway's surface -- so that assertion would now
    fail against exactly the change it was written to gate.

    What survives is the half that still means something: the key is STILL
    observed, and observed BEFORE the scope decision, so a refusal is counted
    rather than invisible. What the key is DENIED is now the interesting signal,
    and it would be lost if the recording moved below the check.

    See test_service_key_scope.py for the assertions on the refusal itself.
    """
    src = code_of(UTILS_PY)
    assert "record_service_key_use(request)" in src, (
        "the service key is no longer observed")
    i = src.index("record_service_key_use(request)")
    assert "is_in_scope" in src[i:], (
        "the scope check no longer follows the observation -- either it is "
        "gone, or a denied request is no longer being counted")
