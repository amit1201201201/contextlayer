"""The ontology proposals get somewhere to live, and a build gets single-flight.

`:synthesize` returns its proposals in the response body and **writes nothing**
(`app/graph/ontology_engine/engine.py`). That was survivable only while a
browser was holding the response: `synthesisCache.ts` caught it in a
module-level `Map` with a 30-minute TTL and handed it to the Ontology tab. A
server-side build job has no browser, so the same call would spend a minute of
model work and throw the result away.

**A pack is not a cache with a longer TTL.** `synthesisCache.ts` argues,
correctly for what it is, that losing the set on reload is *right* — a
half-reviewed proposal set surviving a restart is a queue nobody owns. That
objection is answered by giving it an owner, not by ignoring it: `state`,
`reviewed_by`, `reviewed_at` and a `discarded` transition are what make this a
record rather than a leak.

**Generations, not upsert.** The engine is non-deterministic by construction —
each call makes fresh model passes and returns a different set — so *"what did
it propose last time, and what changed"* is a real question. Same shape as
`helix_okf_bundles`: monotonic per scope, newest wins, older readable.
`pack_digest` makes the comparison one string compare instead of a jsonb walk.

**NULLS NOT DISTINCT on both unique indexes**, for the reason `0027` records:
PostgreSQL treats NULLs as distinct, so without it two lake-shared packs
(`product_id IS NULL`) stop colliding and the duplicate each index exists to
prevent returns one layer down. Requires PostgreSQL 15+.

**RLS is applied by `helix_apply_tenancy()`, not hand-written.** That function
does the `ENABLE` + `FORCE` + `tenant_isolation` policy + role grants every
tenant table in this lineage carries. Writing the predicate inline is the
divergence `0025_scope_model_bindings` shipped, and this series stopped
repeating it.

**Section 2 is the build job's single-flight**, and it belongs in this revision
rather than a `0029` existing to add one index. Nothing leases `helix_jobs`
today — `SKIP LOCKED` appears only in a model docstring — and `runner.start_run`
mints a fresh job on every call, so two clicks on Build meant two runs writing
one layer. The partial unique index is the guard; a route pre-check is only the
courtesy. `helix_jobs.kind` has no CHECK, so `kind='build'` needs no migration
of its own.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0028_synthesis_packs"
down_revision = "0027_product_scope_derivation"
branch_labels = None
depends_on = None


def upgrade() -> None:
    conn = op.get_bind()

    # ---- 1 · helix_synthesis_packs --------------------------------------- #
    conn.exec_driver_sql(
        """
        CREATE TABLE IF NOT EXISTS helix_synthesis_packs (
            id               uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            org_id           uuid        NOT NULL,
            lake_id          uuid        NOT NULL,
            -- NULL is the lake-shared layer; set is that product's own.
            product_id       uuid            NULL,

            -- Monotonic per (lake, product). A rebuild supersedes rather than
            -- overwrites, so "what did the engine propose before" stays
            -- answerable and two builds are diffable.
            generation       bigint      NOT NULL,

            -- The build that produced it: the only link from a pack to its
            -- narration. No FK, deliberately -- the pack outlives the job row,
            -- the same call helix_okf_bundles.job_id makes.
            job_id           uuid            NULL,

            -- result['ok'] is FALSE for the two stated absences (no discovered
            -- structure, no reachable model) and those rows are WRITTEN, not
            -- skipped: an honest empty pack is exactly what the browser's
            -- swallowing catch used to destroy.
            engine_ok        boolean     NOT NULL,
            note             text            NULL,

            -- The engine's return, verbatim, plus a schema stamp. Never
            -- re-keyed: the review UI identifies a proposal by its index within
            -- its bucket, and re-ordering silently invalidates a struck set.
            pack             jsonb       NOT NULL,
            -- sha256 over the canonical serialisation. "Did this build change
            -- what the engine proposes?" becomes one string compare.
            pack_digest      text        NOT NULL,

            -- Denormalised for the same reason helix_ontology_packs denormalises
            -- its counts: a list screen renders these per card, and computing
            -- them from jsonb is a query per card. They also settle a real
            -- inconsistency -- the dialog summed five buckets while the studio
            -- showed six; predicates is in the number now.
            entities         integer     NOT NULL DEFAULT 0,
            relationships    integer     NOT NULL DEFAULT 0,
            metrics          integer     NOT NULL DEFAULT 0,
            predicates       integer     NOT NULL DEFAULT 0,
            glossary         integer     NOT NULL DEFAULT 0,
            rules            integer     NOT NULL DEFAULT 0,
            document_metrics integer     NOT NULL DEFAULT 0,
            rejected_count   integer     NOT NULL DEFAULT 0,
            -- Document batches whose model call failed. A pack can be complete
            -- in entities and half-read in documents, and that must be visible
            -- rather than inferred from a short list.
            degraded_batches integer     NOT NULL DEFAULT 0,

            state            text        NOT NULL DEFAULT 'proposed',
            reviewed_by      uuid            NULL,
            reviewed_at      timestamptz     NULL,
            created_by       uuid            NULL,
            -- content, NOT operational_metadata: the evidence carries verbatim
            -- quotes from the customer's own documents.
            data_class       text        NOT NULL DEFAULT 'content',
            created_at       timestamptz NOT NULL DEFAULT now(),
            updated_at       timestamptz     NULL,

            -- The target of every composite FK that will point here. A
            -- single-column FK into a tenant table is checked in a context that
            -- BYPASSES row-level security.
            CONSTRAINT uq_helix_synthesis_packs_org UNIQUE (org_id, id),

            CONSTRAINT ck_helix_synthesis_packs_state CHECK (
                state IN ('proposed', 'superseded', 'accepted', 'discarded')),

            -- A review needs a reviewer. Half a decision recorded is a record
            -- that cannot answer "who accepted this?".
            CONSTRAINT ck_helix_synthesis_packs_reviewed CHECK (
                (reviewed_at IS NULL AND reviewed_by IS NULL)
                OR (reviewed_at IS NOT NULL AND reviewed_by IS NOT NULL))
        );

        CREATE UNIQUE INDEX IF NOT EXISTS uq_helix_synthesis_packs_generation
            ON helix_synthesis_packs (org_id, lake_id, product_id, generation)
            NULLS NOT DISTINCT;

        -- Exactly ONE live pack per layer. The writer supersedes the previous
        -- one in the same transaction; without this a double-run leaves two
        -- "waiting for review" packs and the Ontology tab picks by insert order.
        CREATE UNIQUE INDEX IF NOT EXISTS uq_helix_synthesis_packs_live
            ON helix_synthesis_packs (org_id, lake_id, product_id)
            NULLS NOT DISTINCT
            WHERE state = 'proposed';

        CREATE INDEX IF NOT EXISTS ix_helix_synthesis_packs_latest
            ON helix_synthesis_packs (org_id, lake_id, product_id, generation DESC);

        ALTER TABLE helix_synthesis_packs
            DROP CONSTRAINT IF EXISTS fk_helix_synthesis_packs_lake;
        ALTER TABLE helix_synthesis_packs
            ADD CONSTRAINT fk_helix_synthesis_packs_lake
            FOREIGN KEY (org_id, lake_id) REFERENCES helix_lakes (org_id, id)
            ON DELETE CASCADE;

        ALTER TABLE helix_synthesis_packs
            DROP CONSTRAINT IF EXISTS fk_helix_synthesis_packs_product;
        ALTER TABLE helix_synthesis_packs
            ADD CONSTRAINT fk_helix_synthesis_packs_product
            FOREIGN KEY (org_id, product_id)
            REFERENCES helix_context_products (org_id, id) ON DELETE CASCADE;
        """
    )

    op.execute("SELECT helix_apply_tenancy('helix_synthesis_packs'::regclass)")

    op.execute(
        """
        COMMENT ON TABLE helix_synthesis_packs IS
        'One ontology proposal set per build generation. The engine writes '
        'nothing itself, so this is where its output becomes re-readable and '
        'diffable instead of dying with the HTTP response. state/reviewed_by '
        'give the set an owner, which is the condition under which persisting '
        'it is better than losing it on reload.'
        """
    )

    # ---- 2 · single-flight for the durable build job --------------------- #
    #
    # Predicated on kind='build' so it can never refuse a compile. `blocked` is
    # in the set on purpose: a build waiting on a human at MEDIATE must not be
    # lapped by a second build writing the same layer -- settle the checkpoint
    # and resume, or discard the run.
    conn.exec_driver_sql(
        """
        CREATE UNIQUE INDEX IF NOT EXISTS uq_helix_jobs_build_single_flight
            ON helix_jobs (org_id, lake_id, product_id)
            NULLS NOT DISTINCT
            WHERE kind = 'build'
              AND state IN ('queued', 'leased', 'running', 'blocked');
        """
    )

    # ---- 3 · grants ------------------------------------------------------ #
    #
    # Asserted rather than assumed: a silent zero means the function found
    # nothing to grant, which on a revision that just created a table is a
    # broken deployment rather than a quiet success.
    granted = conn.execute(sa.text("SELECT helix_reconcile_grants()")).scalar_one()
    if not granted:
        raise RuntimeError(
            "helix_reconcile_grants() touched no relations after 0028; "
            "the tenancy conventions pack is not installed on this database."
        )


def downgrade() -> None:
    conn = op.get_bind()
    conn.exec_driver_sql(
        """
        DROP INDEX IF EXISTS uq_helix_jobs_build_single_flight;
        DROP TABLE IF EXISTS helix_synthesis_packs;
        """
    )
