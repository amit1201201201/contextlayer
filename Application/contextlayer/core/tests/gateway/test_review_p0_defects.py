"""Two P0 defects an external architecture review found, held shut.

Both were real, both were confirmed live against a running deployment, and both
had the same shape: a defect that could not be reached by the paths anyone had
actually exercised.

* `get_concept` called `.get()` on `MaskingPolicy._ORDER`, which is a TUPLE, so
  the operation returned HTTP 500 on BOTH transports — but only for a consumer
  that actually held `concept:read`. Every other consumer was refused by the
  scope gate first, which is precisely why an end-to-end run that exercised ask,
  search, index, metrics and traverse never touched it. The identical bug had
  already been fixed in `index()`, and a comment explaining it sat 94 lines above
  the copy that was left behind.

* The worker declared `HEARTBEAT_SECONDS`, `dispatch.heartbeat()` was
  implemented, and nothing called it. With a 300-second lease and measured
  builds of 1000-1400 seconds, a claimed build lost its lease about a quarter of
  the way through and could be re-claimed by a second worker while the first was
  still running it.
"""

from __future__ import annotations

import inspect


class TestSensitivityIsCheckedOneWay:
    """`_ORDER` is a tuple. There must be exactly one comparison, and it must be
    `may_read`."""

    def test_no_operation_calls_get_on_the_order_tuple(self):
        """CODE only — the comments explaining this defect quote the bad call,
        and a check that reads prose would fail on its own explanation."""
        from app.gateway import modes

        code = "\n".join(
            line for line in inspect.getsource(modes).splitlines()
            if not line.lstrip().startswith("#")
        )
        assert "_ORDER.get(" not in code
        assert "order.get(" not in code, (
            "a tuple has no .get(); this is the AttributeError that returned 500"
        )

    def test_get_concept_uses_may_read(self):
        from app.gateway import modes

        src = inspect.getsource(modes.get_concept)
        assert "masking.may_read(" in src

    def test_index_uses_may_read(self):
        from app.gateway import modes

        assert "masking.may_read(" in inspect.getsource(modes.index)

    def test_may_read_fails_closed_on_an_unknown_class(self):
        """The hand-rolled comparison defaulted an unregistered sensitivity to
        readable. A new tag becoming readable by default is how a tag becomes a
        leak."""
        from app.gateway.pep import MaskingPolicy

        class _Node:
            sensitivity = "a-class-nobody-registered"

        assert MaskingPolicy({"max_sensitivity": "pii"}).may_read(_Node()) is False

    def test_the_order_tuple_is_still_a_tuple(self):
        """If this ever becomes a dict the fix above is still correct, but the
        reason for it changes — so the assumption is pinned."""
        from app.gateway.pep import MaskingPolicy

        assert isinstance(MaskingPolicy._ORDER, tuple)


class TestTheLeaseIsHeldWhileWorkRuns:
    def test_the_worker_heartbeats_during_the_handler(self):
        from app.jobs import worker

        src = inspect.getsource(worker.Worker.tick)
        assert "dispatch.heartbeat(" in src, (
            "the lease expires mid-build and the job is re-claimed by a second "
            "worker while the first is still running it"
        )

    def test_the_heartbeat_interval_is_well_inside_the_lease(self):
        from app.jobs import dispatch, worker

        assert worker.HEARTBEAT_SECONDS * 2 <= dispatch.LEASE_SECONDS, (
            f"heartbeat every {worker.HEARTBEAT_SECONDS}s against a "
            f"{dispatch.LEASE_SECONDS}s lease leaves no room for one missed beat"
        )

    def test_the_beat_stops_even_when_the_handler_raises(self):
        """A heartbeat outliving its job holds a lease over work that already
        failed, and the retry then waits a full lease to start."""
        from app.jobs import worker

        src = inspect.getsource(worker.Worker.tick)
        assert "finally:" in src
        assert "stop_beating.set()" in src

    def test_a_lost_lease_stops_the_beat_rather_than_stealing_it_back(self):
        """`heartbeat()` returns False when another worker owns the row. Beating
        on regardless would take the lease back mid-flight from the worker that
        legitimately holds it."""
        from app.jobs import worker

        src = inspect.getsource(worker.Worker.tick)
        assert "if not held:" in src

    def test_the_beat_uses_its_own_connection(self):
        """The handler's session belongs to another thread; sharing it would
        corrupt it."""
        from app.jobs import worker

        src = inspect.getsource(worker.Worker.tick)
        i = src.index("def _keep_lease")
        assert "engine.begin()" in src[i:i + 800]

    def test_the_beat_thread_is_a_daemon(self):
        from app.jobs import worker

        assert "daemon=True" in inspect.getsource(worker.Worker.tick)
