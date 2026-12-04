"""When a source is next looked at, and what happens when one look fails.

Capture had no runtime: schema drift was detected only when a human pressed
re-discover, so the freshness of a source's shape was the freshness of somebody's
attention. `schedule` decides when; `sweep.capture_due` does it.

The interval logic is a pure function of a tier and an age, so it is tested
directly. The failure-isolation behaviour is tested against a real session,
because the thing it guards against — a PostgreSQL transaction aborting on the
first error and reporting every later item as a failure it never had — cannot be
reproduced with a mock.
"""
from __future__ import annotations

import pytest

from app.pulse import schedule


def test_a_faster_tier_is_re_read_more_often():
    assert schedule.interval_for("T1") < schedule.interval_for("T5")


def test_an_unknown_tier_falls_back_to_the_slowest_interval():
    """Never to the fastest.

    An unrecognised tier is missing information, and the safe reading of missing
    information is not "poll this source every fifteen minutes" — that spends a
    customer's connection budget on a guess.
    """
    assert schedule.interval_for(None) == schedule.DEFAULT_INTERVAL_SECONDS
    assert schedule.interval_for("T99") == schedule.DEFAULT_INTERVAL_SECONDS
    assert schedule.DEFAULT_INTERVAL_SECONDS >= max(
        schedule.TIER_INTERVAL_SECONDS.values()
    )


def test_the_shape_is_re_read_more_slowly_than_rows_arrive():
    """A schema changes when somebody deploys, not continuously.

    Re-reading a catalogue at the tier's own row-freshness target would spend a
    source's connection budget discovering nothing.
    """
    assert schedule.TIER_INTERVAL_SECONDS["T1"] >= 600


def test_an_unread_source_reports_unread_rather_than_a_tier():
    """Not "T1 because zero seconds have elapsed".

    A source that has never been read has no evidence about its cadence, and
    reporting the fastest tier for it would make an unread connection look like
    the best-performing one on the page.
    """
    assert schedule.observed_tier(None, "T1") == "unread"


def test_a_source_read_slower_than_it_promised_says_so():
    """The declared tier is a promise; the observed one is the evidence."""
    assert schedule.observed_tier(60, "T1") == "T1"
    assert schedule.observed_tier(7200, "T1") != "T1"


def test_observed_tier_never_reports_better_than_the_evidence():
    for age in (30, 1000, 5000, 100_000):
        obs = schedule.observed_tier(age, "T1")
        if obs in schedule.TIER_INTERVAL_SECONDS:
            assert age <= schedule.TIER_INTERVAL_SECONDS[obs]


class TestFailureIsolation:
    """One unreachable source must not fail the whole pass.

    This is the defect the savepoint exists for. On PostgreSQL a statement that
    raises aborts the entire transaction, so the `except: continue` that reads as
    resilience actually reports every *subsequent* item as failed — and any write
    it believed succeeded afterwards silently did not. The pass returns a
    plausible summary describing work it never did.
    """

    def test_a_failure_does_not_poison_the_rest_of_the_transaction(
        self, app_engine, org_a
    ):
        import uuid

        from sqlalchemy import text

        from app.db.session import Principal, keep_going, unit_of_work

        with unit_of_work(Principal(user_id=uuid.uuid4(), org_id=org_a)) as scoped:
            with keep_going(scoped, what="a deliberately failing statement"):
                scoped.session.execute(text("SELECT 1/0"))

            # The point: this must still run. Without the savepoint it raises
            # InFailedSqlTransaction and every later item in the loop is a lie.
            assert scoped.session.execute(text("SELECT 42")).scalar() == 42
            scoped.session.rollback()

    def test_a_failed_read_is_not_recorded_as_read(self):
        """The worst available outcome.

        A watermark written for a read that failed drops the source out of
        `due()` for a full interval, so its drift goes unseen and the queue looks
        healthy. Read and watermark therefore share one savepoint.
        """
        import inspect

        from app.pulse import sweep

        src = inspect.getsource(sweep.capture_due)
        rediscover = src.index("_rediscover")
        mark = src.index("mark_read")
        keep = src.index("keep_going")
        assert keep < rediscover < mark, (
            "mark_read must be inside the same savepoint as the read it records"
        )
