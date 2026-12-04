"""One durable row per document, so a corpus is work rather than a loop.

Document conversion was an inline `for obj in objects` loop inside one stage
function. The only durable queue in the platform is job-granular —
`helix_jobs` + `helix_job_dispatch`, with exactly two kinds, `build` and
`synthesis` — so a thousand documents were one indivisible unit of work with no
per-file state anywhere.

Two consequences, and they compound:

* **A failure was terminal for that document.** `keep_going` rolled the
  savepoint back, logged, and the loop moved on. No attempt counter existed
  anywhere in the ingest path, so a transient network blip on document 400 lost
  that document for the whole build — indistinguishable, afterwards, from a
  genuinely corrupt file.
* **A crash lost the position.** The content-hash checkpoint means a re-run
  skips documents that finished, which is resumability; it is not a work queue,
  and it says nothing about which documents failed, how often, or why.

This table is the missing middle. It is deliberately NOT a second `helix_jobs`:
a document is not independently schedulable work — it belongs to exactly one
build and dies with it — so it carries state, attempts and a lease WITHOUT a
dispatcher of its own.

**`transient` versus `permanent` is the load-bearing column.** Retrying an
unsupported format three times is waste; retrying a timed-out network share is
the entire point. A queue that cannot tell them apart either gives up too early
or burns the build re-reading a corrupt PDF.

Revision ID: 0037_document_ingest_items
Revises: 0036_model_call_ledger
"""

from alembic import op

revision = "0037_document_ingest_items"
down_revision = "0036_model_call_ledger"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS helix_document_ingest_items (
            id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            org_id          uuid NOT NULL,

            -- WHOSE WORK THIS IS. `job_id` is nullable because a compile can be
            -- driven without a durable job row (the manual path), and refusing
            -- to record items for it would leave exactly the runs an operator is
            -- most likely to be watching with no per-file state.
            job_id          uuid,
            lake_id         uuid NOT NULL,
            product_id      uuid,

            connection_id   uuid NOT NULL,
            object_id       uuid,
            object_name     text NOT NULL,
            schema_name     text,

            -- WHAT was ingested, so a re-run can tell "already done" from
            -- "done, but the file has since changed". The same key the
            -- checkpoint in `compile_stages` uses.
            content_hash    text,

            state           text NOT NULL DEFAULT 'pending',
            attempts        integer NOT NULL DEFAULT 0,
            max_attempts    integer NOT NULL DEFAULT 3,

            -- `transient` may be retried; `permanent` may not. An unsupported
            -- format, a password-protected PDF and a file that is simply too
            -- large are facts about the document, and re-reading them is spend
            -- with a known outcome.
            failure_kind    text,
            last_error      text,

            concept_id      uuid,
            passages        integer,

            leased_by       text,
            lease_expires_at timestamptz,
            started_at      timestamptz,
            finished_at     timestamptz,

            data_class      text NOT NULL DEFAULT 'operational',
            created_at      timestamptz NOT NULL DEFAULT now(),
            updated_at      timestamptz
        );
        """
    )

    op.execute(
        """
        ALTER TABLE helix_document_ingest_items
            DROP CONSTRAINT IF EXISTS ck_helix_document_ingest_items_state;
        ALTER TABLE helix_document_ingest_items
            ADD CONSTRAINT ck_helix_document_ingest_items_state
            CHECK (state IN ('pending', 'running', 'done', 'failed', 'dead'));

        ALTER TABLE helix_document_ingest_items
            DROP CONSTRAINT IF EXISTS ck_helix_document_ingest_items_failure_kind;
        ALTER TABLE helix_document_ingest_items
            ADD CONSTRAINT ck_helix_document_ingest_items_failure_kind
            CHECK (failure_kind IS NULL OR failure_kind IN ('transient', 'permanent'));
        """
    )

    # ONE ITEM PER DOCUMENT PER RUN. `NULLS NOT DISTINCT` because `job_id` is
    # nullable and PostgreSQL would otherwise treat every manual-path row as
    # unique — which is exactly how a re-run would enqueue a second copy of
    # every document and re-convert the entire corpus.
    op.execute(
        """
        CREATE UNIQUE INDEX IF NOT EXISTS uq_helix_document_ingest_items_item
            ON helix_document_ingest_items (org_id, job_id, connection_id, object_name)
            NULLS NOT DISTINCT;
        """
    )

    # The claim query's index: what is left to do, oldest first.
    op.execute(
        """
        CREATE INDEX IF NOT EXISTS ix_helix_document_ingest_items_claimable
            ON helix_document_ingest_items (org_id, job_id, state, created_at)
         WHERE state IN ('pending', 'running');
        """
    )

    op.execute(
        """
        DO $$
        DECLARE n integer;
        BEGIN
            PERFORM helix_apply_tenancy('helix_document_ingest_items');
            SELECT helix_reconcile_grants() INTO n;
            IF n IS NULL THEN
                RAISE EXCEPTION 'helix_reconcile_grants() returned NULL';
            END IF;
        END $$;
        """
    )


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS helix_document_ingest_items;")
