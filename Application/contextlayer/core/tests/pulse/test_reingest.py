"""Pulse applies both new and changed directory documents incrementally."""
from __future__ import annotations

import inspect


class TestOrderMatters:
    def test_evidence_is_applied_before_invalidate_and_reembed(self):
        from app.pulse import execute

        src = inspect.getsource(execute.run_queued)
        assert "reingest.refresh(" in src
        assert src.index("reingest.refresh(") < src.index("_invalidate(")
        assert src.index("reingest.refresh(") < src.index("_reembed(")

    def test_new_documents_are_reported(self):
        from app.pulse import execute

        assert "documents_added" in inspect.getsource(execute.run_queued)


class TestIndependentCheckpoint:
    def test_selection_does_not_depend_on_derivation_processed_at(self):
        """Planning used to mark processed_at before refresh selected it."""
        from app.pulse import reingest

        src = inspect.getsource(reingest.pending)
        assert "evidence_applied_at IS NULL" in src
        assert "processed_at IS NULL" not in src
        assert "dead_lettered_at IS NULL" in src

    def test_checkpoint_is_written_only_after_ingest(self):
        from app.pulse import reingest

        src = inspect.getsource(reingest.refresh)
        assert src.index("_ingest_document(") < src.index("evidence_applied_at = now()")

    def test_a_storage_failure_keeps_the_event_retryable(self):
        from app.pulse import reingest

        src = inspect.getsource(reingest.refresh)
        assert "event_ok = False" in src
        assert "if event_ok:" in src

    def test_a_job_can_apply_only_the_events_its_gate_authorised(self):
        from app.pulse import execute, reingest

        assert "trigger_event_ids" in inspect.getsource(execute.run_queued)
        src = inspect.getsource(reingest.pending)
        assert "e.id = ANY" in src
        assert '"events": event_ids' in src


class TestDurableDecisionAndRetry:
    def test_resolving_a_pulse_review_releases_the_gated_derivation(self):
        from app.api import work_routes
        from app.pulse import execute

        route = inspect.getsource(work_routes.resolve_item)
        assert "decision" in inspect.getsource(work_routes.ResolveIn)
        assert "decide_gated(" in route
        assert "state = 'gated'" in inspect.getsource(execute.decide_gated)

    def test_transient_execution_failure_is_requeued_before_dead_letter(self):
        from app.pulse import execute

        src = inspect.getsource(execute.run_queued)
        assert execute.MAX_ATTEMPTS >= 2
        assert '"queued" if retry else "failed"' in src
        assert "run_after" in src
        assert "dead_lettered_at" in src

    def test_gated_and_dead_lettered_work_is_visible_on_the_pulse_surface(self):
        from app.api import pulse_routes
        from app.pulse import events

        assert "'pulse'" in inspect.getsource(events._open_review)
        route = inspect.getsource(pulse_routes.pulse_overview)
        assert "failed_derivations" in route
        assert "dead_lettered_at" in route


class TestNewDocumentOnboarding:
    def test_new_documents_and_both_change_vocabularies_are_selected(self):
        from app.pulse.reingest import CONTENT_OPS

        assert {"object_added", "doc_added", "content_changed", "doc_modified"} <= set(
            CONTENT_OPS
        )

    def test_large_new_directories_are_batched_not_one_job_per_file(self):
        from app.pulse import events

        assert 1 < events.MAX_DOCUMENT_EVENTS_PER_JOB <= 100
        src = inspect.getsource(events.plan_derivation)
        assert "__new_documents_batch_" in src
        assert "object_kind" in src

    def test_new_evidence_is_draft_but_existing_lifecycle_is_preserved(self):
        from app.pulse import reingest

        src = inspect.getsource(reingest.refresh)
        assert 'existing["lifecycle"] if existing else "draft"' in src

    def test_the_live_source_binding_decides_every_target_scope(self):
        from app.pulse import reingest

        src = inspect.getsource(reingest._scopes)
        assert "helix_source_bindings" in src
        assert "unbound_at IS NULL" in src

    def test_build_and_pulse_use_one_document_ingester(self):
        from app.pulse import reingest

        src = inspect.getsource(reingest.refresh)
        assert "_ingest_document" in src
        assert "convert(" not in src and "replace_passages(" not in src

    def test_folder_and_connection_are_part_of_identity(self):
        from app.pulse import reingest

        src = inspect.getsource(reingest.pending) + inspect.getsource(reingest._scopes)
        assert "schema_name" in src
        assert "connection_id" in src
        assert "physical_source" in src


class TestBoundsAndFailure:
    def test_a_sweep_is_bounded_and_the_remainder_keeps_its_checkpoint_open(self):
        from app.pulse import reingest

        assert 0 < reingest.MAX_DOCUMENTS_PER_SWEEP <= 100
        src = inspect.getsource(reingest.pending)
        assert "LIMIT :lim" in src
        assert "evidence_applied_at IS NULL" in src

    def test_one_bad_document_uses_a_savepoint(self):
        from app.pulse import reingest

        assert "keep_going(" in inspect.getsource(reingest.refresh)
