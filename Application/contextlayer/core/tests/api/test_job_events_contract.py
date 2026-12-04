"""`GET /jobs/{id}/events` must keep saying what state the job is in.

The response is `{"events": [...], "job": {...}}`, and **`job.state` is the only
place the terminal state appears**. The event objects carry
`at / kind / level / message / payload / phase / seq` — no state at all.

`scripts/walk_product_lifecycle.py` read `state` from the top level, got `""`
every time, and therefore never satisfied its own
`if state in ("completed", "succeeded", "failed", "blocked", "cancelled"): break`.
A build that finished in 3m20s was still being polled at 14m, printing
`?/BUILD` every five seconds, until BUILD_TIMEOUT — at which point the walk
failed its check with an empty state and blamed the build.

Nothing was wrong with the build, the endpoint, or the job. The two sides simply
disagreed about where one key lived, and neither is wrong in isolation. That is
the third instance of this shape in this subsystem (see
`test_decision_surface_vocabulary.py` for the other two), which is why the
agreement is asserted rather than assumed.

Source-level, so it runs without a database or a live server: the point is to
catch a serialiser change that moves `state` out from under `job`, and a
consumer that stops looking for it there.
"""
from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
WALK = (ROOT / "scripts" / "walk_product_lifecycle.py").read_text(encoding="utf-8")


def _events_route_source() -> str:
    """The handler for `/jobs/{job_id}/events`, wherever it lives."""
    for path in (ROOT / "app").rglob("*.py"):
        src = path.read_text(encoding="utf-8")
        m = re.search(r'@router\.get\(\s*"[^"]*jobs/\{job_id\}/events"', src)
        if not m:
            continue
        nxt = src.find("\n@router", m.end())
        return src[m.start() : nxt if nxt != -1 else len(src)]
    raise AssertionError("no handler found for /jobs/{job_id}/events")


def test_the_endpoint_returns_a_job_object_carrying_state() -> None:
    body = _events_route_source()
    assert '"job"' in body, (
        "the events response no longer carries a `job` object; every poller "
        "that reads job.state to decide when a build has finished will spin "
        "until its timeout"
    )
    assert re.search(r'"state"', body), (
        "the events response no longer reports the job's state anywhere, so a "
        "poller cannot tell a finished job from a running one"
    )


def test_the_walk_reads_state_from_the_job_object() -> None:
    """The consumer half. Reading it top-level yields "" and never terminates."""
    assert 'job.get("state")' in WALK, (
        "walk_product_lifecycle.py stopped reading the state from the `job` "
        "object. Top-level `state` is absent from this payload, so the poll "
        "loop would run to BUILD_TIMEOUT on every successful build."
    )


def test_the_walk_still_treats_those_states_as_terminal() -> None:
    """A correct read is useless if the terminal set stops matching."""
    m = re.search(r'if state in \(([^)]*)\)', WALK)
    assert m, "the poll loop's terminal-state check is gone"
    terminal = set(re.findall(r'"(\w+)"', m.group(1)))
    assert {"completed", "failed", "blocked"} <= terminal, terminal
