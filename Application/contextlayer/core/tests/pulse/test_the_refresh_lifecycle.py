"""The policy, the gate, and the promise that no version is cut.

Against real PostgreSQL, because every guarantee here is a constraint: the
single-flight index, the trigger/mode CHECKs that refuse a schedule which would
never fire, and the RLS that keeps one tenant's policies out of another's sweep.
A double would test the double.

Rolled back at the end of each test. A leftover `enabled` policy in a shared
database would have the worker refreshing somebody's product on a timer.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import text as T

from app.pulse import product as pulse_product
from app.pulse import refresh as pulse_refresh


@pytest.fixture()
def a_product(scoped_session):
    """A real lake and product from this database, or skip."""
    row = scoped_session.session.execute(
        T(
            """
            SELECT p.id AS product_id, p.lake_id
              FROM helix_context_products p
             LIMIT 1
            """
        )
    ).mappings().first()
    if row is None:
        pytest.skip("No context product in this database.")
    return dict(row)


# --------------------------------------------------------------------------- #
#  Policy
# --------------------------------------------------------------------------- #

def test_an_unconfigured_product_reports_a_default_and_writes_nothing(
    scoped_session, a_product,
):
    """A row created on first READ would make every product that was ever
    looked at appear configured, and the Operations list would fill with
    policies nobody chose."""
    fresh_product = uuid.uuid4()
    assert pulse_product.policy_for(scoped_session, product_id=fresh_product) is None

    default = pulse_product.default_policy(a_product["lake_id"], fresh_product)
    # SWITCHED ON, AND THAT FIRES NOTHING. `due_policies` also demands a
    # scheduled `trigger_mode` and a non-null `next_run_at`; this default is
    # `manual` with no next run, so an unconfigured product is enabled and
    # still waits to be asked. It was False, which opened the Pulse tab with
    # its own control off and "Refresh now" refusing.
    assert default["enabled"] is True
    assert default["trigger_mode"] == "manual"
    assert default["next_run_at"] is None
    # NO GATE BY DEFAULT: a refresh re-reads sources the product is already
    # bound to and publishes under the same version, so requiring a signature
    # per run only parked runs at a gate. A waiver is still distinguishable
    # from an approval -- `decided_by` stays null when the policy waives it.
    assert default["require_approval"] is False
    assert default["scopes"] == {"technical": True, "meaning": True, "context": True}

    count = scoped_session.session.execute(
        T("SELECT count(*) FROM helix_pulse_policies WHERE product_id = :p"),
        {"p": fresh_product},
    ).scalar()
    assert count == 0, "reading a policy created one"


def test_an_interval_policy_gets_a_due_time_derived_from_its_own_mode(
    scoped_session, a_product,
):
    saved = pulse_product.save_policy(
        scoped_session, lake_id=a_product["lake_id"],
        product_id=a_product["product_id"], actor=None,
        enabled=True, trigger_mode="interval", interval_days=2,
    )
    assert saved["next_run_at"] is not None
    delta = saved["next_run_at"] - datetime.now(timezone.utc)
    assert timedelta(days=1, hours=23) < delta < timedelta(days=2, hours=1)


def test_turning_scheduling_off_clears_the_due_time(scoped_session, a_product):
    """A due time that survived the switch would fire once more, unattended,
    after somebody had explicitly turned scheduling off."""
    pulse_product.save_policy(
        scoped_session, lake_id=a_product["lake_id"],
        product_id=a_product["product_id"], actor=None,
        enabled=True, trigger_mode="interval", interval_days=2,
    )
    off = pulse_product.save_policy(
        scoped_session, lake_id=a_product["lake_id"],
        product_id=a_product["product_id"], actor=None,
        enabled=False,
    )
    assert off["next_run_at"] is None

    stored = scoped_session.session.execute(
        T("SELECT next_run_at FROM helix_pulse_policies WHERE product_id = :p"),
        {"p": a_product["product_id"]},
    ).scalar()
    assert stored is None, "the database still holds a due time for a disabled policy"


def test_switching_to_manual_clears_the_interval_it_no_longer_honours(
    scoped_session, a_product,
):
    pulse_product.save_policy(
        scoped_session, lake_id=a_product["lake_id"],
        product_id=a_product["product_id"], actor=None,
        enabled=True, trigger_mode="interval", interval_days=7,
    )
    pulse_product.save_policy(
        scoped_session, lake_id=a_product["lake_id"],
        product_id=a_product["product_id"], actor=None,
        trigger_mode="manual",
    )
    stored = scoped_session.session.execute(
        T("SELECT trigger_mode, interval_days, next_run_at "
          "  FROM helix_pulse_policies WHERE product_id = :p"),
        {"p": a_product["product_id"]},
    ).mappings().first()
    assert stored["trigger_mode"] == "manual"
    assert stored["interval_days"] is None, (
        "an interval the UI would show and nothing would honour"
    )
    assert stored["next_run_at"] is None


def test_a_schedule_that_could_never_fire_is_refused_by_the_database(
    scoped_session, a_product,
):
    """An `interval` policy with no interval silently never fires. Refused at
    the door rather than discovered by nothing happening for a week."""
    with pytest.raises(Exception) as caught:
        scoped_session.session.execute(
            T(
                """
                INSERT INTO helix_pulse_policies
                    (org_id, lake_id, product_id, enabled, trigger_mode)
                VALUES (helix_current_org(), :l, :p, true, 'interval')
                """
            ),
            {"l": a_product["lake_id"], "p": uuid.uuid4()},
        )
    assert "interval_set" in str(caught.value)
    scoped_session.session.rollback()


# --------------------------------------------------------------------------- #
#  Runs
# --------------------------------------------------------------------------- #

def test_two_refreshes_of_one_product_cannot_be_in_flight_at_once(
    scoped_session, a_product,
):
    """The second would be deciding on a diff the first had already moved."""
    scoped_session.session.execute(
        T(
            """
            INSERT INTO helix_pulse_runs
                (org_id, lake_id, product_id, state, trigger)
            VALUES (helix_current_org(), :l, :p, 'awaiting_approval', 'manual')
            """
        ),
        {"l": a_product["lake_id"], "p": a_product["product_id"]},
    )
    with pytest.raises(Exception) as caught:
        scoped_session.session.execute(
            T(
                """
                INSERT INTO helix_pulse_runs
                    (org_id, lake_id, product_id, state, trigger)
                VALUES (helix_current_org(), :l, :p, 'running', 'manual')
                """
            ),
            {"l": a_product["lake_id"], "p": a_product["product_id"]},
        )
    assert "single_flight" in str(caught.value)
    scoped_session.session.rollback()


def test_a_terminal_run_does_not_block_the_next_one(scoped_session, a_product):
    """The guard is on work in flight, not on history."""
    for state in ("complete", "failed", "no_changes", "rejected"):
        scoped_session.session.execute(
            T(
                """
                INSERT INTO helix_pulse_runs
                    (org_id, lake_id, product_id, state, trigger, decided_by)
                VALUES (helix_current_org(), :l, :p, :s, 'manual', :who)
                """
            ),
            {"l": a_product["lake_id"], "p": a_product["product_id"],
             "s": state, "who": uuid.uuid4()},
        )
    # No exception: four terminal runs and one in flight coexist.
    scoped_session.session.execute(
        T(
            """
            INSERT INTO helix_pulse_runs
                (org_id, lake_id, product_id, state, trigger)
            VALUES (helix_current_org(), :l, :p, 'running', 'manual')
            """
        ),
        {"l": a_product["lake_id"], "p": a_product["product_id"]},
    )


def test_the_watermark_only_advances_on_a_run_that_stands_behind_its_answer(
    scoped_session, a_product,
):
    """A failed run has not answered the changes it saw.

    Moving the watermark past them would lose them permanently — the failure
    would be silent and the product quietly stale.
    """
    old = datetime.now(timezone.utc) - timedelta(days=5)
    new = datetime.now(timezone.utc)

    scoped_session.session.execute(
        T(
            """
            INSERT INTO helix_pulse_runs
                (org_id, lake_id, product_id, state, trigger, watermark,
                 decided_by)
            VALUES (helix_current_org(), :l, :p, 'complete', 'manual', :w, :who)
            """
        ),
        {"l": a_product["lake_id"], "p": a_product["product_id"], "w": old,
         "who": uuid.uuid4()},
    )
    scoped_session.session.execute(
        T(
            """
            INSERT INTO helix_pulse_runs
                (org_id, lake_id, product_id, state, trigger, watermark)
            VALUES (helix_current_org(), :l, :p, 'failed', 'manual', :w)
            """
        ),
        {"l": a_product["lake_id"], "p": a_product["product_id"], "w": new},
    )

    mark = pulse_product.watermark_for(
        scoped_session, product_id=a_product["product_id"]
    )
    assert mark is not None
    assert abs((mark - old).total_seconds()) < 2, (
        "the watermark moved past changes a failed run never answered"
    )


def test_a_run_awaiting_approval_is_not_swept_again(scoped_session, a_product):
    """A sweep that errors every minute over a product waiting for a person is
    a log nobody reads."""
    pulse_product.save_policy(
        scoped_session, lake_id=a_product["lake_id"],
        product_id=a_product["product_id"], actor=None,
        # `min_stage="draft"` so THIS test measures the in-flight guard and
        # nothing else. With the default the stage gate would also exclude a
        # draft product, and the test would pass for the wrong reason.
        enabled=True, trigger_mode="interval", interval_days=1, min_stage="draft",
    )
    scoped_session.session.execute(
        T("UPDATE helix_pulse_policies SET next_run_at = now() - interval '1 hour'"
          " WHERE product_id = :p"),
        {"p": a_product["product_id"]},
    )
    assert any(
        d["product_id"] == a_product["product_id"]
        for d in pulse_refresh.due_policies(scoped_session)
    ), "a policy past its due time was not due"

    scoped_session.session.execute(
        T(
            """
            INSERT INTO helix_pulse_runs
                (org_id, lake_id, product_id, state, trigger)
            VALUES (helix_current_org(), :l, :p, 'awaiting_approval', 'interval')
            """
        ),
        {"l": a_product["lake_id"], "p": a_product["product_id"]},
    )
    assert not any(
        d["product_id"] == a_product["product_id"]
        for d in pulse_refresh.due_policies(scoped_session)
    ), "a product with a run awaiting approval was swept again"


def test_manual_and_api_policies_are_never_swept(scoped_session, a_product):
    """They have no schedule. Giving them one would fire work nobody asked for."""
    for mode in ("manual", "api"):
        pulse_product.save_policy(
            scoped_session, lake_id=a_product["lake_id"],
            product_id=a_product["product_id"], actor=None,
            enabled=True, trigger_mode=mode, min_stage="draft",
        )
        scoped_session.session.execute(
            T("UPDATE helix_pulse_policies SET next_run_at = now() - interval '1 day'"
              " WHERE product_id = :p"),
            {"p": a_product["product_id"]},
        )
        due = [d["product_id"] for d in pulse_refresh.due_policies(scoped_session)]
        assert a_product["product_id"] not in due, (
            f"a {mode} policy was swept"
        )


# --------------------------------------------------------------------------- #
#  The promise
# --------------------------------------------------------------------------- #

def test_a_refresh_cuts_no_version(scoped_session, a_product):
    """THE PROMISE THAT MAKES UNATTENDED REFRESH SAFE.

    A version is a freeze — something a consumer pins to. A refresh is the same
    version with newer content underneath, which is the whole reason it is
    allowed to happen on a timer. If any of this ever writes
    `helix_product_versions`, an unattended schedule starts minting releases.
    """
    before = scoped_session.session.execute(
        T("SELECT count(*) FROM helix_product_versions WHERE product_id = :p"),
        {"p": a_product["product_id"]},
    ).scalar()

    run_id = scoped_session.session.execute(
        T(
            """
            INSERT INTO helix_pulse_runs
                (org_id, lake_id, product_id, state, trigger, generation_before)
            VALUES (helix_current_org(), :l, :p, 'awaiting_approval', 'manual', 0)
            RETURNING id
            """
        ),
        {"l": a_product["lake_id"], "p": a_product["product_id"]},
    ).scalar()

    pulse_refresh.apply_run(scoped_session, run_id=run_id, actor=uuid.uuid4())

    after = scoped_session.session.execute(
        T("SELECT count(*) FROM helix_product_versions WHERE product_id = :p"),
        {"p": a_product["product_id"]},
    ).scalar()
    assert after == before, "a Pulse refresh cut a version"


def test_the_source_of_the_module_never_writes_the_versions_table():
    """Belt and braces, and it catches the case the runtime test cannot: a
    branch that only fires on a schedule nobody exercised."""
    from pathlib import Path

    for name in ("product.py", "refresh.py"):
        source = (Path(__file__).resolve().parents[2]
                  / "app" / "pulse" / name).read_text(encoding="utf-8")
        body = "\n".join(
            line for line in source.splitlines()
            if not line.lstrip().startswith("#")
        )
        assert "INSERT INTO helix_product_versions" not in body
        assert "UPDATE helix_product_versions" not in body


# --------------------------------------------------------------------------- #
#  The stage gate — stored, displayed, and for a while not enforced
# --------------------------------------------------------------------------- #

def test_the_stage_gate_refuses_a_product_that_is_not_far_enough_along(
    scoped_session, a_product,
):
    """`min_stage` was a column, an API field and a default that nothing read.

    A setting that is saved, shown and ignored is worse than one that does not
    exist, because somebody relies on it: a policy saying "only once this is in
    UAT" refreshed a draft on the first tick.
    """
    pulse_product.save_policy(
        scoped_session, lake_id=a_product["lake_id"],
        product_id=a_product["product_id"], actor=None,
        enabled=True, trigger_mode="manual", min_stage="prod",
    )
    stage = pulse_product.stage_of(scoped_session, product_id=a_product["product_id"])
    if stage == "prod":
        pytest.skip("This product is already in prod; nothing to refuse.")

    with pytest.raises(pulse_refresh.StageTooEarly) as caught:
        pulse_refresh.start_run(
            scoped_session, lake_id=a_product["lake_id"],
            product_id=a_product["product_id"], trigger="manual", actor=None,
        )
    # Both stages named. "Refused" without them is a dead end.
    assert stage in str(caught.value)
    assert "prod" in str(caught.value)


def test_the_stage_gate_lets_through_a_product_that_is_far_enough(
    scoped_session, a_product,
):
    pulse_product.save_policy(
        scoped_session, lake_id=a_product["lake_id"],
        product_id=a_product["product_id"], actor=None,
        enabled=True, trigger_mode="manual", min_stage="draft",
    )
    run_id = pulse_refresh.start_run(
        scoped_session, lake_id=a_product["lake_id"],
        product_id=a_product["product_id"], trigger="manual", actor=None,
    )
    assert run_id is not None


def test_the_sweep_never_picks_up_a_product_the_gate_would_refuse(
    scoped_session, a_product,
):
    """In SQL as well as in Python.

    Enforcing it only in `start_run` means the sweep starts a run, the run is
    refused, and the whole thing repeats every minute forever — a log nobody
    reads, over a product that is behaving correctly.
    """
    pulse_product.save_policy(
        scoped_session, lake_id=a_product["lake_id"],
        product_id=a_product["product_id"], actor=None,
        enabled=True, trigger_mode="interval", interval_days=1, min_stage="prod",
    )
    scoped_session.session.execute(
        T("UPDATE helix_pulse_policies SET next_run_at = now() - interval '1 hour'"
          " WHERE product_id = :p"),
        {"p": a_product["product_id"]},
    )
    stage = pulse_product.stage_of(scoped_session, product_id=a_product["product_id"])
    if stage == "prod":
        pytest.skip("This product is already in prod; the gate would allow it.")

    due = [d["product_id"] for d in pulse_refresh.due_policies(scoped_session)]
    assert a_product["product_id"] not in due, (
        "a product below its policy's minimum stage was swept, and would be "
        "refused once a minute forever"
    )


def test_the_stage_vocabulary_is_the_one_the_console_shows(scoped_session, a_product):
    """`uat`, not `test`.

    The versions table spells that stage `test`; the release console labels it
    UAT and its filter says UAT. A steward asking for "refresh once it is in
    UAT" should not have to type the storage spelling, and exactly one function
    should know they differ.
    """
    assert pulse_product.STAGES == ("draft", "dev", "uat", "prod")

    saved = pulse_product.save_policy(
        scoped_session, lake_id=a_product["lake_id"],
        product_id=a_product["product_id"], actor=None, min_stage="uat",
    )
    assert saved["min_stage"] == "uat"

    stage = pulse_product.stage_of(scoped_session, product_id=a_product["product_id"])
    assert stage in pulse_product.STAGES, f"{stage!r} is not a stage the UI shows"


def test_an_unknown_stage_permits_rather_than_blocks():
    """A vocabulary change elsewhere must not silently stop every schedule."""
    assert pulse_product.stage_permits(current="something-new", minimum="uat")
    assert pulse_product.stage_permits(current="uat", minimum="something-new")
    # And the real comparison still holds.
    assert pulse_product.stage_permits(current="prod", minimum="uat")
    assert not pulse_product.stage_permits(current="dev", minimum="uat")


# --------------------------------------------------------------------------- #
#  Driven stages report through their JOB ROW, not through exceptions
# --------------------------------------------------------------------------- #

@pytest.fixture()
def driven_job(scoped_session, a_product):
    """A committed `helix_jobs` row, removed afterwards.

    COMMITTED because `_require_completed` opens its OWN session to read the
    row — that is the point of it, since the child job is written by code this
    run does not share a transaction with. An uncommitted row would be
    invisible and the test would pass on a missing job instead of a failed one.

    Committing means the enclosing rollback cannot clean up, so the fixture
    does. Without it these rows outlive the test and collide with
    `uq_helix_jobs_build_single_flight` — the next test to create a build for
    the same product fails on a row a previous test left behind.
    """
    created: list = []

    def make(**fields) -> "uuid.UUID":
        columns = ", ".join(fields)
        values = ", ".join(f":{k}" for k in fields)
        job_id = scoped_session.session.execute(
            T(
                f"""
                INSERT INTO helix_jobs
                    (org_id, lake_id, product_id, last_event_seq, data_class,
                     {columns})
                VALUES (helix_current_org(), :l, :p, 0, 'operational_metadata',
                     {values})
                RETURNING id
                """
            ),
            {"l": a_product["lake_id"], "p": a_product["product_id"], **fields},
        ).scalar()
        scoped_session.session.commit()
        scoped_session.renew_context()
        created.append(job_id)
        return job_id

    try:
        yield make
    finally:
        for job_id in created:
            scoped_session.session.execute(
                T("DELETE FROM helix_jobs WHERE id = :j"), {"j": job_id},
            )
        scoped_session.session.commit()
        scoped_session.renew_context()


def test_a_failed_child_job_is_not_reported_as_a_finished_stage(scoped_session, driven_job):
    """`run_build` writes `state = 'failed'` and RETURNS NORMALLY.

    Its real caller is a worker that already owns the row, so it has no reason
    to raise. Pulse drives it directly, so `except Exception` catches nothing —
    and a refresh over a genuine schema change narrated

        stage_start  technical:rebuild
        stage_done   technical:rebuild
        awaiting_approval

    while the job row said `failed — autopilot.plan.empty`, no concept was
    written, and a reviewer was asked to approve a rebuild that never happened.
    """
    from app.db.session import Principal

    job_id = driven_job(
        kind="build", state="failed", phase="PLAN",
        error="autopilot.plan.empty: A plan with no items cannot be approved.",
    )
    principal = Principal(user_id=None, org_id=scoped_session.org_id)
    with pytest.raises(pulse_refresh.StageFailed) as caught:
        pulse_refresh._require_completed(
            principal, job_id=job_id, stage="technical:rebuild",
        )
    assert "plan.empty" in str(caught.value), (
        "the child's own error must survive into the Pulse run"
    )


def test_a_blocked_child_job_is_a_question_not_a_failure(scoped_session, driven_job):
    """A rebuild pauses at MEDIATE to ask whether two columns are one identity.

    A schedule has nobody standing there to answer, so the run stops — but
    `failed` reads as a defect and sends the reader to a log. `blocked` says
    somebody is needed, and carries how many answers.
    """
    import uuid as _uuid
    from app.db.session import Principal

    job_id = driven_job(
        kind="build", state="blocked", phase="MEDIATE",
        blocked_reason="Unresolved cross-source identity questions",
        checkpoint_id=_uuid.uuid4(),
    )
    principal = Principal(user_id=None, org_id=scoped_session.org_id)
    with pytest.raises(pulse_refresh.StageBlocked) as caught:
        pulse_refresh._require_completed(
            principal, job_id=job_id, stage="technical:rebuild",
        )
    assert "identity" in str(caught.value).lower()


def test_a_completed_child_job_passes(scoped_session, driven_job):
    """The guard must not turn every stage into a failure."""
    from app.db.session import Principal

    job_id = driven_job(kind="build", state="completed", phase="INDEX")
    principal = Principal(user_id=None, org_id=scoped_session.org_id)
    pulse_refresh._require_completed(
        principal, job_id=job_id, stage="technical:rebuild",
    )  # no exception


def test_a_driven_build_is_told_which_sources_to_compile(scoped_session, a_product):
    """`stages.plan` reads `connection_ids` out of the job payload.

    A job created without them drafts a composition plan from nothing, and the
    build dies at PLAN with `autopilot.plan.empty` — which is exactly what the
    first real refresh over a real schema change did. The payload is part of the
    contract, not decoration.
    """
    connection = scoped_session.session.execute(
        T("SELECT id FROM helix_connections WHERE org_id = helix_current_org()"
          " LIMIT 1")
    ).scalar()
    if connection is None:
        pytest.skip("No connection in this organisation.")

    job_id = pulse_refresh._child_job(
        scoped_session, kind="build", phase="PROFILE",
        lake_id=a_product["lake_id"], product_id=a_product["product_id"],
        actor=uuid.uuid4(), connection_ids=[connection],
    )
    payload = scoped_session.session.execute(
        T("SELECT payload FROM helix_jobs WHERE id = :j"), {"j": job_id},
    ).scalar()
    assert payload.get("connection_ids") == [str(connection)], (
        "the build was given no sources, so its plan would have no items"
    )


def test_a_scheduled_rebuild_still_records_who_owns_its_thread(scoped_session,
                                                               a_product):
    """`stages.plan` refuses a build with no acting user, and says why.

    The Autopilot thread it drafts into records who opened the conversation, and
    that column is NOT NULL deliberately. A scheduled run has no signed-in user,
    so it inherits one — a real person who took a real decision about this
    product, never a machine id nobody could be asked about.
    """
    who = uuid.uuid4()
    pulse_product.save_policy(
        scoped_session, lake_id=a_product["lake_id"],
        product_id=a_product["product_id"], actor=who, enabled=False,
    )
    owner = pulse_refresh._thread_owner(
        scoped_session, product_id=a_product["product_id"], actor=None,
    )
    assert owner == who, (
        "an unattended rebuild had no owner for the thread it opens"
    )


def test_an_already_blocked_build_is_reported_as_blocked_not_as_a_collision(
    scoped_session, a_product, driven_job,
):
    """`uq_helix_jobs_build_single_flight` is right; the error it gives is not.

    A refresh whose previous rebuild is sitting at MEDIATE tried to create a
    second build and got a UniqueViolation, which reached the narration as a
    wall of SQL. The truth is simpler and actionable: the last one is still
    waiting on answers nobody has given.
    """
    driven_job(kind="build", state="blocked", phase="MEDIATE",
               blocked_reason="Unresolved cross-source identity questions",
               checkpoint_id=uuid.uuid4())

    with pytest.raises(pulse_refresh.StageBlocked) as caught:
        pulse_refresh._child_job(
            scoped_session, kind="build", phase="PROFILE",
            lake_id=a_product["lake_id"], product_id=a_product["product_id"],
            actor=uuid.uuid4(), connection_ids=[],
        )
    assert "identity" in str(caught.value).lower()
    assert "duplicate key" not in str(caught.value)


def test_a_running_build_refuses_a_second_one_by_name(scoped_session, a_product,
                                                      driven_job):
    driven_job(kind="build", state="running", phase="COMPILE")
    with pytest.raises(pulse_refresh.StageFailed) as caught:
        pulse_refresh._child_job(
            scoped_session, kind="build", phase="PROFILE",
            lake_id=a_product["lake_id"], product_id=a_product["product_id"],
            actor=uuid.uuid4(), connection_ids=[],
        )
    assert "already running" in str(caught.value)
    assert "same layer twice" in str(caught.value)


class TestWherePulseAppliesIsNotASetting:
    """Where a refresh applies is the release console's answer.

    It was a per-product control on the Pulse tab — "only refresh from", four
    buttons — asking an operator to restate something the console already knows.
    Two answers to one question is one answer too many: a policy left at `dev`
    while the product sat in UAT refreshed against a stage nobody was releasing
    from, and nothing on the Operations page said it would.
    """

    def test_a_client_cannot_set_the_floor(self):
        """Removed from the request body, not merely hidden on the screen.

        A field taken off a form but still accepted by the API is a setting that
        anyone with curl can put back into a state the UI can no longer show or
        correct — which is the hidden-setting problem with an extra step.
        """
        from app.api.pulse_routes import PulsePolicyBody

        assert "min_stage" not in PulsePolicyBody.model_fields

        # And pydantic drops it silently rather than raising, so the assertion
        # that matters is that it does not reach `save_policy`.
        body = PulsePolicyBody.model_validate({"enabled": True, "min_stage": "prod"})
        assert "min_stage" not in body.model_dump(exclude_unset=True)

    def test_a_product_with_no_policy_is_gated_at_release(self):
        """The default is the rule. `dev` here meant a brand-new policy would
        refresh a product nobody had released."""
        import uuid as _uuid

        from app.pulse import product as pulse_product

        policy = pulse_product.default_policy(_uuid.uuid4(), _uuid.uuid4())
        assert policy["min_stage"] == pulse_product.RELEASED
        assert pulse_product.RELEASED == "uat"

    def test_the_floor_still_refuses_below_it(self, scoped_session):
        """The gate itself is unchanged — only who chooses it. A rule nothing
        enforces is the defect this replaced, not an improvement on it."""
        from app.pulse import product as pulse_product

        assert pulse_product.stage_permits(current="uat", minimum=pulse_product.RELEASED)
        assert pulse_product.stage_permits(current="prod", minimum=pulse_product.RELEASED)
        assert not pulse_product.stage_permits(current="dev", minimum=pulse_product.RELEASED)
        assert not pulse_product.stage_permits(current="draft", minimum=pulse_product.RELEASED)


#: Both values `helix_product_versions.stage` permits below prod.
STAGE_SPELLINGS = ["test", "uat"]


@pytest.mark.parametrize("spelling", STAGE_SPELLINGS)
def test_a_uat_version_is_recognised_under_either_spelling(
    scoped_session, spelling,
):
    """`helix_product_versions.stage` permits BOTH 'test' and 'uat'.

    Its CHECK constraint is ('test','uat','prod') and real rows exist under each
    of the first two, but `stage_of` matched only 'test'. A product released to
    UAT through the console -- which writes 'uat' -- therefore still derived as
    'draft', and its Pulse policy refused every run naming a stage the console
    did not agree with.

    Nothing errored. Refusing a draft is correct behaviour, so the entire
    symptom was a refresh that never happened. Measured on HR Transform, whose
    single version is spelled 'uat' and which sat at 'draft' here until fixed.

    Parameterised over both spellings deliberately: pinning only 'uat' would let
    somebody "fix" this by swapping one literal for the other and reintroduce
    the bug from the opposite side.

    THIS FIXTURE IS ITS OWN, not `a_product`. That one takes the first context
    product in the table with no org filter, and under a superuser connection
    RLS does not narrow it -- so it can hand back a product belonging to a
    different org than the session, which only shows up on a write, as a
    composite-foreign-key violation on (org_id, product_id).
    """
    org = scoped_session.principal.org_id
    row = scoped_session.session.execute(
        T("""SELECT id AS product_id, lake_id FROM helix_context_products
              WHERE org_id = CAST(:o AS uuid) LIMIT 1"""),
        {"o": str(org)},
    ).mappings().first()
    if row is None:
        pytest.skip("No context product in this session's own org.")

    product_id, lake_id = row["product_id"], row["lake_id"]
    if pulse_product.stage_of(scoped_session, product_id=product_id) in ("prod", "dev"):
        pytest.skip("This product already derives past draft; nothing to add.")

    scoped_session.session.execute(
        T("""
            INSERT INTO helix_product_versions
                        (id, org_id, lake_id, product_id, version, stage,
                         created_at)
                 VALUES (gen_random_uuid(), CAST(:o AS uuid), CAST(:l AS uuid),
                         CAST(:p AS uuid), :v, :s, now())
        """),
        # `helix_version_t` is a domain: CHECK (VALUE ~ '^v[0-9]+$').
        {"o": str(org), "l": str(lake_id), "p": str(product_id),
         "v": f"v{9000 + STAGE_SPELLINGS.index(spelling)}", "s": spelling},
    )
    assert pulse_product.stage_of(
        scoped_session, product_id=product_id) == "uat", (
        f"a version spelled {spelling!r} did not derive as UAT"
    )
