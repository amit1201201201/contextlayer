"""The runtime three finished modules never had.

`plan_derivation`, the derivation executor and `measure_freshness` were all
complete, correct and reachable from nothing — the Pulse finding was never
missing logic, it was a missing caller. These tests assert the call chain
exists and that what it reports is what it actually did.

The second part matters more than it sounds. The first version of the sweep
counted freshness *attempts* as measurements, so it reported
`freshness_measured: 1` for a connection whose SLO row was never written — the
exact shape of every defect this work has been pulling out, reintroduced by the
code that was fixing them.
"""
from __future__ import annotations

import datetime as dt
import uuid

import pytest
from sqlalchemy import text

from app.pulse import events, execute, risk, sweep


class _Scoped:
    def __init__(self, session, org_id):
        self.session = session
        self.org_id = org_id


@pytest.fixture
def lake(owner_engine, org_a):
    """A lake and a connection, rolled back afterwards."""
    conn = owner_engine.connect()
    tx = conn.begin()
    conn.execute(text("SELECT set_config('app.org_id', :o, true)"), {"o": str(org_a)})

    row = conn.execute(text(
        "SELECT id, workspace_id FROM helix_lakes WHERE org_id = :o"
        " ORDER BY created_at, id LIMIT 1"),
        {"o": org_a}).first()
    # DETERMINISTIC, AND OF THE RIGHT TIER. `LIMIT 1` with no ORDER BY returns
    # whatever the physical row order gives, so simply INSERTING a connection
    # elsewhere in this org changed which one these tests ran against — and
    # `assert row.declared_tier == "T4"` then failed on a T3 connection that the
    # test never chose. A declared tier is what the breach test is about, so it
    # is selected rather than hoped for.
    conn_id = conn.execute(text(
        "SELECT id FROM helix_connections"
        " WHERE org_id = :o AND capture_tier = 'T4'"
        " ORDER BY created_at, id LIMIT 1"), {"o": org_a}).scalar()
    if row is None or conn_id is None:
        tx.rollback(); conn.close()
        pytest.skip("no lake, or no T4 connection, in this org")

    scoped = _Scoped(conn, org_a)
    # Isolate from whatever else lives in this lake — including SLO rows a
    # previous real sweep left behind, which is what made the "wrote a row
    # anyway" assertion below fail against data this test never created.
    for t in ("helix_change_events", "helix_derivation_jobs", "helix_freshness_slos"):
        conn.execute(text(f"DELETE FROM {t} WHERE lake_id = :l"), {"l": row.id})
    # AND BY CONNECTION. Freshness is measured per connection across every lake,
    # so events this connection carries under a DIFFERENT lake still counted —
    # which is how "an unmeasurable connection is not counted as measured"
    # failed against four events the test never emitted.
    conn.execute(text("DELETE FROM helix_change_events WHERE connection_id = :c"),
                 {"c": conn_id})
    conn.execute(text("DELETE FROM helix_freshness_slos WHERE connection_id = :c"),
                 {"c": conn_id})

    yield row.id, conn_id, scoped
    tx.rollback()
    conn.close()


def test_the_planner_now_has_a_caller(lake):
    """The finding, closed. `plan_derivation` had zero callers."""
    lake_id, conn_id, scoped = lake
    events.emit(scoped, [events.ChangeEvent(
        connection_id=conn_id, lake_id=lake_id, kind="row_change",
        entity="payslips", op="upsert", capture_tier="T4")])

    out = sweep.sweep_lake(scoped, lake_id=lake_id, product_id=None)
    assert out["planned"] >= 1


def test_a_safe_change_runs_and_a_risky_one_waits(lake):
    """The gate, end to end, on captured events.

    Both arrive as rows in one table. One drains; the other stops and names the
    decision it is waiting on.
    """
    lake_id, conn_id, scoped = lake
    events.emit(scoped, [
        events.ChangeEvent(connection_id=conn_id, lake_id=lake_id, kind="row_change",
                           entity="payslips", op="upsert", capture_tier="T4"),
        events.ChangeEvent(connection_id=conn_id, lake_id=lake_id, kind="schema_change",
                           entity="payslips", op="columns_changed", capture_tier="T5",
                           detail={"removed": ["currency"]}),
    ])
    sweep.sweep_lake(scoped, lake_id=lake_id, product_id=None)

    states = {
        r.state: r.queue_item_id
        for r in scoped.session.execute(text(
            "SELECT state, queue_item_id FROM helix_derivation_jobs WHERE lake_id = :l"),
            {"l": lake_id}).all()
    }
    assert "completed" in states, "the safe change did not drain"
    assert "gated" in states, "the risky change did not stop"
    assert states["gated"] is not None, (
        "A gated job must NAME the review item holding it. "
        "`ck_helix_derivation_jobs_meaning_waits_for_a_human` refuses to let one "
        "complete without it, so an unlinked job can never finish AND cannot say "
        "what it is waiting for."
    )


def test_a_gated_job_is_never_executed(lake):
    """The executor claims `queued` only. The gate is not advisory."""
    lake_id, conn_id, scoped = lake
    events.emit(scoped, [events.ChangeEvent(
        connection_id=conn_id, lake_id=lake_id, kind="doc_removed",
        entity="policy.pdf", capture_tier="T5")])
    events.plan_derivation(scoped, lake_id=lake_id, product_id=None)

    out = execute.run_queued(scoped, lake_id=lake_id)
    assert out["jobs"] == 0

    state = scoped.session.execute(text(
        "SELECT state FROM helix_derivation_jobs WHERE lake_id = :l"),
        {"l": lake_id}).scalar()
    assert state == "gated"


def test_an_unmeasurable_connection_is_not_counted_as_measured(lake):
    """The bug this file was written after finding.

    Lag is `captured_at - observed_at`. Snapshot-diff drift events carry no
    `observed_at`, so there is genuinely nothing to measure — and the first
    version of the sweep counted the attempt, reporting a freshness figure for
    a connection whose SLO row was never written.
    """
    lake_id, conn_id, scoped = lake
    events.emit(scoped, [events.ChangeEvent(
        connection_id=conn_id, lake_id=lake_id, kind="schema_change",
        entity="payslips", op="columns_changed", capture_tier="T5",
        detail={"added": ["x"]})])

    out = sweep.sweep_lake(scoped, lake_id=lake_id, product_id=None)
    assert out["freshness_measured"] == 0
    assert out["freshness_unmeasurable"] >= 1

    written = scoped.session.execute(text(
        "SELECT count(*) FROM helix_freshness_slos WHERE lake_id = :l"),
        {"l": lake_id}).scalar()
    assert written == 0, "reported unmeasurable, then wrote a row anyway"


def test_a_breaching_connection_is_recorded_as_breaching(lake):
    """A declared tier is a promise; the achieved p95 is whether it was kept."""
    lake_id, conn_id, scoped = lake
    now = dt.datetime.now(dt.timezone.utc)
    events.emit(scoped, [
        events.ChangeEvent(
            connection_id=conn_id, lake_id=lake_id, kind="row_change",
            entity="payslips", op="upsert", capture_tier="T4", cursor=str(i),
            # T4's target is one hour; two hours of lag misses it.
            observed_at=now - dt.timedelta(seconds=7200 + i))
        for i in range(4)
    ])

    out = sweep.sweep_lake(scoped, lake_id=lake_id, product_id=None)
    assert out["freshness_measured"] == 1

    row = scoped.session.execute(text(
        "SELECT declared_tier, target_seconds, observed_p95_seconds, breaching "
        "  FROM helix_freshness_slos WHERE lake_id = :l"), {"l": lake_id}).first()
    assert row.declared_tier == "T4"
    assert row.observed_p95_seconds > row.target_seconds
    assert row.breaching is True


def test_invalidation_closes_a_vector_rather_than_deleting_it(lake):
    """Bitemporal, like everything else in this schema.

    An as-of query asking what the lake believed last Tuesday must still find
    the vector that answered then. Deleting would make the history
    unreconstructible to save a row — and retrieval reads `recorded_to IS NULL`,
    so a closed vector stops being served immediately either way.
    """
    import ast
    import inspect

    # The CODE, without the docstring — which necessarily contains the word
    # "deleted" while explaining why deleting is wrong. Grepping raw source for
    # a forbidden word is how a prose explanation fails the rule it documents;
    # this project has hit that once already.
    tree = ast.parse(inspect.getsource(execute._invalidate).strip())
    fn = tree.body[0]
    if (fn.body and isinstance(fn.body[0], ast.Expr)
            and isinstance(fn.body[0].value, ast.Constant)):
        fn.body = fn.body[1:]
    code = ast.unparse(fn)

    assert "DELETE" not in code.upper(), "invalidation must close, never delete"
    assert "recorded_to = now()" in code
    assert "recorded_to" in (execute._invalidate.__doc__ or "")


def test_only_lakes_with_work_are_swept(lake):
    """A sweep that walked every lake on every tick would mostly find nothing."""
    lake_id, conn_id, scoped = lake
    assert all(l != lake_id for l, _ in sweep.lakes_with_pending_work(scoped))

    events.emit(scoped, [events.ChangeEvent(
        connection_id=conn_id, lake_id=lake_id, kind="row_change",
        entity="payslips", op="upsert", capture_tier="T4")])
    assert any(l == lake_id for l, _ in sweep.lakes_with_pending_work(scoped))


def test_the_worker_finds_its_tenants_from_the_claim_surface():
    """Not by reading a tenant table without a session — which would raise.

    `helix_current_org()` fails closed with SQLSTATE 28000, so "which orgs
    exist" cannot be answered from tenant-owned data. `helix_job_dispatch` is
    allowlisted for exactly this and carries `org_id`.
    """
    import inspect

    from app.jobs.worker import Worker

    src = inspect.getsource(Worker.sweep_all_tenants)
    assert "helix_job_dispatch" in src
    assert "unit_of_work" in src, "per-tenant work must re-enter tenant scope"


def test_freshness_reports_the_tier_the_connection_declared(lake):
    """A connection carries events at more than one tier — a schema re-read is
    T5 and a row poll on the same source is T4 — and the measurement used to
    `GROUP BY` the EVENT's tier and take `.first()`. That returned an arbitrary
    group, so a source promising T4 could be written down as breaching a T3
    target it never declared. No error; the figure was simply about a different
    promise than the one on its page.

    The declared tier here is deliberately one that NO event carries. Asserting
    against a tier the events also have lets the broken version pass whenever
    the arbitrary group happens to land on it — which is how the first draft of
    this test went green with the fix removed.
    """
    lake_id, conn_id, scoped = lake
    now = dt.datetime.now(dt.timezone.utc)

    # Rolled back with the fixture's transaction.
    scoped.session.execute(text(
        "UPDATE helix_connections SET capture_tier = 'T2' WHERE id = :c"),
        {"c": conn_id})

    events.emit(scoped, [
        events.ChangeEvent(
            connection_id=conn_id, lake_id=lake_id, kind="row_change",
            entity="payslips", op="upsert", capture_tier="T5", cursor=f"s{i}",
            observed_at=now - dt.timedelta(seconds=10 + i))
        for i in range(6)
    ] + [
        events.ChangeEvent(
            connection_id=conn_id, lake_id=lake_id, kind="row_change",
            entity="payslips", op="upsert", capture_tier="T4", cursor=f"w{i}",
            observed_at=now - dt.timedelta(seconds=7200 + i))
        for i in range(4)
    ])

    out = events.measure_freshness(scoped, connection_id=conn_id, lake_id=lake_id)
    assert out["measured"] is True
    assert out["declared_tier"] == "T2"

    row = scoped.session.execute(text(
        "SELECT declared_tier, target_seconds FROM helix_freshness_slos"
        " WHERE connection_id = :c"), {"c": conn_id}).first()
    assert row.declared_tier == "T2"
    # And the target follows the declared tier, not the events'.
    assert row.target_seconds == 120
