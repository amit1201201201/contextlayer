"""A build paused for a human must be finishable.

**The defect.** `/jobs/{id}:resume` re-enters the COMPILE runner: it settles the
identity questions, finishes the spine and renders the artifact. SYNTHESIZE and
INDEX belong to the build EXECUTOR, and nothing carried the job back there. So a
build that stopped at MEDIATE — the normal path for any product with two sources
— stayed in `running` forever and the product shipped with its concepts
committed and no ontology, no glossary, no metrics, no rules and no embeddings.

It reported no error. That is what makes it worth a test: the failure looked
exactly like a build that was still working.
"""
from __future__ import annotations

import inspect


class TestTheExecutorCanResume:
    def test_run_build_accepts_a_resume_point(self):
        from app.build import executor

        sig = inspect.signature(executor.run_build)
        assert "start_after" in sig.parameters
        assert sig.parameters["start_after"].default is None, (
            "resuming must be opt-in; a default would silently skip stages on a "
            "normal build"
        )

    def test_it_resumes_from_the_same_stage_list(self):
        """The order lives in one place. A second list is how the resumed path
        and the first-run path come to disagree about what a build is."""
        src = inspect.getsource(__import__(
            "app.build.executor", fromlist=["run_build"]).run_build)
        assert "STAGES" in src
        assert "names.index(start_after) + 1" in src

    def test_resuming_after_compile_runs_synthesis_and_index(self):
        from app.build.stages import STAGES

        names = [p for p, _, _ in STAGES]
        after = names[names.index("COMPILE") + 1:]
        assert after == ["SYNTHESIZE", "INDEX"], (
            f"the stages a paused build was missing are {after}; if this list "
            f"changes the resume path must still cover it"
        )

    def test_a_finished_job_is_not_advanced(self):
        """Somebody may fail or cancel a job while a pass is mid-flight.
        Writing stages onto it afterwards would resurrect it."""
        src = inspect.getsource(__import__(
            "app.build.executor", fromlist=["run_build"]).run_build)
        assert '("failed", "cancelled")' in src


class TestTheRouteContinuesTheBuild:
    def test_resume_hands_a_build_back_to_its_executor(self):
        from app.api import compile_routes

        src = inspect.getsource(compile_routes.resume_compile)
        assert "_continue_build_after_compile" in src

    def test_only_build_jobs_are_continued(self):
        """A bare compile has no stages around it; re-entering the executor for
        one would run SYNTHESIZE against a scope that never asked for it."""
        from app.api import compile_routes

        src = inspect.getsource(compile_routes._continue_build_after_compile)
        assert 'kind != "build"' in src
        assert 'start_after="COMPILE"' in src

    def test_the_job_is_put_back_to_running(self):
        """`resume` leaves it `completed` from the runner's point of view, and
        the build demonstrably is not — a status saying done while two stages
        are outstanding is the defect itself."""
        from app.api import compile_routes

        src = inspect.getsource(compile_routes._continue_build_after_compile)
        assert "state = 'running'" in src
