"""The job row a build writes, and the progress it reports.

A build that finishes correctly and is then recorded as a FAILURE is the worst
outcome available: the graph is intact in Neo4j, the operator is told it broke,
and the obvious remedy — run it again — costs another full pass of model calls
for nothing.

That shipped. The completion statement wrote `state = 'succeeded'`, which the
CHECK does not admit, into a `result` column that does not exist. Both are
statically checkable against the model, so neither should ever have reached a
running system, and these tests check them there.
"""

from __future__ import annotations

import inspect
import re

from sqlalchemy import CheckConstraint

from app.api import graph_build_routes as routes
from app.graph import graph_build_job as gbr
from app.models.infra import Job

#: Both halves: the route writes the job row, the handler settles it. A check
#: that looked at only one would have passed while the other was broken — which
#: is exactly how `state = 'succeeded'` reached a running system.
SOURCE = inspect.getsource(gbr) + inspect.getsource(routes)

#: Straight from the model, so widening the CHECK widens the test with it.
ALLOWED_STATES = set(
    re.findall(
        r"'([a-z]+)'",
        next(
            str(c.sqltext)
            for c in Job.__table__.constraints
            if isinstance(c, CheckConstraint) and str(c.sqltext).startswith("state IN")
        ),
    )
)
COLUMNS = {c.name for c in Job.__table__.columns}


class TestTheJobRowIsWritable:
    def test_every_state_written_is_one_the_check_admits(self) -> None:
        """`'succeeded'` is not a job state, and the database was the only thing
        that knew. It raised on the build's last statement, after the graph had
        been written, and the run was recorded as failed."""
        written = set(re.findall(r"SET state = '([a-z]+)'", SOURCE))
        assert written, "no job state written — did the completion path move?"
        assert written <= ALLOWED_STATES, written - ALLOWED_STATES

    def test_every_column_assigned_on_helix_jobs_exists(self) -> None:
        """`result` did not exist. Nothing caught it until a real build ran."""
        assigned = set()
        for stmt in re.findall(r"UPDATE helix_jobs SET (.*?)(?:WHERE|$)", SOURCE, re.S):
            assigned |= set(re.findall(r"(\w+)\s*=", stmt))
        assigned -= {"now", "helix_current_org", "CAST"}
        assert assigned, "no assignments found — did the SQL move?"
        assert assigned <= COLUMNS, assigned - COLUMNS


class TestProgress:
    def test_it_advances_across_the_phases(self) -> None:
        order = [name for name, _ in gbr._PHASE_PLAN]
        seen = [gbr._progress({"phase": p}) for p in order]
        assert seen == sorted(seen), seen
        assert seen[-1] == 1.0

    def test_a_batched_phase_moves_within_itself(self) -> None:
        """The point of the whole exercise. Enrichment is minutes of model
        calls; a bar that sat still for all of them would read as a hang."""
        early = gbr._progress({"phase": "ENRICH", "batch": 1, "of": 20})
        late = gbr._progress({"phase": "ENRICH", "batch": 19, "of": 20})
        assert early is not None and late is not None
        assert early < late

    def test_a_stage_finishing_is_not_the_build_finishing(self) -> None:
        """The bug that shipped: the bar read 100% while it was still working.

        Three modules emitted a bare `DONE` — the context stage, the records
        stage, and the orchestrator. The first arrives roughly half way through,
        mapped to 1.0, and the high-water mark then pinned the bar at 100% for
        every remaining minute of record extraction. A progress bar that reaches
        the end and keeps going is worse than none: it converts "still working"
        into "stuck", which is when people kill the run.
        """
        assert gbr._progress({"phase": "CONTEXT_DONE"}) < 1.0
        assert gbr._progress({"phase": "RECORDS_DONE"}) < 1.0
        assert gbr._progress({"phase": "DONE"}) == 1.0

    def test_a_realistic_run_only_reaches_the_end_at_the_end(self) -> None:
        """Replayed in the order the pipeline actually emits them."""
        run = [
            {"phase": "SURVEY"}, {"phase": "REPLACE"},
            {"phase": "ENRICH", "batch": 1, "of": 4},
            {"phase": "ENRICH", "batch": 4, "of": 4},
            {"phase": "RESOLVE"}, {"phase": "WRITE"}, {"phase": "CONTEXT_DONE"},
            {"phase": "RECORDS"},
            {"phase": "EXTRACT", "batch": 1, "of": 3},
            {"phase": "EXTRACT", "batch": 3, "of": 3},
            {"phase": "WRITE"},  # emitted a second time, by the records stage
            {"phase": "RECORDS_DONE"}, {"phase": "PUBLISH"}, {"phase": "DONE"},
        ]
        high, seen = 0.0, []
        for ev in run:
            pct = gbr._progress(ev)
            assert pct is not None, ev
            high = max(high, pct)          # the narrator's high-water mark
            seen.append(high)

        assert seen == sorted(seen), seen   # never retreats
        assert max(seen[:-1]) < 1.0, "reached 100% before the build was over"
        assert seen[-1] == 1.0

    def test_an_unknown_phase_reports_nothing_rather_than_zero(self) -> None:
        """A client that keeps its last value is still right. One handed 0.0
        shows the build starting over."""
        assert gbr._progress({"phase": "SOMETHING_NEW"}) is None

    def test_a_batch_counter_can_never_push_past_its_phase(self) -> None:
        """An off-by-one in a stage must not report the build complete."""
        assert gbr._progress({"phase": "ENRICH", "batch": 99, "of": 20}) < 1.0

    def test_a_zero_denominator_does_not_explode(self) -> None:
        assert gbr._progress({"phase": "ENRICH", "batch": 0, "of": 0}) is not None

    def test_only_the_orchestrator_may_emit_a_terminal_phase(self) -> None:
        """A STAGE cannot announce that the BUILD is over.

        This is the invariant the previous version of this file missed. A seam
        test that only checks "every emitted phase is planned" cannot see a
        stage emitting `DONE`, because `DONE` is planned — it is just not that
        stage's to emit. The result was a bar pinned at 100% through every
        remaining minute of extraction, and a test suite that stayed green.
        """
        from app.graph import graph_build, graph_context, graph_enrich, graph_publish

        for mod in (graph_context, graph_enrich, graph_build, graph_publish):
            emitted = set(
                re.findall(r'"phase":\s*"([A-Z_]+)"', inspect.getsource(mod))
            )
            terminal = {p for p in emitted if gbr._progress({"phase": p}) == 1.0}
            assert not terminal, (
                f"{mod.__name__} emits {terminal}, which reports the whole build "
                f"complete. Only the orchestrator may do that."
            )

    def test_every_phase_the_pipeline_emits_is_planned(self) -> None:
        """A phase missing from the plan reports `None` forever, so the bar
        freezes while the build runs on. This catches that at the seam."""
        from app.graph import (
            graph_build, graph_context, graph_enrich, graph_pipeline, graph_publish,
        )

        emitted = set()
        for mod in (graph_pipeline, graph_context, graph_enrich, graph_build,
                    graph_publish):
            emitted |= set(re.findall(r'"phase":\s*"([A-Z_]+)"', inspect.getsource(mod)))
        planned = {name for name, _ in gbr._PHASE_PLAN}
        assert emitted <= planned, emitted - planned


class TestNarration:
    def test_a_batch_event_says_where_it_is(self) -> None:
        assert "3 of 15" in gbr._say({"phase": "ENRICH", "batch": 3, "of": 15})

    def test_a_failure_carries_its_reason(self) -> None:
        said = gbr._say({"phase": "EXTRACT", "state": "failed", "why": "rate limited"})
        assert "rate limited" in said

    def test_a_phase_never_renders_as_a_bare_pipeline_token(self) -> None:
        """`RESOLVE` tells an operator nothing about whether to keep waiting."""
        for phase, _ in gbr._PHASE_PLAN:
            assert gbr._say({"phase": phase}) != phase


class TestDurability:
    """A build must outlive the process that was asked for it.

    It used to run on `BackgroundTasks`, so a deploy, a crash, or an
    `uvicorn --reload` fired by saving a file abandoned the run mid-enrichment.
    The job row stayed `running` for ever with nothing able to reclaim it, and
    the operator watched a bar that had stopped for reasons nobody could see.
    """

    def test_the_worker_can_run_a_graph_build(self) -> None:
        """Registered by kind, with the one signature every handler shares."""
        from app.jobs.worker import _handlers

        handler = _handlers().get("graph_build")
        assert handler is not None, "the worker cannot claim a graph build"
        assert set(inspect.signature(handler).parameters) == {
            "org_id", "user_id", "job_id",
        }

    def test_the_handler_needs_nothing_but_the_id(self) -> None:
        """The actual requirement durability imposes.

        A worker resuming after a restart was never in the request: no closure,
        no ContextVar, no `preferred_model`. Everything the run needs has to be
        readable from the row, so the handler must take the id and go find it.
        """
        source = inspect.getsource(gbr.run_graph_build)
        assert "FROM helix_jobs" in source
        assert 'payload.get("preferred_model")' in source

    def test_the_chosen_model_is_persisted_not_remembered(self) -> None:
        """A ContextVar does not survive into a background task, let alone
        another process. A build that quietly fell back to the org default
        would write a graph that looks fine and that nobody chose the model for."""
        assert '"preferred_model": _preferred_model()' in inspect.getsource(routes)

    def test_the_dispatch_row_is_written_with_the_job(self) -> None:
        """Same transaction, or one of two silent failures.

        A dispatch row for a job that rolled back is a worker claiming work that
        does not exist; a job with no dispatch row is work nothing will ever run.
        """
        build = inspect.getsource(routes.build_graph)
        assert "dispatch.enqueue(" in build
        enqueue_at = build.index("dispatch.enqueue(")
        commit_at = build.index("scoped.session.commit()", enqueue_at - 2000)
        assert enqueue_at < commit_at, "enqueue must precede the commit it rides on"

    def test_the_fast_path_claims_before_it_runs(self) -> None:
        """Single-flight prevents two JOBS, not two RUNS of one job.

        Without the claim, this request and a worker would both execute the same
        build — two connections writing one graph, one of them replacing the
        other's nodes mid-run.
        """
        source = inspect.getsource(routes._run_claimed)
        claim_at = source.index("claim_specific")
        run_at = source.index("run_graph_build(")
        assert claim_at < run_at

    def test_a_failed_run_releases_its_dispatch_row(self) -> None:
        """Otherwise a crash leaves the job leased until nothing reclaims it."""
        source = inspect.getsource(routes._run_claimed)
        assert "dispatch.fail(" in source
        assert "dispatch.complete(" in source

    def test_a_build_is_never_retried_behind_the_operators_back(self) -> None:
        """Record extraction is minutes of model calls and is NOT cached.

        A job that failed at PUBLISH and retried three times would spend three
        times over without anybody asking. A build follows a human freezing an
        ontology; choosing to pay for it again is the same person's call.
        """
        assert "max_attempts=1" in inspect.getsource(routes.build_graph)


class TestAFailureCarriesItsCause:
    """"See the log" is not a diagnosis.

    Both model stages already knew why a batch failed — they recorded it into
    their own `failures` list — and then emitted an event without it. The
    operator was told a stage failed and sent to a log they may not have.
    """

    def test_the_stages_pass_the_reason_into_the_event(self) -> None:
        from app.graph import graph_build, graph_enrich

        for mod in (graph_enrich, graph_build):
            source = inspect.getsource(mod)
            for call in re.findall(r'say\(\{[^}]*"state": "failed"[^}]*\}', source):
                assert '"why"' in call, f"{mod.__name__} drops the cause: {call}"

    def test_the_sentence_shows_the_cause_and_the_batch(self) -> None:
        said = gbr._say(
            {"phase": "ENRICH", "batch": 2, "of": 4,
             "state": "failed", "why": "no model is reachable"}
        )
        assert "no model is reachable" in said
        assert "2 of 4" in said

    def test_a_failure_without_a_cause_still_says_something_usable(self) -> None:
        """Defensive: an emitter that forgets must not render a bare phase."""
        assert gbr._say({"phase": "ENRICH", "state": "failed"}).strip() not in ("", "ENRICH")
