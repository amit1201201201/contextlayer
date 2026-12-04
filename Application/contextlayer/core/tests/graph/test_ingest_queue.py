"""Documents as durable work, and retry that knows what is worth retrying.

Conversion was an inline `for obj in objects` loop. `keep_going` gave it
isolation — one bad document stopped costing the whole stage — but isolation is
neither durability nor retry:

* a transient failure on document 400 of 1,000 lost that document for the entire
  build, indistinguishable afterwards from a genuinely corrupt file;
* nothing recorded which documents failed, how many times, or why;
* a crash mid-corpus left no per-file position at all.

**The `transient` / `permanent` split is the design, not a severity label.** It
decides whether the platform spends money again. Getting it backwards is
expensive in both directions: treat everything as permanent and a blip loses a
document; treat everything as transient and a corrupt scan burns three OCR
passes before being lost anyway.
"""

from __future__ import annotations

import ast
import inspect
import textwrap


def _body(fn) -> str:
    src = textwrap.dedent(inspect.getsource(fn))
    tree = ast.parse(src)
    node = tree.body[0]
    if (node.body and isinstance(node.body[0], ast.Expr)
            and isinstance(node.body[0].value, ast.Constant)
            and isinstance(node.body[0].value.value, str)):
        node.body = node.body[1:]
    return ast.unparse(tree)


class TestFailureClassification:
    def test_a_format_this_build_cannot_read_is_permanent(self):
        """Re-reading it has a known outcome and costs OCR time to reach it."""
        from app.graph.ingest_queue import classify_failure

        assert classify_failure(extraction="unsupported") == "permanent"

    def test_an_oversized_file_is_permanent(self):
        from app.graph.ingest_queue import classify_failure

        assert classify_failure(extraction="too_large") == "permanent"

    def test_a_vanished_file_is_permanent(self):
        from app.graph.ingest_queue import classify_failure

        assert classify_failure(extraction="missing") == "permanent"

    def test_a_timeout_is_transient(self):
        from app.graph.ingest_queue import classify_failure

        assert classify_failure(exc=TimeoutError("slow share")) == "transient"

    def test_a_dropped_connection_is_transient(self):
        from app.graph.ingest_queue import classify_failure

        assert classify_failure(exc=ConnectionError("reset")) == "transient"

    def test_an_os_error_is_transient(self):
        """A share that vanished, a handle that closed, a disk briefly busy —
        the most common shape of a recoverable ingest failure."""
        from app.graph.ingest_queue import classify_failure

        assert classify_failure(exc=OSError("device busy")) == "transient"

    def test_an_unknown_converter_outcome_defaults_to_permanent(self):
        """A converter that refused a file made a decision ABOUT that file."""
        from app.graph.ingest_queue import classify_failure

        assert classify_failure(extraction="something_new") == "permanent"

    def test_an_unknown_exception_defaults_to_transient(self):
        """Deliberately the opposite default. An exception nobody anticipated is
        more often infrastructure than content, and losing a readable document
        to one is worse than paying for one extra attempt."""
        from app.graph.ingest_queue import classify_failure

        assert classify_failure(exc=RuntimeError("???")) == "transient"

    def test_the_two_defaults_are_genuinely_opposite(self):
        """Stated as a property, because a later edit that "tidies" them into
        agreement would silently break one of the two cases."""
        from app.graph.ingest_queue import classify_failure

        assert classify_failure(extraction="x") != classify_failure(exc=Exception())


class TestRetryPolicy:
    def test_a_permanent_failure_is_never_retried(self):
        from app.graph import ingest_queue

        body = _body(ingest_queue.failed)
        i = body.index("if kind == 'permanent'")
        assert "'failed'" in body[i:i + 120]

    def test_a_transient_failure_with_attempts_left_goes_back_to_pending(self):
        from app.graph import ingest_queue

        assert "'pending'" in _body(ingest_queue.failed)

    def test_out_of_attempts_is_dead_not_failed(self):
        """Different words on purpose: `failed` means the document cannot be
        read, `dead` means the platform stopped trying. An operator replaying a
        batch wants exactly the second set."""
        from app.graph import ingest_queue

        body = _body(ingest_queue.failed)
        assert "'dead'" in body
        assert "attempts >= max_attempts" in body

    def test_the_attempt_budget_is_small(self):
        """A share unavailable for a third attempt is unavailable; a fourth try
        is the build punishing itself."""
        from app.graph.ingest_queue import MAX_ATTEMPTS

        assert 1 < MAX_ATTEMPTS <= 5

    def test_attempts_increment_on_claim_not_on_failure(self):
        """A process that dies mid-document must still have spent an attempt,
        or a document that crashes the worker is retried forever."""
        from app.graph import ingest_queue

        assert "attempts = i.attempts + 1" in _body(ingest_queue.claim)


class TestDurability:
    def test_the_claim_uses_skip_locked(self):
        """A claim that is correct only because nothing else claims is a claim
        that breaks silently the day something does."""
        from app.graph import ingest_queue

        assert "FOR UPDATE SKIP LOCKED" in _body(ingest_queue.claim)

    def test_an_expired_lease_is_reclaimable(self):
        """This is what makes the queue survive a crash. A process that died
        mid-file left the item `running` forever; the next run would skip it as
        in-progress and the document would be silently absent from a build that
        reported success."""
        from app.graph import ingest_queue

        body = _body(ingest_queue.reclaim_expired)
        assert "state = 'running'" in body
        assert "lease_expires_at < now()" in body

    def test_the_drain_reclaims_before_it_claims(self):
        from app.graph import compile_stages

        body = _body(compile_stages._drain_documents)
        assert body.index("reclaim_expired(") < body.index("claim(")

    def test_enqueue_is_idempotent(self):
        """A re-run must not enqueue a second copy of every document and
        re-convert the whole corpus."""
        from app.graph import ingest_queue

        assert "ON CONFLICT" in _body(ingest_queue.enqueue)

    def test_a_changed_file_becomes_work_again(self):
        """Without this a document that finished in an earlier run would stay
        `done` after its bytes moved, and the build would report a corpus it had
        not re-read."""
        from app.graph import ingest_queue

        body = _body(ingest_queue.enqueue)
        assert "IS DISTINCT FROM EXCLUDED.content_hash" in body
        assert "attempts = CASE" in body

    def test_the_unique_index_tolerates_a_null_job(self):
        """`job_id` is nullable, and PostgreSQL would otherwise treat every
        manual-path row as unique — enqueuing a second copy of every document
        on each run."""
        import pathlib

        mig = pathlib.Path(
            "alembic/versions/20260816_0037_document_ingest_items.py"
        ).read_text(encoding="utf-8")
        assert "NULLS NOT DISTINCT" in mig


class TestTheDrainReplacesTheLoop:
    def test_extract_no_longer_converts_inline(self):
        from app.graph import compile_stages

        body = _body(compile_stages.extract)
        assert "_ingest_document(" not in body
        assert "_drain_documents(" in body

    def test_the_checkpoint_still_applies(self):
        """An unchanged document must cost one indexed lookup, not an OCR
        pass."""
        from app.graph import compile_stages

        assert "_already_ingested(" in _body(compile_stages._drain_documents)

    def test_the_savepoint_survived_the_move(self):
        """On PostgreSQL a raised statement aborts the whole transaction, so
        without it a storage failure would discard every document that already
        succeeded — and take the queue's own bookkeeping with it."""
        from app.graph import compile_stages

        assert "keep_going(" in _body(compile_stages._drain_documents)

    def test_a_retry_and_a_final_failure_read_differently(self):
        from app.graph import compile_stages

        body = _body(compile_stages._drain_documents)
        assert "document_retrying" in body and "document_failed" in body

    def test_the_run_is_reported(self):
        from app.graph import compile_stages

        body = _body(compile_stages._drain_documents)
        assert "ingest_queue.report(" in body
        assert "documents_done" in body

    def test_unreadable_documents_are_named(self):
        """A count with no names is a number nobody can act on."""
        from app.graph import compile_stages

        assert "documents_unreadable" in _body(compile_stages._drain_documents)

    def test_items_belong_to_the_run(self):
        """So a build reports what ITS documents did rather than every document
        the connection has ever contributed."""
        from app.graph.compile_stages import CompileScope

        assert "job_id" in CompileScope.__dataclass_fields__

    def test_the_build_path_supplies_it(self):
        from app.autopilot import runner

        assert "job_id=job_id" in inspect.getsource(runner)


class TestTheReportDistinguishesTheTwoOutcomes:
    def test_failed_and_dead_are_counted_apart(self):
        """One is a document to fix, the other is a batch to replay."""
        from app.graph import ingest_queue

        body = _body(ingest_queue.report)
        assert "'failed'" in body and "'dead'" in body

    def test_retries_are_counted(self):
        """A build that succeeded after three retries and one that sailed
        through are not the same build."""
        from app.graph import ingest_queue

        assert "attempts > 1" in _body(ingest_queue.report)

    def test_the_problem_list_is_bounded(self):
        from app.graph import ingest_queue

        assert "LIMIT 20" in _body(ingest_queue.report)


class TestTenancy:
    def test_the_table_is_rls_protected(self):
        import pathlib

        mig = pathlib.Path(
            "alembic/versions/20260816_0037_document_ingest_items.py"
        ).read_text(encoding="utf-8")
        assert "helix_apply_tenancy('helix_document_ingest_items')" in mig

    def test_every_statement_is_org_scoped(self):
        from app.graph import ingest_queue

        for fn in (ingest_queue.enqueue, ingest_queue.claim, ingest_queue.succeeded,
                   ingest_queue.failed, ingest_queue.reclaim_expired,
                   ingest_queue.report, ingest_queue.outstanding):
            assert "helix_current_org()" in _body(fn), fn.__name__
