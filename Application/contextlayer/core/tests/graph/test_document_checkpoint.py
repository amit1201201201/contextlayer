"""A long document build must survive one bad document, and resume.

**The gap.** Document ingestion was a plain loop in one transaction. Two
consequences, both of which get worse the larger the corpus:

* **No isolation.** The READ was guarded, so an unreadable PDF became a concept
  that said so. The WRITES were not — and on PostgreSQL a raised statement
  aborts the whole transaction, so a failure while storing document 780
  discarded the 779 that had already succeeded.
* **No resume.** Nothing recorded that a document was done, so the next attempt
  re-converted all 780. Conversion is the expensive step — OCR on a scanned page
  is seconds — so one failure cost the entire corpus again.

Both are fixed without a new table: a savepoint per document, and a checkpoint
keyed on the source's content hash — the same key Pulse uses to notice a change.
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


class TestOneBadDocumentCostsOneDocument:
    def test_each_document_is_ingested_under_a_savepoint(self):
        """The drain moved out of `extract` into `_drain_documents` when
        conversion became durable queued work; the savepoint moved with it and
        is still what keeps a storage failure from discarding every document
        that already succeeded."""
        from app.graph import compile_stages

        body = _body(compile_stages._drain_documents)
        i = body.index("_ingest_document(")
        assert "keep_going" in body[max(0, i - 400):i], (
            "the savepoint must wrap the ingest, not follow it"
        )

    def test_the_savepoint_covers_the_writes_not_just_the_read(self):
        """`_ingest_document` guards its own READ. The concept write and the
        passage write are outside that guard, and they are what took the stage
        down."""
        from app.graph import compile_stages

        src = _body(compile_stages._ingest_document)
        assert "write_concept(" in src and "replace_passages(" in src
        # Neither write is individually guarded inside the function — the
        # caller's savepoint is what contains them, TOGETHER, so a passage
        # failure also rolls back its concept.
        i = src.index("replace_passages(")
        assert "keep_going" not in src[:i], (
            "a passage failure must roll back its own concept too, or the "
            "document is left silently uncitable"
        )

    def test_a_failed_document_is_announced(self):
        """A build that quietly drops a document the plan promised reads as
        success. Now it also distinguishes a RETRY from a final failure — the
        two need different reactions from whoever is watching."""
        from app.graph import compile_stages

        body = _body(compile_stages._drain_documents)
        assert "document_failed" in body
        assert "document_retrying" in body


class TestTheResumeCheckpoint:
    def test_the_checkpoint_is_consulted_before_the_expensive_path(self):
        """Checked at DRAIN time rather than at enqueue: an unchanged document
        then costs one indexed lookup instead of an OCR pass, which is the
        whole point of it."""
        from app.graph import compile_stages

        body = _body(compile_stages._drain_documents)
        assert body.index("_already_ingested(") < body.index("_ingest_document(")

    def test_a_skip_is_announced_rather_than_silent(self):
        """A document that was skipped and one that was re-read must not look
        the same in the build log."""
        from app.graph import compile_stages

        assert "document_unchanged" in _body(compile_stages._drain_documents)

    def test_a_skipped_document_still_counts_as_created(self):
        """It is present in the product. Omitting it from the result would make
        the second build report a smaller corpus than the first."""
        from app.graph import compile_stages

        body = _body(compile_stages._drain_documents)
        i = body.index("_already_ingested(")
        window = body[i:i + 400]
        assert "created.append" in window

    def test_no_hash_means_never_skip(self):
        """Without a hash there is no evidence the stored version matches the
        source, and skipping would freeze a stale document into every future
        build."""
        from app.graph import compile_stages

        assert "if not content_hash" in _body(compile_stages._already_ingested)

    def test_existence_alone_does_not_count_as_done(self):
        """A rewritten file has the same path and different bytes — precisely
        the case that must NOT be skipped."""
        from app.graph import compile_stages

        assert "content_hash' = :hash" in _body(compile_stages._already_ingested)

    def test_a_document_with_no_passages_is_not_considered_done(self):
        """The unreadable-document path writes a concept with no passages.
        Treating that as done would make a transient failure permanent: every
        later build would skip the document that failed once."""
        from app.graph import compile_stages

        body = _body(compile_stages._already_ingested)
        assert "helix_passages" in body and "EXISTS" in body

    def test_a_draft_concept_is_not_considered_done(self):
        """`draft` is what the unreadable path writes."""
        from app.graph import compile_stages

        assert "lifecycle <> 'draft'" in _body(compile_stages._already_ingested)

    def test_the_checkpoint_is_layer_exact_not_overlay(self):
        """A lake-shared document must not satisfy a product's checkpoint —
        the product would skip work it never did and ship a bundle whose
        passages belong to another layer."""
        from app.graph import compile_stages

        assert "product_id IS NOT DISTINCT FROM :prod" in _body(
            compile_stages._already_ingested)

    def test_only_the_live_version_counts(self):
        from app.graph import compile_stages

        assert "recorded_to IS NULL" in _body(compile_stages._already_ingested)


class TestTheKeyIsActuallyRecorded:
    def test_the_ingest_writes_the_hash_it_will_later_read(self):
        """A checkpoint that reads a field nothing writes never fires, and the
        resume silently does nothing — the failure mode being a build that is
        just as slow as before, with no error to explain it."""
        from app.graph import compile_stages

        # `ast.unparse` normalises quotes, so match the key without them.
        assert "content_hash" in _body(compile_stages._ingest_document)

    def test_the_hash_comes_from_discovery(self):
        """`content_hash` is what the connector fingerprinted. Recomputing it
        here would compare the stored document against a different measurement
        than the one Pulse uses to raise a change."""
        from app.graph import compile_stages

        src = _body(compile_stages.extract)
        assert "content_hash" in src

    def test_discovery_selects_the_column(self):
        from app.graph import compile_stages

        assert "content_hash" in _body(compile_stages.extract)
