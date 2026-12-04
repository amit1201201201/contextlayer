"""Product scope reaches the four places it was missing, and five indexes learn about it.

Routes are product-scoped; several tables underneath were not. This is the
schema half of that correction — the predicate half lands in the same series.

**What gains `product_id`, and why each is a decision rather than a sweep.**

* `helix_autopilot_threads` — it was one thread per LAKE, so two Context
  Products built from one lake shared a conversation, a brief history and a
  plan sequence. A thread is a *spine*, not overlay content: a product does not
  inherit the lake's thread, and the read is exact-layer.
* `helix_mediation_checkpoints` — denormalised from `helix_jobs` so the
  open-checkpoint poll stays one indexed read per scope. It is polled *while a
  run is paused*, which is exactly when nobody wants a join.
* `helix_derivation_jobs` — a derivation rewrites ONE layer. NULL means the
  lake-shared overlay and never "every layer".
* `helix_review_queue_items` — the column already exists on databases built
  after `ReviewQueueItem` gained `ProductScopeMixin`. The guarded `ADD COLUMN`
  is a no-op there and a **repair** on one built before it, where
  `pulse_routes.py`'s `product_id IS NOT DISTINCT FROM :pid` filter fails with
  `UndefinedColumn` rather than returning an empty list.

**What deliberately does NOT gain it**, so a later reader does not "finish the
job" and make things worse:

* `helix_change_events` — one physical fact about a source. Three products
  reading that source do not each get a copy; scope belongs on the derivation
  job and the review item, not on the observation.
* `helix_reconciliation_decisions` — scope is fully determined by a
  product-scoped parent through the composite FK to `helix_graph_proposals`.
* `helix_certifications` — a certificate names ONE concept, and concepts are
  product-scoped, so the layer is already unambiguous.
* `helix_concept_embeddings` DDL — the column exists; only the backfill below
  is needed.

**NULLS NOT DISTINCT is load-bearing on all three unique indexes.** PostgreSQL
treats NULLs as distinct by default, so without it two *lake-shared* rows
(`product_id IS NULL`) would stop colliding and the very duplicate each index
exists to prevent would return, one layer down. Requires PostgreSQL 15+.

**Every statement is guarded.** `0002_full_lineage` builds these tables from
live model metadata (`table.create(checkfirst=False)`), so on a fresh install
the model changes shipped alongside this revision already produced these
columns and indexes at revision 0002 — an unguarded `ADD COLUMN` would die with
`DuplicateColumn`. Precedent: `0004_dev_flow.py` and `0023_product_ownership.py`.

**RLS is deliberately not re-issued.** All five tables already carry the
`tenant_isolation` policy and the `helix_app_rw` grants, applied by
`helix_apply_tenancy()` in `0002_full_lineage`. A new COLUMN inherits both.
Unlike `0025_scope_model_bindings`, which CREATED a table and therefore had to
write its own `ENABLE`/`FORCE ROW LEVEL SECURITY` and `CREATE POLICY`, doing so
here would fail as a duplicate policy.

**Backfill decision for threads, stated rather than left implicit:** existing
rows are LEFT lake-shared (`product_id` NULL). This is honest but visibly moves
a product's history out of its cockpit — a product will resolve NULL-product,
find no thread, and show "no thread open" over months of conversation. The
alternative, inferring the product from `helix_composition_plans
.target_product_id` where exactly one distinct non-null value exists on that
thread, is available and *guesses*. A guess written into a governed
conversation spine is worse than a visible gap, so: no inference. Existing
threads stay where they provably are.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0027_product_scope_derivation"
down_revision = "0026_version_build_record"
branch_labels = None
depends_on = None


def upgrade() -> None:
    conn = op.get_bind()

    # ---- 1 · helix_autopilot_threads ------------------------------------- #
    conn.exec_driver_sql(
        """
        ALTER TABLE helix_autopilot_threads
            ADD COLUMN IF NOT EXISTS product_id uuid NULL;

        COMMENT ON COLUMN helix_autopilot_threads.product_id IS
            'Which layer this conversation belongs to. NULL is the lake-shared '
            'thread. A thread is a spine, not an overlay: a product does NOT '
            'inherit the lake''s thread.';

        ALTER TABLE helix_autopilot_threads
            DROP CONSTRAINT IF EXISTS fk_autopilot_threads_product_id;
        ALTER TABLE helix_autopilot_threads
            ADD CONSTRAINT fk_autopilot_threads_product_id
            FOREIGN KEY (org_id, product_id)
            REFERENCES helix_context_products (org_id, id) ON DELETE CASCADE;

        DROP INDEX IF EXISTS helix_autopilot_threads_live_uk;
        CREATE UNIQUE INDEX IF NOT EXISTS helix_autopilot_threads_live_uk
            ON helix_autopilot_threads (org_id, lake_id, product_id)
            NULLS NOT DISTINCT
            WHERE state <> 'archived';
        """
    )

    # ---- 2 · helix_mediation_checkpoints --------------------------------- #
    conn.exec_driver_sql(
        """
        ALTER TABLE helix_mediation_checkpoints
            ADD COLUMN IF NOT EXISTS product_id uuid NULL;

        COMMENT ON COLUMN helix_mediation_checkpoints.product_id IS
            'The layer whose compile paused here, denormalised from helix_jobs '
            'so the open-checkpoint poll is one indexed read per scope. NULL is '
            'the lake compile.';

        ALTER TABLE helix_mediation_checkpoints
            DROP CONSTRAINT IF EXISTS fk_mediation_checkpoints_product_id;
        ALTER TABLE helix_mediation_checkpoints
            ADD CONSTRAINT fk_mediation_checkpoints_product_id
            FOREIGN KEY (org_id, product_id)
            REFERENCES helix_context_products (org_id, id) ON DELETE CASCADE;
        """
    )

    # This one CAN be backfilled without guessing: the checkpoint already names
    # the job it paused, and the job already knows its layer. Idempotent, and
    # touches only rows that are still unscoped.
    conn.exec_driver_sql(
        """
        UPDATE helix_mediation_checkpoints c
           SET product_id = j.product_id
          FROM helix_jobs j
         WHERE j.org_id = c.org_id
           AND j.id = c.execution_job_id
           AND c.product_id IS NULL
           AND j.product_id IS NOT NULL;

        DROP INDEX IF EXISTS ix_helix_mediation_open;
        CREATE INDEX IF NOT EXISTS ix_helix_mediation_open
            ON helix_mediation_checkpoints (org_id, product_id, state);
        """
    )

    # ---- 3 · helix_derivation_jobs --------------------------------------- #
    conn.exec_driver_sql(
        """
        ALTER TABLE helix_derivation_jobs
            ADD COLUMN IF NOT EXISTS product_id uuid NULL;

        COMMENT ON COLUMN helix_derivation_jobs.product_id IS
            'Which layer this derivation rewrites. NULL means the lake-shared '
            'overlay and NEVER "every layer"; set means that product''s own '
            'layer. The change event it came from stays product-blind -- one '
            'physical fact about a source -- and scope lands here.';

        ALTER TABLE helix_derivation_jobs
            DROP CONSTRAINT IF EXISTS fk_derivation_jobs_product_id;
        ALTER TABLE helix_derivation_jobs
            ADD CONSTRAINT fk_derivation_jobs_product_id
            FOREIGN KEY (org_id, product_id)
            REFERENCES helix_context_products (org_id, id) ON DELETE CASCADE;

        DROP INDEX IF EXISTS ix_helix_derivation_jobs_state;
        CREATE INDEX IF NOT EXISTS ix_helix_derivation_jobs_state
            ON helix_derivation_jobs (org_id, lake_id, product_id, state);
        """
    )

    # ---- 4 · helix_review_queue_items ------------------------------------ #
    #
    # `dedupe_key` is built by several producers from an entity or pack NAME
    # -- `schema_drift:{entity}`, `pack:{key}:{lake}` -- which is genuinely
    # identical across two products on one lake. Without product_id in the key,
    # Product B's item collided with Product A's and was discarded by
    # `ON CONFLICT DO NOTHING`: no row, no error, no second task.
    conn.exec_driver_sql(
        """
        ALTER TABLE helix_review_queue_items
            ADD COLUMN IF NOT EXISTS product_id uuid NULL;

        ALTER TABLE helix_review_queue_items
            DROP CONSTRAINT IF EXISTS fk_review_queue_items_product_id;
        ALTER TABLE helix_review_queue_items
            ADD CONSTRAINT fk_review_queue_items_product_id
            FOREIGN KEY (org_id, product_id)
            REFERENCES helix_context_products (org_id, id) ON DELETE CASCADE;

        DROP INDEX IF EXISTS helix_review_queue_items_dedupe;
        CREATE UNIQUE INDEX IF NOT EXISTS helix_review_queue_items_dedupe
            ON helix_review_queue_items (org_id, lake_id, product_id, dedupe_key)
            NULLS NOT DISTINCT
            WHERE state IN ('open','claimed');

        CREATE INDEX IF NOT EXISTS ix_helix_review_queue_scope
            ON helix_review_queue_items (org_id, lake_id, product_id, state);
        """
    )

    # ---- 5 · helix_graph_proposals — indexes only, no new column --------- #
    #
    # The runtime reads ALREADY filter product_id while the indexes governing
    # them did not, so the MEDIATE gate — which runs on every compile — scanned
    # wider than the query it serves.
    conn.exec_driver_sql(
        """
        DROP INDEX IF EXISTS ix_helix_graph_proposals_open;
        CREATE INDEX IF NOT EXISTS ix_helix_graph_proposals_open
            ON helix_graph_proposals (org_id, lake_id, product_id, state)
            WHERE state = 'proposed';

        DROP INDEX IF EXISTS helix_graph_proposals_dedupe;
        CREATE UNIQUE INDEX IF NOT EXISTS helix_graph_proposals_dedupe
            ON helix_graph_proposals (org_id, lake_id, product_id, dedupe_key)
            NULLS NOT DISTINCT
            WHERE dedupe_key IS NOT NULL;
        """
    )

    # ---- 6 · data backfill, no DDL --------------------------------------- #
    #
    # REQUIRED, or the embedding scoping fix is forward-only. Every existing row
    # in helix_concept_embeddings carries product_id NULL, because the sole
    # INSERT omits the column -- so every row claims to be the lake-shared
    # overlay and satisfies every product's reader filter. Written with
    # IS DISTINCT FROM so re-running it is a no-op.
    conn.exec_driver_sql(
        """
        UPDATE helix_concept_embeddings e
           SET product_id = c.product_id
          FROM helix_concepts c
         WHERE c.org_id = e.org_id
           AND c.id = e.concept_id
           AND e.product_id IS DISTINCT FROM c.product_id;
        """
    )

    # ---- 7 · grants ------------------------------------------------------ #
    #
    # NOT a re-issue of RLS: the policies already exist and CREATE POLICY would
    # fail as a duplicate. This is the recorded reconcile every schema-changing
    # revision closes with, and it is asserted rather than assumed — a silent
    # zero here means the function found nothing to grant, which on a migration
    # that just built five indexes is a broken deployment, not a quiet success.
    granted = conn.execute(sa.text("SELECT helix_reconcile_grants()")).scalar_one()
    if not granted:
        raise RuntimeError(
            "helix_reconcile_grants() touched no relations after 0027; "
            "the tenancy conventions pack is not installed on this database."
        )


def downgrade() -> None:
    conn = op.get_bind()

    # Indexes revert to their pre-0027 shape; the columns are dropped last so a
    # partially-applied downgrade never leaves an index referencing a column
    # that is already gone.
    conn.exec_driver_sql(
        """
        DROP INDEX IF EXISTS ix_helix_review_queue_scope;

        DROP INDEX IF EXISTS helix_review_queue_items_dedupe;
        CREATE UNIQUE INDEX IF NOT EXISTS helix_review_queue_items_dedupe
            ON helix_review_queue_items (org_id, lake_id, dedupe_key)
            WHERE state IN ('open','claimed');

        DROP INDEX IF EXISTS helix_graph_proposals_dedupe;
        CREATE UNIQUE INDEX IF NOT EXISTS helix_graph_proposals_dedupe
            ON helix_graph_proposals (org_id, lake_id, dedupe_key)
            WHERE dedupe_key IS NOT NULL;

        DROP INDEX IF EXISTS ix_helix_graph_proposals_open;
        CREATE INDEX IF NOT EXISTS ix_helix_graph_proposals_open
            ON helix_graph_proposals (org_id, lake_id, state)
            WHERE state = 'proposed';

        DROP INDEX IF EXISTS ix_helix_derivation_jobs_state;
        CREATE INDEX IF NOT EXISTS ix_helix_derivation_jobs_state
            ON helix_derivation_jobs (org_id, lake_id, state);

        DROP INDEX IF EXISTS ix_helix_mediation_open;
        CREATE INDEX IF NOT EXISTS ix_helix_mediation_open
            ON helix_mediation_checkpoints (org_id, state);

        DROP INDEX IF EXISTS helix_autopilot_threads_live_uk;
        CREATE UNIQUE INDEX IF NOT EXISTS helix_autopilot_threads_live_uk
            ON helix_autopilot_threads (org_id, lake_id)
            WHERE state <> 'archived';
        """
    )

    conn.exec_driver_sql(
        """
        ALTER TABLE helix_review_queue_items
            DROP CONSTRAINT IF EXISTS fk_review_queue_items_product_id;
        ALTER TABLE helix_derivation_jobs
            DROP CONSTRAINT IF EXISTS fk_derivation_jobs_product_id;
        ALTER TABLE helix_derivation_jobs DROP COLUMN IF EXISTS product_id;
        ALTER TABLE helix_mediation_checkpoints
            DROP CONSTRAINT IF EXISTS fk_mediation_checkpoints_product_id;
        ALTER TABLE helix_mediation_checkpoints DROP COLUMN IF EXISTS product_id;
        ALTER TABLE helix_autopilot_threads
            DROP CONSTRAINT IF EXISTS fk_autopilot_threads_product_id;
        ALTER TABLE helix_autopilot_threads DROP COLUMN IF EXISTS product_id;
        """
    )
