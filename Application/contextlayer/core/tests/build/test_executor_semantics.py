"""The build executor's orchestration, driven against a real job row.

The stages themselves call into code that already has its own tests. What is
NEW here is the orchestration, and every one of its rules is a decision that
fails silently if it is wrong:

* a fatal stage stops the pipeline; a non-fatal one does not;
* `completed` is emitted EXACTLY once, by the executor — a stage emitting it
  would land in the browser's terminal-event set and dispose the client's
  stream mid-run;
* a failed job keeps WHICH stage failed, because `emit_failure` overwrites
  `phase` with the literal string 'failed';
* a job blocked at MEDIATE is neither failed nor completed, and the executor
  must not drag it onward.

Stages are replaced with controlled ones, so this tests the driver and not the
compile pipeline.
"""
from __future__ import annotations

import sys
import uuid
from pathlib import Path

import pytest
from sqlalchemy import text as sqltext

CORE = Path(__file__).resolve().parents[2]
if str(CORE) not in sys.path:
    sys.path.insert(0, str(CORE))

pytestmark = pytest.mark.requires_db


@pytest.fixture()
def org_and_lake(app_engine):
    """A real org and lake to hang a job on, or skip."""
    with app_engine.connect() as c:
        org = c.execute(sqltext("SELECT id FROM platform_organizations LIMIT 1")).scalar()
        lake = c.execute(sqltext("SELECT id FROM helix_lakes LIMIT 1")).scalar()
    if not org or not lake:
        pytest.skip("no organisation/lake seeded in this database")
    return org, lake


def _make_job(principal, lake_id) -> uuid.UUID:
    from app.db.session import unit_of_work

    with unit_of_work(principal) as scoped:
        return scoped.session.execute(
            sqltext(
                """
                INSERT INTO helix_jobs
                    (org_id, kind, state, lake_id, product_id, phase,
                     last_event_seq, payload, data_class)
                VALUES (helix_current_org(), 'build', 'queued', :l, NULL,
                        'PROFILE', 0, '{}'::jsonb, 'operational_metadata')
                RETURNING id
                """
            ),
            {"l": lake_id},
        ).scalar_one()


def _job(principal, job_id):
    from app.db.session import unit_of_work

    with unit_of_work(principal) as scoped:
        return scoped.session.execute(
            sqltext(
                "SELECT state, phase, error, error_class, payload "
                "FROM helix_jobs WHERE id = :j"
            ),
            {"j": job_id},
        ).first()


def _events(principal, job_id):
    from app.db.session import unit_of_work

    with unit_of_work(principal) as scoped:
        return scoped.session.execute(
            sqltext(
                # `_emit`'s `kind` argument is stored in the `event_type` COLUMN.
                "SELECT seq, phase, event_type AS kind, level "
                "FROM helix_job_events "
                " WHERE job_id = :j ORDER BY seq"
            ),
            {"j": job_id},
        ).all()


def _run(monkeypatch, stages, principal, job_id):
    from app.build import executor

    monkeypatch.setattr(executor, "STAGES", stages)
    executor.run_build(
        org_id=principal.org_id, user_id=principal.user_id, job_id=job_id
    )


# --------------------------------------------------------------------------- #
def test_a_clean_run_completes_and_says_completed_exactly_once(
    monkeypatch, org_and_lake
):
    from app.db.session import Principal

    org, lake = org_and_lake
    p = Principal(user_id=None, org_id=org)
    job_id = _make_job(p, lake)

    stages = (
        ("PROFILE", lambda s, j: {"tables": 3}, True),
        ("INDEX", lambda s, j: {"embedded": 7}, False),
    )
    _run(monkeypatch, stages, p, job_id)

    row = _job(p, job_id)
    assert row.state == "completed"

    kinds = [e.kind for e in _events(p, job_id)]
    assert kinds.count("completed") == 1, (
        f"`completed` must be emitted exactly once by the executor; saw {kinds}"
    )
    # And nothing else may use a name the browser treats as terminal.
    assert "done" not in kinds and "complete" not in kinds


def test_a_fatal_stage_stops_the_pipeline_and_keeps_its_name(
    monkeypatch, org_and_lake
):
    from app.db.session import Principal

    org, lake = org_and_lake
    p = Principal(user_id=None, org_id=org)
    job_id = _make_job(p, lake)

    ran: list[str] = []

    def boom(s, j):
        raise RuntimeError("no discovered tables")

    stages = (
        ("PROFILE", boom, True),
        ("INDEX", lambda s, j: ran.append("INDEX") or {}, False),
    )
    _run(monkeypatch, stages, p, job_id)

    row = _job(p, job_id)
    assert row.state == "failed"
    assert ran == [], "a fatal stage must stop the pipeline"
    # emit_failure sets phase='failed'; the executor restores which stage it was.
    assert row.phase == "PROFILE", (
        f"the failed job lost which stage failed (phase={row.phase!r}) — for a "
        f"six-stage job that is the most useful diagnostic state there is."
    )
    assert row.error_class == "profile.RuntimeError"
    assert "no discovered tables" in (row.error or "")


def test_a_non_fatal_stage_is_recorded_and_the_build_still_completes(
    monkeypatch, org_and_lake
):
    """The correction to the browser's swallowing catch.

    It wrapped three of four post-compile steps in `.catch(() => null)` and set
    `done` regardless, so a build whose last three steps all failed reported
    success over an empty result. Here the failure is non-fatal AND recorded.
    """
    from app.db.session import Principal

    org, lake = org_and_lake
    p = Principal(user_id=None, org_id=org)
    job_id = _make_job(p, lake)

    def boom(s, j):
        raise RuntimeError("model unreachable")

    stages = (
        ("SYNTHESIZE", boom, False),
        ("INDEX", lambda s, j: {"embedded": 2}, False),
    )
    _run(monkeypatch, stages, p, job_id)

    row = _job(p, job_id)
    assert row.state == "completed", "a non-fatal failure must not fail the job"

    degraded = (row.payload or {}).get("build", {}).get("degraded") or []
    assert len(degraded) == 1, f"the failure must survive to the end: {row.payload}"
    assert degraded[0]["stage"] == "SYNTHESIZE"
    assert degraded[0]["error_class"] == "RuntimeError"

    kinds = [(e.phase, e.kind) for e in _events(p, job_id)]
    assert ("SYNTHESIZE", "failed") in kinds, (
        "a degraded stage must be narrated, not merely recorded"
    )
    assert sum(1 for _, k in kinds if k == "completed") == 1


def test_a_blocked_job_is_left_alone(monkeypatch, org_and_lake):
    """Blocked is neither failure nor success — a human owes it a decision."""
    from app.db.session import Principal, unit_of_work

    org, lake = org_and_lake
    p = Principal(user_id=None, org_id=org)
    job_id = _make_job(p, lake)

    def block(s, j):
        # `checkpoint_id` is not optional decoration: the schema's
        # `blocked_names_its_checkpoint` CHECK refuses a blocked job that names
        # nothing to open, because a run that stops with no checkpoint is
        # indistinguishable from one that hung. Omitting it here made this test
        # fail as `failed` rather than `blocked` — the constraint working.
        s.session.execute(
            sqltext(
                "UPDATE helix_jobs SET state = 'blocked', checkpoint_id = :cp, "
                "blocked_reason = 'identity questions' WHERE id = :j"
            ),
            {"j": job_id, "cp": uuid.uuid4()},
        )
        return {}

    ran: list[str] = []
    stages = (
        ("COMPILE", block, True),
        ("INDEX", lambda s, j: ran.append("INDEX") or {}, False),
    )
    _run(monkeypatch, stages, p, job_id)

    row = _job(p, job_id)
    assert row.state == "blocked", f"a paused build must stay paused, got {row.state}"
    assert ran == [], "nothing may run past a checkpoint a human has not settled"

    kinds = [e.kind for e in _events(p, job_id)]
    assert "completed" not in kinds, (
        "a blocked build must not report completion — the checkpoint is still open"
    )

    with unit_of_work(p) as scoped:  # leave the database as we found it
        scoped.session.execute(
            sqltext("DELETE FROM helix_jobs WHERE id = :j"), {"j": job_id}
        )
