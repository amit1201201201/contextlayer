"""CATALOGUE_SOURCE: legacy / dual / cp. DECO-09 / Gate DECO-G5.

    agentfabric/backend/.venv/Scripts/python -m pytest agentcore/tests -q

The catalogue is defined three times with different columns, so the seven-step
pattern applies to it exactly as to permissions: read both, serve the old one,
count, and only then switch.

WHAT THESE ASSERT

  * default is `legacy`, and in `legacy` the control-plane thunk is NEVER
    CALLED -- not merely that its result is discarded. Installing this release
    must cost nothing, and "we call it and throw the answer away" is not
    nothing when the catalogue page is behind it.
  * in `dual` the LEGACY list is what the caller receives, always, including
    when the two disagree. That is the entire safety property.
  * an ordering difference is not a difference. The two systems sort
    differently; if that counted, the gate could never open.
  * the control plane being down NEVER produces an error or an empty list --
    an empty model list makes every agent unrunnable, which is worse than a
    stale one.
"""

from __future__ import annotations

import asyncio

import pytest
from conftest import requires_agentcore

pytestmark = requires_agentcore


LEGACY = [
    {"id": "1", "display_name": "GPT-4o", "provider": "azure",
     "environment": "uat", "is_active": True},
    {"id": "2", "display_name": "Claude", "provider": "anthropic",
     "environment": "prod", "is_active": True},
]


def _run(coro):
    return asyncio.run(coro)


def _mode(monkeypatch, value: str | None):
    import agentcore.services.catalogue_source as cs
    if value is None:
        monkeypatch.delenv("CATALOGUE_SOURCE", raising=False)
    else:
        monkeypatch.setenv("CATALOGUE_SOURCE", value)
    cs.reset_catalogue_counters()
    return cs


def test_default_is_legacy(monkeypatch) -> None:
    cs = _mode(monkeypatch, None)
    assert cs.catalogue_source() == "legacy"


def test_an_unknown_value_falls_back_rather_than_raising(monkeypatch) -> None:
    """A typo in a flag must not take the catalogue page down."""
    cs = _mode(monkeypatch, "controlplane")   # not one of the three
    assert cs.catalogue_source() == "legacy"


def test_legacy_never_calls_the_control_plane(monkeypatch) -> None:
    """Not 'discards the answer' -- never calls it. The default must be free."""
    cs = _mode(monkeypatch, "legacy")
    called = []

    async def _legacy():
        return LEGACY

    async def _cp():
        called.append(1)
        return []

    assert _run(cs.resolve(_legacy, _cp)) == LEGACY
    assert not called, (
        "the control plane was contacted with CATALOGUE_SOURCE=legacy. "
        "Deploying this release must change nothing at all.")


def test_dual_serves_legacy_even_when_they_disagree(monkeypatch) -> None:
    """THE safety property. The user sees today's list, always."""
    cs = _mode(monkeypatch, "dual")

    async def _legacy():
        return LEGACY

    async def _cp():
        return [{"id": "9", "display_name": "Ghost", "provider": "x",
                 "environment": "uat", "is_active": True}]

    assert _run(cs.resolve(_legacy, _cp)) == LEGACY
    assert cs.catalogue_counters().get(cs.MISMATCH) == 1
    assert not cs.catalogue_counters().get(cs.AGREED)


def test_dual_counts_agreement(monkeypatch) -> None:
    cs = _mode(monkeypatch, "dual")

    async def _legacy():
        return LEGACY

    async def _cp():
        return list(LEGACY)

    assert _run(cs.resolve(_legacy, _cp)) == LEGACY
    assert cs.catalogue_counters().get(cs.AGREED) == 1
    assert not cs.catalogue_counters().get(cs.MISMATCH)


def test_ordering_is_not_a_difference(monkeypatch) -> None:
    """model-service orders by insertion, the control plane by display_name.

    If that counted as a mismatch the counter would never read zero and Gate
    G5 could never open.
    """
    cs = _mode(monkeypatch, "dual")

    async def _legacy():
        return LEGACY

    async def _cp():
        return list(reversed(LEGACY))

    _run(cs.resolve(_legacy, _cp))
    assert cs.catalogue_counters().get(cs.AGREED) == 1, cs.catalogue_counters()


def test_uuid_and_string_ids_compare_equal(monkeypatch) -> None:
    """One side returns UUID objects, the other strings. Without str() every
    row would differ and the gate could never open."""
    import uuid as _uuid
    cs = _mode(monkeypatch, "dual")
    u = _uuid.uuid4()

    a = [{"id": str(u), "display_name": "M", "provider": "p",
          "environment": "uat", "is_active": True}]
    b = [{"id": u, "display_name": "M", "provider": "p",
          "environment": "uat", "is_active": True}]
    assert cs.comparable(a) == cs.comparable(b)


def test_cp_mode_serves_the_control_plane(monkeypatch) -> None:
    cs = _mode(monkeypatch, "cp")
    cp_rows = [{"id": "9", "display_name": "New", "provider": "x",
                "environment": "uat", "is_active": True}]

    async def _legacy():
        return LEGACY

    async def _cp():
        return cp_rows

    assert _run(cs.resolve(_legacy, _cp)) == cp_rows


@pytest.mark.parametrize("mode", ["dual", "cp"])
def test_an_outage_never_errors_and_never_empties_the_list(monkeypatch, mode) -> None:
    """An empty dropdown makes every agent unrunnable. Worse than stale."""
    cs = _mode(monkeypatch, mode)

    async def _legacy():
        return LEGACY

    async def _cp():
        msg = "connection refused"
        raise ConnectionError(msg)

    assert _run(cs.resolve(_legacy, _cp)) == LEGACY
    assert cs.catalogue_counters().get(cs.UNAVAILABLE) == 1


def test_the_switch_is_at_the_only_chokepoint() -> None:
    """Six call sites route through fetch_registry_models_async.

    Switching at the ENDPOINT would leave api/orchestrator.py's five reads on
    the old source -- the same mistake the spec makes about the permission
    resolvers. This asserts the flag is consulted in the shared function.
    """
    from conftest import code_of
    from pathlib import Path

    # Anchored to THIS file, not to the working directory. A CWD-relative
    # path passes or fails depending on where pytest was invoked from, which
    # is how this one survived the move into Core-Platform looking green.
    src = code_of(Path(__file__).resolve().parents[1]
                  / "backend" / "base" / "agentcore" / "services"
                  / "model_service_client.py")
    assert "catalogue_source" in src, (
        "fetch_registry_models_async does not consult CATALOGUE_SOURCE, so the "
        "flag switches nothing")
    switch = src.index("_resolve_catalogue")
    legacy_impl = src.index("_fetch_registry_models_from_model_service")
    assert switch != legacy_impl
