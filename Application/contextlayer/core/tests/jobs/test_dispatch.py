"""Claiming, leasing, retrying and dead-lettering — against a real database.

`helix_jobs` has carried `lease_expires_at`, `leased_by`, `heartbeat_at`,
`run_after`, `attempts` and `max_attempts` since it was written, and the model's
docstring says work is *"leased with SKIP LOCKED rather than a separate broker"*.
That sentence was the only occurrence of `SKIP LOCKED` in the entire
application. Nothing leased anything.

These tests are executed rather than argued, because every property here is a
property of concurrent SQL and none of them can be read off the source:

* two claimers never get the same job (`SKIP LOCKED`, on real connections);
* a crashed worker's job returns to the queue with no supervisor involved;
* a job that keeps failing stops competing with healthy work and dead-letters;
* the claim surface never exposes a tenant's content.
"""
from __future__ import annotations

import uuid

import pytest
from sqlalchemy import text

from app.jobs import dispatch


@pytest.fixture
def queue(owner_engine):
    """A dispatch row per test, cleaned up afterwards.

    NOT rolled back in a transaction: `SKIP LOCKED` is only meaningful across
    real concurrent connections, and a single open transaction would make the
    concurrency tests test nothing.
    """
    made: list[uuid.UUID] = []

    def _add(*, org_id=None, kind="build", priority=100, max_attempts=3, run_after=None):
        job_id = uuid.uuid4()
        with owner_engine.begin() as c:
            dispatch.enqueue(
                c, job_id=job_id, org_id=org_id or uuid.uuid4(), kind=kind,
                priority=priority, max_attempts=max_attempts, run_after=run_after,
            )
        made.append(job_id)
        return job_id

    yield _add

    with owner_engine.begin() as c:
        if made:
            c.execute(text("DELETE FROM helix_job_dispatch WHERE job_id = ANY(:i)"),
                      {"i": made})


def _row(engine, job_id):
    with engine.connect() as c:
        return c.execute(text(
            "SELECT * FROM helix_job_dispatch WHERE job_id = :j"), {"j": job_id}).first()


# --------------------------------------------------------------------------- #
#  Claiming
# --------------------------------------------------------------------------- #
def test_a_claim_returns_the_owner_and_nothing_else(owner_engine, queue):
    """The one cross-tenant fact, and the reason this table is allowlisted.

    A worker learns *that* a job exists and *whose* it is. Everything else —
    payload, lake, product, the acting user — is read afterwards inside
    `Principal(org_id=…)`, because the allowlist that permits this table to
    exist without RLS forbids content on it.
    """
    org = uuid.uuid4()
    job_id = queue(org_id=org)

    with owner_engine.begin() as c:
        claimed = dispatch.claim(c, worker_id="w1")

    assert claimed is not None
    assert claimed["org_id"] == org
    assert set(claimed) == {"job_id", "org_id", "kind", "attempts", "max_attempts"}


def test_two_workers_never_claim_the_same_job(owner_engine, queue):
    """SKIP LOCKED, on two real connections.

    Without it the second claimer BLOCKS on the row the first is taking and the
    pool serialises to one worker. With it, it skips to the next — which is the
    only reason adding workers adds throughput.
    """
    queue()
    queue()

    c1 = owner_engine.connect()
    c2 = owner_engine.connect()
    t1, t2 = c1.begin(), c2.begin()
    try:
        a = dispatch.claim(c1, worker_id="w1")   # holds a row lock, uncommitted
        b = dispatch.claim(c2, worker_id="w2")   # must skip it, not block
        assert a and b
        assert a["job_id"] != b["job_id"], "two workers claimed one job"
    finally:
        t1.rollback(); t2.rollback(); c1.close(); c2.close()


def test_an_empty_queue_returns_none_rather_than_raising(owner_engine, queue):
    with owner_engine.begin() as c:
        c.execute(text("UPDATE helix_job_dispatch SET state = 'done'"))
        assert dispatch.claim(c, worker_id="w1") is None


def test_a_job_scheduled_for_later_is_not_claimable_yet(owner_engine, queue):
    """`run_after` is what makes back-off real rather than decorative."""
    with owner_engine.begin() as c:
        c.execute(text("UPDATE helix_job_dispatch SET state = 'done'"))
    queue()
    with owner_engine.begin() as c:
        c.execute(text(
            "UPDATE helix_job_dispatch SET run_after = now() + interval '1 hour' "
            " WHERE state = 'queued'"))
        assert dispatch.claim(c, worker_id="w1") is None


def test_a_worker_only_claims_the_kinds_it_handles(owner_engine, queue):
    """An unrunnable kind claimed by a worker that cannot run it is work stalled
    behind a process that will only dead-letter it."""
    with owner_engine.begin() as c:
        c.execute(text("UPDATE helix_job_dispatch SET state = 'done'"))
    queue(kind="derivation")
    with owner_engine.begin() as c:
        assert dispatch.claim(c, worker_id="w1", kinds=["build"]) is None
        assert dispatch.claim(c, worker_id="w1", kinds=["derivation"]) is not None


# --------------------------------------------------------------------------- #
#  Crash recovery
# --------------------------------------------------------------------------- #
def test_an_expired_lease_returns_the_job_to_the_queue(owner_engine, queue):
    """The whole crash-recovery story, and it needs no supervisor.

    A worker that dies holding a lease requires no detection: the lease runs
    out. That is why the lease has a duration rather than the worker having a
    liveness timeout — the row is self-describing, and a reaper that must reason
    about liveness gets it wrong during a GC pause.
    """
    job_id = queue()
    with owner_engine.begin() as c:
        dispatch.claim(c, worker_id="dying-worker")
        c.execute(text(
            "UPDATE helix_job_dispatch SET lease_expires_at = now() - interval '1 minute' "
            " WHERE job_id = :j"), {"j": job_id})

    with owner_engine.begin() as c:
        reaped = dispatch.reap_expired(c)
    assert job_id in [r.job_id for r in reaped]
    # A single crash still has attempts left, so the reap is a retry, not a death.
    assert [r.state for r in reaped if r.job_id == job_id] == ["queued"]

    row = _row(owner_engine, job_id)
    assert row.state == "queued"
    assert row.leased_by is None and row.lease_expires_at is None
    assert row.last_error_class == "lease_expired"


def test_reaping_does_not_double_count_the_attempt(owner_engine, queue):
    """Counted once, at claim time.

    Counting again on reap would dead-letter a job after one crash plus one
    genuine failure instead of after `max_attempts` of either — so a single
    unlucky deploy would bury work that was never actually broken.
    """
    job_id = queue()
    with owner_engine.begin() as c:
        dispatch.claim(c, worker_id="w1")
    assert _row(owner_engine, job_id).attempts == 1

    with owner_engine.begin() as c:
        c.execute(text("UPDATE helix_job_dispatch SET lease_expires_at = now() - interval '1s' "
                       " WHERE job_id = :j"), {"j": job_id})
        dispatch.reap_expired(c)
    assert _row(owner_engine, job_id).attempts == 1


def test_reaping_an_exhausted_lease_reports_the_death_and_its_owner(owner_engine, queue):
    """A lease that expires with no attempts left is a death, not a retry.

    The worker reconciles `helix_jobs` for exactly these — the handler never ran
    to fail its own job row — so `reap_expired` has to hand back the landing
    state and the `org_id` that a tenant-scoped write needs, not a bare id.
    """
    org_id = uuid.uuid4()
    job_id = queue(org_id=org_id, max_attempts=1)
    with owner_engine.begin() as c:
        dispatch.claim(c, worker_id="dying-worker")  # attempts -> 1 == max
        c.execute(text(
            "UPDATE helix_job_dispatch SET lease_expires_at = now() - interval '1 minute' "
            " WHERE job_id = :j"), {"j": job_id})

    with owner_engine.begin() as c:
        reaped = dispatch.reap_expired(c)

    mine = [r for r in reaped if r.job_id == job_id]
    assert mine and mine[0].state == "dead" and mine[0].org_id == org_id
    row = _row(owner_engine, job_id)
    assert row.state == "dead" and row.dead_lettered_at is not None


def test_a_lost_lease_is_reported_rather_than_raised(owner_engine, queue):
    """A worker whose lease was reaped must abandon quietly.

    Two workers writing one job's concepts is worse than one job being late, so
    the heartbeat answers False and the worker stops — it does not raise, because
    losing a lease to a slow stage is normal, not exceptional.
    """
    job_id = queue()
    with owner_engine.begin() as c:
        dispatch.claim(c, worker_id="w1")
        assert dispatch.heartbeat(c, job_id=job_id, worker_id="w1") is True
        assert dispatch.heartbeat(c, job_id=job_id, worker_id="w2") is False


# --------------------------------------------------------------------------- #
#  Failure, back-off, dead letter, replay
# --------------------------------------------------------------------------- #
def test_a_failure_backs_off_before_the_retry(owner_engine, queue):
    """A failing job must stop competing with healthy work."""
    job_id = queue()
    with owner_engine.begin() as c:
        dispatch.claim(c, worker_id="w1")
        assert dispatch.fail(c, job_id=job_id, error_class="RuntimeError") == "queued"

    row = _row(owner_engine, job_id)
    assert row.state == "queued"
    assert row.run_after > row.created_at, "a retry must be scheduled later, not now"


def test_exhausting_the_attempts_dead_letters(owner_engine, queue):
    """`dead_lettered_at` finally has a writer.

    `helix_change_events.dead_lettered_at` has existed since Pulse was written
    and nothing has ever set it, so a poisoned event recycled forever with no
    operator surface. This column has a writer from its first commit.
    """
    job_id = queue(max_attempts=2)
    for _ in range(2):
        with owner_engine.begin() as c:
            # The back-off is cleared BEFORE claiming, not after: `fail` pushes
            # `run_after` into the future, so a claim attempted first would find
            # nothing and the attempt would never be counted. (The first version
            # of this test did exactly that and reported the code broken.)
            c.execute(text("UPDATE helix_job_dispatch SET run_after = now() "
                           " WHERE job_id = :j"), {"j": job_id})
            assert dispatch.claim(c, worker_id="w1") is not None
            state = dispatch.fail(c, job_id=job_id, error_class="RuntimeError")

    assert state == "dead"
    row = _row(owner_engine, job_id)
    assert row.dead_lettered_at is not None
    with owner_engine.begin() as c:
        assert dispatch.claim(c, worker_id="w1") is None, "a dead job must not be claimable"


def test_replay_puts_a_dead_job_back_with_a_clean_slate(owner_engine, queue):
    """The operator's escape hatch.

    Attempts reset to zero because a replay is a human saying the cause is
    fixed; carrying the old count forward would dead-letter it again on the
    first hiccup and make the button useless.
    """
    job_id = queue(max_attempts=1)
    with owner_engine.begin() as c:
        dispatch.claim(c, worker_id="w1")
        dispatch.fail(c, job_id=job_id, error_class="RuntimeError")
    assert _row(owner_engine, job_id).state == "dead"

    with owner_engine.begin() as c:
        assert dispatch.replay(c, job_id=job_id) is True
    row = _row(owner_engine, job_id)
    assert (row.state, row.attempts, row.dead_lettered_at) == ("queued", 0, None)


def test_a_kind_with_no_handler_dead_letters_immediately(owner_engine, queue):
    """Terminal on the first attempt.

    A kind will not grow a handler between retries, so burning three claims to
    rediscover that delays healthy work and tells an operator nothing new.
    """
    job_id = queue(kind="nonexistent")
    with owner_engine.begin() as c:
        dispatch.claim(c, worker_id="w1")
        dispatch.dead_letter(c, job_id=job_id, error_class="no_handler")

    row = _row(owner_engine, job_id)
    assert row.state == "dead" and row.attempts == 1


# --------------------------------------------------------------------------- #
#  The fast path and the pool must not both run one job
# --------------------------------------------------------------------------- #
def test_only_one_of_the_api_and_the_pool_can_claim_a_named_job(owner_engine, queue):
    """The guard the single-flight index does NOT provide.

    `uq_helix_jobs_build_single_flight` prevents two JOBS for one product; it
    says nothing about two RUNS of one job. Both would execute every stage into
    the same job row — duplicate concepts, duplicate proposals, and one event
    stream interleaving two narrations.
    """
    job_id = queue()
    with owner_engine.begin() as c:
        assert dispatch.claim_specific(c, job_id=job_id, worker_id="api") is True
        assert dispatch.claim_specific(c, job_id=job_id, worker_id="pool") is False

    with owner_engine.begin() as c:
        assert dispatch.claim(c, worker_id="pool") is None, (
            "the pool must not claim a job the API is already running"
        )


def test_enqueueing_twice_does_not_reset_the_attempt_count(owner_engine, queue):
    """Otherwise a poisoned job escapes its own dead-letter by being re-queued."""
    job_id = queue()
    with owner_engine.begin() as c:
        dispatch.claim(c, worker_id="w1")
        dispatch.fail(c, job_id=job_id, error_class="RuntimeError")
        dispatch.enqueue(c, job_id=job_id, org_id=uuid.uuid4(), kind="build")

    assert _row(owner_engine, job_id).attempts == 1


# --------------------------------------------------------------------------- #
#  The security property this table exists to preserve
# --------------------------------------------------------------------------- #
def test_the_claim_surface_carries_no_tenant_content(owner_engine):
    """The allowlist's own rule: no content-classed column.

    This table is readable with no tenant session, so anything on it is
    effectively cross-tenant. `last_error_class` is a type name for that reason
    — an exception MESSAGE can quote a customer's data, and it lives on
    `helix_jobs.error` behind RLS instead.
    """
    with owner_engine.connect() as c:
        cols = {r[0] for r in c.execute(text(
            "SELECT column_name FROM information_schema.columns "
            " WHERE table_name = 'helix_job_dispatch'")).all()}

    for forbidden in ("payload", "error", "last_error", "message", "lake_id",
                      "product_id", "title", "name"):
        assert forbidden not in cols, (
            f"`{forbidden}` is readable without a tenant session on the claim surface"
        )


def test_the_claim_surface_is_allowlisted_rather_than_merely_unprotected(owner_engine):
    """RLS is absent DELIBERATELY, and the database records the decision.

    Without the allowlist row this table is indistinguishable from one where
    somebody forgot `helix_apply_tenancy` — and the CI view exists precisely to
    catch that.
    """
    with owner_engine.connect() as c:
        assert c.execute(text(
            "SELECT count(*) FROM helix_global_control_plane_allowlist "
            " WHERE relname = 'helix_job_dispatch'")).scalar() == 1
        assert c.execute(text(
            "SELECT count(*) FROM helix_ci_tenant_tables_without_policy "
            " WHERE relname = 'helix_job_dispatch'")).scalar() == 0
