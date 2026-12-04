"""A compile must narrate while it runs, not after it.

**What shipped.** A real run wrote 29 events and the screen showed one.

Three independent defects, each of which alone was enough:

1. `_emit` wrote events inside the run's single transaction and never
   committed, so `/jobs/{id}/stream` — reading on a *different* connection —
   could not see any of them until the run finished and committed the lot.
   The proof was in the rows: all 28 events of that run carried
   `occurred_at = 19:26:45.190914`, identical to the microsecond, because
   `now()` returns transaction-start time.

2. `sse_stream` was a snapshot with a stream's content type. It yielded the
   events that existed at that instant and returned. The client — which is
   correct, and resumes properly — reconnected with `Last-Event-ID: 1`,
   received nothing new, and went round again: fourteen reconnects in the
   access log, every one `?last_event_id=1`.

3. The banner was `blocked ? paused : complete` over a five-state field, so
   `queued`, `running` and `failed` all rendered a green tick reading
   *"Compile complete."*. The detached POST returns `state: "running"`, which
   is why success was announced about two seconds after the click, every time.

Together they produced the worst available shape: a run that had not started
reported as finished, with no way to tell that from one that had.
"""

from __future__ import annotations

import inspect

import pytest

from app.autopilot import runner

#: Structural: these assert the shape of the transport, which is what failed.
#: A behavioural test would need a live run and a second connection, and would
#: still not catch the frontend half.
pytestmark = pytest.mark.conformance

EMIT = inspect.getsource(runner._emit)
STREAM = inspect.getsource(runner.sse_stream)


# --------------------------------------------------------------------------- #
#  1 · events are visible while the run is still going
# --------------------------------------------------------------------------- #
def test_emit_commits_so_another_connection_can_read_the_event():
    assert "scoped.session.commit()" in EMIT, (
        "an event held in the run's transaction is invisible to the stream, "
        "which reads on a different connection"
    )


def test_emit_renews_tenant_context_after_committing():
    """`app.org_id` is transaction-local. Committing without renewing makes the
    NEXT statement fail with 'tenant context not set' — after the event has
    already been written, so the failure lands nowhere near its cause."""
    commit = EMIT.index("scoped.session.commit()")
    renew = EMIT.index("scoped.renew_context()")
    assert renew > commit


def test_occurred_at_is_wall_clock_not_transaction_time():
    """`now()` is constant for a whole transaction. With one transaction per
    run, 28 events shared one timestamp and the narration could not show that
    EXTRACT took forty seconds."""
    insert = EMIT[EMIT.index("INSERT INTO helix_job_events") :]
    values = insert[insert.index("VALUES") : insert.index('"""', insert.index("VALUES"))]
    assert "clock_timestamp()" in values
    assert "now()" not in values, (
        "the event's own timestamp must be wall clock; `now()` is frozen at "
        "transaction start, which is what collapsed 28 events onto one instant"
    )


# --------------------------------------------------------------------------- #
#  2 · the stream waits
# --------------------------------------------------------------------------- #
def test_the_stream_polls_rather_than_returning_immediately():
    assert "while True:" in STREAM, (
        "without a loop this is a snapshot: the client reconnects forever "
        "because every connection ends the moment it opens"
    )
    assert "time.sleep(poll_seconds)" in STREAM


def test_the_stream_only_ends_on_a_terminal_state():
    """Ending because there is nothing yet is what a compile looks like for its
    first few seconds — the single most common moment to be watching."""
    assert "TERMINAL_JOB_STATES" in STREAM
    assert "blocked" in runner.TERMINAL_JOB_STATES
    assert "completed" in runner.TERMINAL_JOB_STATES
    assert "failed" in runner.TERMINAL_JOB_STATES
    assert "running" not in runner.TERMINAL_JOB_STATES, (
        "a running job is exactly what the stream exists to narrate"
    )
    assert "queued" not in runner.TERMINAL_JOB_STATES


def test_the_stream_emits_a_named_terminal_event():
    """The client's terminal-event list keys on the event NAME. A stream that
    ends without one is indistinguishable from a dropped connection, so the
    client reconnects against a finished job."""
    from app.autopilot.runner import sse_stream  # noqa: F401

    assert "event: stream.end" in STREAM


def test_a_timeout_is_announced_rather_than_dropped():
    assert "idle_timeout" in STREAM
    assert "the run is still" in STREAM


def test_heartbeats_go_out_on_quiet_iterations():
    """The client aborts on silence past its watchdog. A compile phase that
    takes 40 seconds is quiet for 40 seconds."""
    assert ": heartbeat" in STREAM


def test_the_read_transaction_is_not_held_for_the_whole_run():
    """Sitting idle-in-transaction for the length of a compile pins the oldest
    snapshot in the database for as long as somebody has the tab open."""
    assert "scoped.session.rollback()" in STREAM
    rollback = STREAM.index("scoped.session.rollback()")
    renew = STREAM.index("scoped.renew_context()")
    assert renew > rollback, "rolling back drops app.org_id; the next poll needs it"


# --------------------------------------------------------------------------- #
#  3 · the run's state reaches the screen
# --------------------------------------------------------------------------- #
def test_the_detached_route_does_not_report_a_finished_run():
    """`state: "running"` is the honest answer from a route that has only
    queued the work. The defect was the screen treating anything-not-blocked
    as success."""
    from app.api import compile_routes

    src = inspect.getsource(compile_routes.compile_lake)
    assert '"state": "running"' in src
    assert '"state": "completed"' not in src


def test_the_banner_distinguishes_all_five_states(frontend_src):
    """Asserted on the frontend source, because this is where the lie was
    rendered and no backend test can see it."""
    tab = frontend_src / "pages" / "lake" / "TabCompose.tsx"
    src = tab.read_text(encoding="utf-8")
    assert "const failed =" in src and "const done =" in src and "const working =" in src
    assert "run.state === 'completed'" in src
    assert "run.state === 'failed'" in src
    # The exact shape of the defect, so it cannot come back as a "tidy-up".
    assert "blocked ? 'border-warn/30 bg-warn/[0.06]' : 'border-ok/25 bg-ok/[0.05]'" not in src
