"""A synthesis that finishes must release its dispatch claim.

`helix_jobs` and `helix_job_dispatch` are two tables and only the first was
being marked done. The dispatch row stayed `leased` with a five-minute lease;
the lease expired; a worker re-claimed it and ran the ENTIRE synthesis again.

That is not a duplicate row somebody can ignore, because model output varies run
to run — the second run is a DIFFERENT model of the business:

  · one product's first pack had 28 entities, 18 of them read out of documents.
    The re-run produced 11, one from documents, and SUPERSEDED the first.
  · another had both packs accepted, so its counts silently grew from 16
    entities and 240 relationships to 23 and 318 while the user was on another
    page. Nothing anywhere said a second run had happened.

Both users were told a build had completed, and both were looking at the output
of a run they never asked for.
"""
from __future__ import annotations

import inspect

import pytest

pytestmark = pytest.mark.requires_db


def _source() -> str:
    from app.build import synthesis_job

    return inspect.getsource(synthesis_job.run_synthesis)


def test_success_completes_the_dispatch_row():
    """Marking only `helix_jobs` leaves the claim live, and a live claim on a
    finished job is a re-run waiting for the lease to lapse."""
    src = _source()
    assert "dispatch.complete(" in src, (
        "a finished synthesis no longer releases its dispatch claim; it will be "
        "re-run when the lease expires"
    )
    jobs_done = src.index("state = 'completed'")
    claim_done = src.index("dispatch.complete(")
    assert jobs_done < claim_done, "the two must move together, job row first"


def test_failure_releases_the_claim_through_fail_not_complete():
    """`fail` decides retry-or-dead-letter from the attempt count. `complete`
    would mark a failed run done and lose the retry a transient failure needs."""
    src = _source()
    assert "dispatch.fail(" in src, (
        "a failed synthesis holds its claim until the lease lapses and is then "
        "re-run — the same defect wearing a different hat"
    )
    assert "dispatch.complete(" in src
    # The failure branch must not use `complete`: find the except block and
    # check which one it calls.
    tail = src[src.index("except Exception"):]
    assert "dispatch.fail(" in tail
    assert "dispatch.complete(" not in tail, (
        "the failure path marks the job done, so it will never be retried"
    )


def test_the_lease_is_shorter_than_a_synthesis_can_run():
    """The property that made this bite. Recorded so the number is not raised
    to 'fix' a re-run instead of releasing the claim: a longer lease only moves
    the window, it does not close it."""
    from app.jobs import dispatch

    assert dispatch.LEASE_SECONDS <= 900, (
        "the lease has been stretched. That hides the defect rather than fixing "
        "it — a build slower than any lease is still re-run"
    )
