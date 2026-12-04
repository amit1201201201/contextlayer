"""The sweep and the database must agree on what "already running" means.

Single flight is enforced by a PARTIAL UNIQUE INDEX,
`uq_helix_pulse_runs_single_flight`, whose predicate names the states that
occupy a product's slot. The sweep that decides which products are due asked the
same question with its own hand-written copy of that list -- and the copy was
missing `blocked`.

So a product waiting on a person read as DUE. `start_run` inserted a row, the
index refused it, and the sweep logged::

    pulse: could not start refresh for product d4da31fa-...:
    duplicate key value violates unique constraint
    "uq_helix_pulse_runs_single_flight"

every sweep, for four days, for as long as the questions went unanswered. Worse,
a refused INSERT leaves the transaction aborted, so every later statement in the
same sweep failed too::

    InFailedSqlTransaction: current transaction is aborted

which names no product at all, and buries the one line that does.

Both halves are tested here: the lists must match, and one product's failure
must not take the rest of the sweep with it.
"""

from __future__ import annotations

import pytest
from sqlalchemy import text as T

pytestmark = pytest.mark.pulse

INDEX = "uq_helix_pulse_runs_single_flight"


def test_the_constant_matches_the_index_predicate(scoped_session):
    """Two copies of one list is one copy too many. If the index ever gains or
    loses a state, this fails until the code follows."""
    from app.pulse.refresh import IN_FLIGHT_STATES

    ddl = scoped_session.session.execute(
        T("SELECT indexdef FROM pg_indexes WHERE indexname = :n"), {"n": INDEX}
    ).scalar()
    if ddl is None:
        pytest.skip(f"{INDEX} absent from this database")

    in_index = {
        state for state in
        (
            "detecting", "planning", "no_changes", "running", "blocked",
            "awaiting_approval", "applying", "complete", "failed", "rejected",
            "cancelled",
        )
        if f"'{state}'" in ddl
    }
    assert in_index == set(IN_FLIGHT_STATES), (
        f"the sweep and {INDEX} disagree.\n"
        f"  index says: {sorted(in_index)}\n"
        f"  code says : {sorted(IN_FLIGHT_STATES)}\n"
        f"  difference: {sorted(in_index ^ set(IN_FLIGHT_STATES))}"
    )


def test_blocked_occupies_the_slot():
    """The specific omission that shipped.

    A blocked run is waiting on a person and holds its place ON PURPOSE, so
    nothing laps it and asks the same questions again — see the comment on
    `StageBlocked` in `pulse/refresh.py`. Treating it as free is what produced
    four days of duplicate-key errors."""
    from app.pulse.refresh import IN_FLIGHT_STATES

    assert "blocked" in IN_FLIGHT_STATES


def test_the_sweep_asks_the_database_with_the_constant():
    """Asserted on the source: the alternative is a fixture that stages a
    blocked run, and the failure this guards is that somebody writes the list
    out by hand a second time."""
    import inspect

    from app.pulse import refresh

    src = inspect.getsource(refresh.due_policies)
    assert "IN_FLIGHT_STATES" in inspect.getsource(refresh), (
        "the shared constant is gone"
    )
    assert "r.state = ANY(:in_flight)" in src, (
        "the due-policy query names its states inline again"
    )
    assert "'awaiting_approval', 'applying')" not in src, (
        "a second hand-written copy of the state list is back"
    )


def test_one_failure_does_not_abort_the_rest_of_the_sweep():
    """A refused INSERT leaves the transaction aborted; PostgreSQL then refuses
    every later statement on it. Without a rollback, one product's failure was
    reported as a cascade that named no product at all."""
    import inspect

    from app.pulse import refresh

    src = inspect.getsource(refresh.sweep_due)
    assert "rollback" in src, (
        "the sweep continues on an aborted transaction after a failed start"
    )
    # The rollback must come BEFORE the log line, so the next iteration starts
    # on a clean transaction rather than after a message nobody acts on.
    assert src.index("rollback") < src.index("could not start refresh"), (
        "the rollback happens after the failure is logged, not before the next "
        "product is tried"
    )
