"""Record every model call, keyed to the thing that caused it.

`Completion` has always carried `prompt_tokens`, `completion_tokens`,
`latency_ms` and `model_name`. Every consumer of it did `return out.text or ""`
and threw the rest away, so the platform had token BUDGETS and no token
ACCOUNTING: it could stop a call from being too large and could not say what any
build had cost.

The review put it exactly: *"These are controls and raw ingredients, not
FinOps."* What was missing was not measurement — the numbers arrive on every
response — but a place to put them, keyed to Helix's own nouns rather than to a
provider's invoice.

**Keyed to the CAUSE, not just the caller.** `lake_id`, `product_id`, `job_id`
and `stage` are what make this answerable as "what did building this product
cost?" rather than "how many tokens did this org use?". A provider's own usage
dashboard already answers the second question and can never answer the first.

**No prices here.** The table stores TOKENS, which are facts the response
reported. A rate card belongs to a deployment and changes without any code
change; multiplying at write time would freeze one day's price into a permanent
row and make a later correction impossible. Cost is computed on read.

Revision ID: 0036_model_call_ledger
Revises: 0035_capture_cursors
"""

from alembic import op

revision = "0036_model_call_ledger"
down_revision = "0035_capture_cursors"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS helix_model_calls (
            id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            org_id          uuid NOT NULL,

            -- WHAT CAUSED THE CALL. All nullable: a model call made from a
            -- console has no job, and a lake-level call has no product. A
            -- required column here would force a caller to invent one, and an
            -- invented key is worse for accounting than a null.
            lake_id         uuid,
            product_id      uuid,
            job_id          uuid,

            -- The SLOT, which is how this platform names a model's purpose --
            -- `graph.induct`, `retrieval.answer`, `autopilot.plan`. Costing by
            -- slot is what makes "synthesis is 80% of a build" visible.
            slot            text NOT NULL,
            stage           text,

            model_name      text,
            provider        text,

            prompt_tokens       integer NOT NULL DEFAULT 0,
            completion_tokens   integer NOT NULL DEFAULT 0,
            -- Reasoning tokens are billed as completion tokens and are NOT
            -- visible in the text, so a build whose cost tripled with no
            -- output change is otherwise unexplainable.
            reasoning_tokens    integer NOT NULL DEFAULT 0,
            latency_ms          integer NOT NULL DEFAULT 0,

            -- `ok`, `degraded` or `failed`. A degraded call still COSTS -- the
            -- provider billed for the tokens it produced before it stopped --
            -- so recording only successes understates spend precisely when
            -- something is going wrong.
            outcome         text NOT NULL DEFAULT 'ok',
            fallback_reason text,

            data_class      text NOT NULL DEFAULT 'operational',
            created_at      timestamptz NOT NULL DEFAULT now(),
            updated_at      timestamptz
        );
        """
    )

    op.execute(
        """
        ALTER TABLE helix_model_calls
            DROP CONSTRAINT IF EXISTS ck_helix_model_calls_outcome;
        ALTER TABLE helix_model_calls
            ADD CONSTRAINT ck_helix_model_calls_outcome
            CHECK (outcome IN ('ok', 'degraded', 'failed'));
        """
    )

    # The two questions this table exists to answer, and the two indexes that
    # make them cheap: "what did this product cost" and "what did this build
    # cost". Both time-ordered, because every FinOps question has a period.
    op.execute(
        """
        CREATE INDEX IF NOT EXISTS ix_helix_model_calls_product
            ON helix_model_calls (org_id, product_id, created_at DESC);
        CREATE INDEX IF NOT EXISTS ix_helix_model_calls_job
            ON helix_model_calls (org_id, job_id, created_at DESC)
         WHERE job_id IS NOT NULL;
        CREATE INDEX IF NOT EXISTS ix_helix_model_calls_slot
            ON helix_model_calls (org_id, slot, created_at DESC);
        """
    )

    # A NEW table, so tenancy is APPLIED here rather than reconciled. This is
    # the opposite of migration 0035, which added columns to an existing table
    # and must not re-create a policy that already exists.
    op.execute(
        """
        DO $$
        DECLARE n integer;
        BEGIN
            PERFORM helix_apply_tenancy('helix_model_calls');
            SELECT helix_reconcile_grants() INTO n;
            IF n IS NULL THEN
                RAISE EXCEPTION 'helix_reconcile_grants() returned NULL';
            END IF;
        END $$;
        """
    )


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS helix_model_calls;")
