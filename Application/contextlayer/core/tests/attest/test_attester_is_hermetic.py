"""The attester is hermetic: **no network, no LLM** — asserted, not asked for.

This is the component that decides whether a number may be shown. If it could
call out, three things become possible and none of them are detectable
afterwards: it could be slowed by an unrelated outage, it could leak the value
it is judging, and it could be persuaded by a model to approve a query the model
itself wrote.

So the property is enforced by making the calls *fail* during the test rather
than by reviewing imports. A reviewer can miss a transitive import; a socket
that raises cannot be missed.
"""
from __future__ import annotations

import socket
import sys

import pytest

from app.attest import attester
from app.attest.attester import attest

SANCTIONED = "SELECT count(*) AS n FROM employees WHERE status = @status"
RECEIPT = {"job_id": "j1", "executed_sql": SANCTIONED, "result": [[214]], "readback": "engine"}


@pytest.fixture
def no_network(monkeypatch):
    """Make any outbound socket raise for the duration of the test."""

    def _blocked(*a, **kw):
        raise AssertionError(
            "the attester attempted a network call. It is the only thing between "
            "a governed answer and a plausible fabrication, and it must be able "
            "to reach nothing."
        )

    monkeypatch.setattr(socket, "socket", _blocked)
    monkeypatch.setattr(socket, "create_connection", _blocked)
    return True


def test_attest_makes_no_network_calls(no_network) -> None:
    v = attest(sanctioned_sql=SANCTIONED, receipt=RECEIPT, claimed_value=214)
    assert v.ok, v.reason


def test_attest_makes_no_network_calls_on_the_failure_path(no_network) -> None:
    """The failure path matters more: that is where a "let me check" would go."""
    v = attest(
        sanctioned_sql=SANCTIONED,
        receipt={**RECEIPT, "executed_sql": "SELECT 1"},
        claimed_value=214,
    )
    assert not v.ok


def test_no_model_client_is_reachable_from_the_attester() -> None:
    """No provider SDK on the import graph of the judging path."""
    import importlib

    mod = importlib.reload(attester)
    reachable = set()
    for name, value in vars(mod).items():
        module = getattr(value, "__module__", "") or ""
        reachable.add(module.split(".")[0])

    forbidden = {"openai", "anthropic", "google", "httpx", "requests", "urllib3", "aiohttp"}
    offenders = reachable & forbidden
    assert not offenders, (
        f"the attester can reach a model or HTTP client: {offenders}. A judge "
        "that can ask a model whether a model's query is acceptable is not a judge."
    )


def test_attester_module_imports_nothing_from_the_database_layer() -> None:
    """Pure functions over a receipt.

    Keeping the judgement free of I/O is what lets it run in the sandbox unit
    with no platform credentials at all.
    """
    src = (
        __import__("pathlib").Path(attester.__file__).read_text(encoding="utf-8")
    )
    for forbidden in ("from ..db", "import psycopg", "sqlalchemy", "requests", "httpx"):
        assert forbidden not in src, (
            f"attester.py references {forbidden!r}; it must be pure functions "
            "over a receipt so it can run credential-less in the sandbox."
        )


def test_attest_is_deterministic() -> None:
    """Same inputs, same verdict, every time.

    A judge with a nondeterministic verdict cannot be appealed, because the
    appeal might get a different answer than the original.
    """
    verdicts = [
        attest(sanctioned_sql=SANCTIONED, receipt=RECEIPT, claimed_value=214)
        for _ in range(25)
    ]
    assert all(v.ok for v in verdicts)
    assert len({v.reason for v in verdicts}) == 1


def test_attest_completes_well_within_budget() -> None:
    """50 ms for a 100-line computation. Measured, not assumed.

    The attester runs on every displayed number, so its cost is a per-answer
    cost — and at scale a slow judge becomes an argument for switching it off.
    """
    import time

    long_sql = "SELECT a\n" + "\n".join(
        f"LEFT JOIN t{i} ON t{i}.id = a.id AND t{i}.k = @p{i}" for i in range(100)
    )
    receipt = {"job_id": "j", "executed_sql": long_sql, "result": [[1]]}

    started = time.perf_counter()
    for _ in range(20):
        attest(sanctioned_sql=long_sql, receipt=receipt, claimed_value=1)
    per_call_ms = (time.perf_counter() - started) * 1000 / 20

    assert per_call_ms < 50, f"attestation took {per_call_ms:.1f}ms per call, budget is 50ms"
