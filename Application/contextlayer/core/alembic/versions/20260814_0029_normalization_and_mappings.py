"""Two artefact contracts: what a column canonically IS, and what reads it.

**The mapping half.** A source-to-meaning mapping lives today as a `maps_to`
STRING inside a JSONB array inside `helix_concepts.frontmatter` — and nothing
reads it. `grep` finds one writer (`engine.py`) and zero readers, so *"which
concepts read column X"* is not a slow query here, it is an unimplemented one.
The string also embeds the connection's DISPLAY NAME
(`"HR Payroll (Neon).absence_records.staff_ref"`), so renaming a connection
silently orphans every mapping in the lake with no FK and no error.

This is the row that fixes it, keyed on `connection_id` rather than a name, and
indexed BOTH ways: concept → columns, and column → concepts. The second index is
the one `pulse.events._affected_concepts` needs to stop resolving blast radius
with `title = :entity OR path LIKE '%' || :entity` — a leading-wildcard scan that
matches a business title against a table name, and therefore cannot see
`rx_hdr → Prescription`, which is precisely the rename the ontology engine
exists to make.

**The normalization half** declares what a column canonically is: its family,
its dimension, the transform and version that canonicalises it, the locale and
timezone context, and the sample that proves it. It does NOT rewrite customer
data — sources are read-only — so the row is a contract that downstream SQL
applies, not a mutation.

**The guard is the point.** `ck_helix_column_normalizations_no_blind_convert`
refuses any row claiming a unit or currency CHANGED unless it also names the
factor or the dated rate that produced it. There is no rate table in this
revision and there will not be one in P3, so no such row can be written at all.
That makes Semantica's two known bugs — `convert_currency` returning its input,
`validate_units` passing kg→km — impossible to reproduce through this table
rather than merely forbidden by convention. `rate_source_id` references nothing;
it exists so the constraint is expressible today.

Ambiguity is never guessed: an ambiguous declaration must name a review item
(`ck_..._ambiguous`), which is why `helix_review_queue_items.kind` gains
`'normalization'` here rather than reusing `'inference'`, whose dedupe namespace
`graph/inference.py` already owns.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0029_normalization_and_mappings"
down_revision = "0028_synthesis_packs"
branch_labels = None
depends_on = None

_QUEUE_KINDS = (
    "pulse_merge", "reconciliation", "inference", "ai_authored_verify",
    "schema_drift", "certification_expiry", "orphan", "retrieval_dead_weight",
    "flag_threshold", "improvement_proposal",
    # NEW: an ambiguous canonicalisation has an owner or it does not exist.
    "normalization",
)


def upgrade() -> None:
    conn = op.get_bind()

    # ---- 1 · helix_column_normalizations --------------------------------- #
    conn.exec_driver_sql(
        """
        CREATE TABLE IF NOT EXISTS helix_column_normalizations (
            id                 uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            org_id             uuid        NOT NULL,
            lake_id            uuid        NOT NULL,
            -- NULL is what the normalizer inferred for the lake; set is a
            -- product-layer override a steward confirmed. Same overlay as
            -- every other scoped table.
            product_id         uuid            NULL,

            -- The rename-proof physical key. connection_id, NOT the connection
            -- display name that maps_to strings bake in today.
            connection_id      uuid        NOT NULL,
            object_id          uuid        NOT NULL,
            column_name        text        NOT NULL,

            -- profiling.family_of() output, verbatim. Reused rather than
            -- re-derived: a second type classifier drifts from the first.
            family             text        NOT NULL,
            dimension          text        NOT NULL DEFAULT 'unknown',
            canonical_form     text        NOT NULL,

            -- CONTEXT, NOT CONVERSION. In the first pass source_* and
            -- canonical_* are always equal wherever both are set; the CHECK
            -- below makes any other row impossible.
            source_unit        text            NULL,
            canonical_unit     text            NULL,
            source_currency    text            NULL,
            canonical_currency text            NULL,
            -- How the currency was learnt: declared | sibling_column |
            -- column_name | source_type. NULL means unknown, and unknown goes
            -- to review rather than to a guess.
            currency_evidence  text            NULL,
            source_timezone    text            NULL,
            canonical_timezone text        NOT NULL DEFAULT 'UTC',
            locale             text            NULL,
            locale_evidence    text            NULL,
            -- Observed decimal places. NOT a rounding policy -- there is none.
            observed_scale     smallint        NULL,

            -- Escrow. Nothing writes these in P3: there is no rate table. They
            -- exist so ck_..._no_blind_convert can be written TODAY.
            rate_source_id     uuid            NULL,
            conversion_factor  numeric         NULL,

            -- Evidence, positionally aligned: raw_sample[i] canonicalises to
            -- canonical_sample[i]. Masked, bounded -- same contract as
            -- helix_profile_samples.sample_values.
            raw_sample         jsonb           NULL,
            canonical_sample   jsonb           NULL,
            sample_rows        integer     NOT NULL DEFAULT 0,
            parsed_rows        integer     NOT NULL DEFAULT 0,
            unparsed_rows      integer     NOT NULL DEFAULT 0,

            transform_id       text        NOT NULL,
            transform_version  text        NOT NULL,
            confidence         numeric         NULL,
            -- [{code, message, evidence}]. A warning is a row, not a log line.
            warnings           jsonb       NOT NULL DEFAULT '[]'::jsonb,

            state              text        NOT NULL DEFAULT 'declared',
            review_item_id     uuid            NULL,
            job_id             uuid            NULL,
            confirmed_by       uuid            NULL,
            confirmed_at       timestamptz     NULL,

            -- raw_sample holds real values from the customer's tables.
            data_class         text        NOT NULL DEFAULT 'content',
            created_at         timestamptz NOT NULL DEFAULT now(),
            updated_at         timestamptz     NULL,

            CONSTRAINT uq_helix_column_normalizations_org_id UNIQUE (org_id, id),

            CONSTRAINT ck_helix_column_normalizations_family CHECK (
                family IN ('numeric','temporal','boolean','text','opaque','other')),
            CONSTRAINT ck_helix_column_normalizations_dimension CHECK (
                dimension IN ('money','time_point','duration','count','ratio',
                              'dimensionless','unknown')),
            CONSTRAINT ck_helix_column_normalizations_form CHECK (
                canonical_form IN ('iso8601_utc','iso8601_date','decimal',
                                   'boolean','nfc_text','identity')),
            CONSTRAINT ck_helix_column_normalizations_state CHECK (
                state IN ('declared','ambiguous','review','confirmed','rejected')),

            -- THE GUARD. No row may claim a unit or currency CHANGED unless it
            -- also names the factor or the dated rate that produced it. There
            -- is no rate table in P3, so no such row can be written -- which is
            -- the point. A converter that silently returns its input is worse
            -- than no converter, and that is exactly Semantica's
            -- convert_currency. It cannot be reproduced through this table.
            CONSTRAINT ck_helix_column_normalizations_no_blind_convert CHECK (
                (source_unit IS NOT DISTINCT FROM canonical_unit
                 OR conversion_factor IS NOT NULL)
            AND (source_currency IS NOT DISTINCT FROM canonical_currency
                 OR rate_source_id IS NOT NULL)),

            -- Ambiguity has an owner or it is not recorded.
            CONSTRAINT ck_helix_column_normalizations_ambiguous CHECK (
                state <> 'ambiguous' OR review_item_id IS NOT NULL),
            CONSTRAINT ck_helix_column_normalizations_confirmed CHECK (
                (confirmed_at IS NULL AND confirmed_by IS NULL)
                OR (confirmed_at IS NOT NULL AND confirmed_by IS NOT NULL)),
            CONSTRAINT ck_helix_column_normalizations_rows CHECK (
                parsed_rows >= 0 AND unparsed_rows >= 0
                AND parsed_rows + unparsed_rows <= sample_rows)
        );

        -- product_id is in this key, so NULLS NOT DISTINCT: PostgreSQL treats
        -- NULLs as distinct, and without it two lake-shared declarations for
        -- one column stop colliding. Requires PostgreSQL 15+.
        CREATE UNIQUE INDEX IF NOT EXISTS uq_helix_column_normalizations_col
            ON helix_column_normalizations
               (org_id, connection_id, object_id, column_name, product_id)
            NULLS NOT DISTINCT;

        -- The review sweep: everything a human still owes a decision on.
        CREATE INDEX IF NOT EXISTS ix_helix_column_normalizations_open
            ON helix_column_normalizations (org_id, lake_id, product_id, state)
            WHERE state IN ('ambiguous', 'review');

        -- The join from helix_semantic_mappings.
        CREATE INDEX IF NOT EXISTS ix_helix_column_normalizations_object
            ON helix_column_normalizations (org_id, object_id, column_name);

        ALTER TABLE helix_column_normalizations
            DROP CONSTRAINT IF EXISTS fk_column_normalizations_lake_id;
        ALTER TABLE helix_column_normalizations
            ADD CONSTRAINT fk_column_normalizations_lake_id
            FOREIGN KEY (org_id, lake_id) REFERENCES helix_lakes (org_id, id)
            ON DELETE CASCADE;

        ALTER TABLE helix_column_normalizations
            DROP CONSTRAINT IF EXISTS fk_column_normalizations_product_id;
        ALTER TABLE helix_column_normalizations
            ADD CONSTRAINT fk_column_normalizations_product_id
            FOREIGN KEY (org_id, product_id)
            REFERENCES helix_context_products (org_id, id) ON DELETE CASCADE;

        ALTER TABLE helix_column_normalizations
            DROP CONSTRAINT IF EXISTS fk_column_normalizations_connection_id;
        ALTER TABLE helix_column_normalizations
            ADD CONSTRAINT fk_column_normalizations_connection_id
            FOREIGN KEY (org_id, connection_id)
            REFERENCES helix_connections (org_id, id) ON DELETE CASCADE;

        ALTER TABLE helix_column_normalizations
            DROP CONSTRAINT IF EXISTS fk_column_normalizations_object_id;
        ALTER TABLE helix_column_normalizations
            ADD CONSTRAINT fk_column_normalizations_object_id
            FOREIGN KEY (org_id, object_id)
            REFERENCES helix_discovered_objects (org_id, id) ON DELETE CASCADE;
        """
    )

    op.execute("SELECT helix_apply_tenancy('helix_column_normalizations'::regclass)")

    op.execute(
        """
        COMMENT ON TABLE helix_column_normalizations IS
        'Raw-to-canonical, DECLARED not applied: the sources are read-only, so '
        'this records the deterministic transform, its version, the context it '
        'needs and aligned exemplars that prove it. '
        'ck_..._no_blind_convert forbids any row claiming a unit or currency '
        'changed without a factor or a dated rate -- which is why a no-op '
        'converter cannot be reproduced here.'
        """
    )

    # ---- 2 · helix_semantic_mappings ------------------------------------- #
    conn.exec_driver_sql(
        """
        CREATE TABLE IF NOT EXISTS helix_semantic_mappings (
            id             uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            org_id         uuid        NOT NULL,
            lake_id        uuid        NOT NULL,
            product_id     uuid            NULL,

            concept_id     uuid        NOT NULL,
            -- The business name. `attribute_name`, never `maps_to`: that key
            -- already means "this form field writes concept.description" in
            -- ten places in editor_routes.py.
            attribute_name text        NOT NULL,

            -- Physical side, stored twice on purpose. object_id is identity and
            -- survives a connection rename; the names are what
            -- helix_change_events actually carries, so the Pulse seed matches
            -- with no join.
            connection_id  uuid        NOT NULL,
            object_id      uuid        NOT NULL,
            schema_name    text            NULL,
            object_name    text        NOT NULL,
            column_name    text        NOT NULL,

            semantic_role  text        NOT NULL,
            -- verify.py:169-173 coerces an unrecognised role to 'text' and
            -- records NOTHING, so a mis-tagged money column is indistinguishable
            -- from free text. Now it is a queryable fact.
            role_coerced   boolean     NOT NULL DEFAULT false,
            proposed_role  text            NULL,

            filter         text            NULL,
            is_derived     boolean     NOT NULL DEFAULT false,

            source         text        NOT NULL DEFAULT 'ontology-engine',
            state          text        NOT NULL DEFAULT 'active',
            confidence     numeric         NULL,
            job_id         uuid            NULL,
            created_by     uuid            NULL,

            -- Names and roles. No values.
            data_class     text        NOT NULL DEFAULT 'operational_metadata',
            created_at     timestamptz NOT NULL DEFAULT now(),
            updated_at     timestamptz     NULL,

            CONSTRAINT uq_helix_semantic_mappings_org_id UNIQUE (org_id, id),

            -- The closed set at verify.py:129-139, enforced by the database
            -- rather than by the one function that happens to write it.
            CONSTRAINT ck_helix_semantic_mappings_role CHECK (
                semantic_role IN ('identifier','monetary','quantity','rate',
                                  'temporal','category','text','boolean','geo')),
            CONSTRAINT ck_helix_semantic_mappings_source CHECK (
                source IN ('ontology-engine','steward','backfill')),
            CONSTRAINT ck_helix_semantic_mappings_state CHECK (
                state IN ('active','superseded','rejected')),
            -- A coercion names what was actually proposed, or it is not a
            -- coercion.
            CONSTRAINT ck_helix_semantic_mappings_coerced CHECK (
                role_coerced = false OR proposed_role IS NOT NULL)
        );

        -- One mapping per business attribute per concept. product_id is
        -- functionally dependent on concept_id and is deliberately NOT in this
        -- key -- which is why this unique index needs no NULLS NOT DISTINCT.
        CREATE UNIQUE INDEX IF NOT EXISTS uq_helix_semantic_mappings_attr
            ON helix_semantic_mappings (org_id, concept_id, attribute_name);

        -- THE ONE _affected_concepts READS. Replaces
        -- `title = :entity OR path LIKE '%%' || :entity`.
        CREATE INDEX IF NOT EXISTS ix_helix_semantic_mappings_physical
            ON helix_semantic_mappings (org_id, lake_id, product_id,
                                        connection_id, object_name, column_name);

        -- Rename-proof variant, and the join to helix_column_normalizations.
        CREATE INDEX IF NOT EXISTS ix_helix_semantic_mappings_object
            ON helix_semantic_mappings (org_id, object_id, column_name);

        -- The reverse question: what does this concept read.
        CREATE INDEX IF NOT EXISTS ix_helix_semantic_mappings_concept
            ON helix_semantic_mappings (org_id, concept_id);

        ALTER TABLE helix_semantic_mappings
            DROP CONSTRAINT IF EXISTS fk_semantic_mappings_lake_id;
        ALTER TABLE helix_semantic_mappings
            ADD CONSTRAINT fk_semantic_mappings_lake_id
            FOREIGN KEY (org_id, lake_id) REFERENCES helix_lakes (org_id, id)
            ON DELETE CASCADE;

        ALTER TABLE helix_semantic_mappings
            DROP CONSTRAINT IF EXISTS fk_semantic_mappings_product_id;
        ALTER TABLE helix_semantic_mappings
            ADD CONSTRAINT fk_semantic_mappings_product_id
            FOREIGN KEY (org_id, product_id)
            REFERENCES helix_context_products (org_id, id) ON DELETE CASCADE;

        ALTER TABLE helix_semantic_mappings
            DROP CONSTRAINT IF EXISTS fk_semantic_mappings_concept_id;
        ALTER TABLE helix_semantic_mappings
            ADD CONSTRAINT fk_semantic_mappings_concept_id
            FOREIGN KEY (org_id, concept_id)
            REFERENCES helix_concepts (org_id, id) ON DELETE CASCADE;

        ALTER TABLE helix_semantic_mappings
            DROP CONSTRAINT IF EXISTS fk_semantic_mappings_connection_id;
        ALTER TABLE helix_semantic_mappings
            ADD CONSTRAINT fk_semantic_mappings_connection_id
            FOREIGN KEY (org_id, connection_id)
            REFERENCES helix_connections (org_id, id) ON DELETE CASCADE;

        ALTER TABLE helix_semantic_mappings
            DROP CONSTRAINT IF EXISTS fk_semantic_mappings_object_id;
        ALTER TABLE helix_semantic_mappings
            ADD CONSTRAINT fk_semantic_mappings_object_id
            FOREIGN KEY (org_id, object_id)
            REFERENCES helix_discovered_objects (org_id, id) ON DELETE CASCADE;
        """
    )

    op.execute("SELECT helix_apply_tenancy('helix_semantic_mappings'::regclass)")

    op.execute(
        """
        COMMENT ON TABLE helix_semantic_mappings IS
        'Business attribute -> physical column, as a ROW. Authoritative: '
        'concept frontmatter["attributes"] is regenerated from these and is a '
        'read cache. Keyed on connection_id + object_id so a connection rename '
        'cannot silently void it, and indexed on the physical names so '
        '"which concepts read column X" is one indexed lookup instead of a '
        'question nobody had written.'
        """
    )

    # ---- 3 · the review queue learns one more kind ------------------------ #
    #
    # DROP IF EXISTS then ADD: 0011 already established this shape for the same
    # constraint. 'inference' is NOT reused -- graph/inference.py:274 owns that
    # kind's dedupe namespace and the queue filter would mislabel.
    values = ", ".join(f"'{k}'" for k in _QUEUE_KINDS)
    op.execute(
        "ALTER TABLE helix_review_queue_items "
        "DROP CONSTRAINT IF EXISTS ck_helix_review_queue_items_kind"
    )
    op.execute(
        "ALTER TABLE helix_review_queue_items "
        f"ADD CONSTRAINT ck_helix_review_queue_items_kind CHECK (kind IN ({values}))"
    )

    # ---- 4 · grants ------------------------------------------------------- #
    #
    # Asserted, not assumed: a silent zero on a revision that just created two
    # tables is a broken deployment, not a quiet success.
    granted = conn.execute(sa.text("SELECT helix_reconcile_grants()")).scalar_one()
    if not granted:
        raise RuntimeError(
            "helix_reconcile_grants() touched no relations after 0029; "
            "the tenancy conventions pack is not installed on this database."
        )


def downgrade() -> None:
    conn = op.get_bind()
    values = ", ".join(f"'{k}'" for k in _QUEUE_KINDS if k != "normalization")
    op.execute("DELETE FROM helix_review_queue_items WHERE kind = 'normalization'")
    op.execute(
        "ALTER TABLE helix_review_queue_items "
        "DROP CONSTRAINT IF EXISTS ck_helix_review_queue_items_kind"
    )
    op.execute(
        "ALTER TABLE helix_review_queue_items "
        f"ADD CONSTRAINT ck_helix_review_queue_items_kind CHECK (kind IN ({values}))"
    )
    conn.exec_driver_sql(
        """
        DROP TABLE IF EXISTS helix_semantic_mappings;
        DROP TABLE IF EXISTS helix_column_normalizations;
        """
    )
