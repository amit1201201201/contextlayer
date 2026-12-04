"""Terminology as rows — SKOS labels, with a language and a state.

A concept has exactly one label today: `helix_concepts.title`. Everything else a
thing is called lives untyped inside `frontmatter` — an `aliases` array the
ontology engine writes and a `synonyms` chip list the editor writes, neither
read by retrieval, neither carrying a language, and neither able to say that a
term is *deprecated* rather than merely alternative.

That is the difference between a vocabulary and a name. SKOS models it as
`prefLabel` / `altLabel` / `hiddenLabel`, each language-tagged, and the
distinction is load-bearing:

* an **alternate** label is what people actually type, so it must reach the
  lexical seed or search misses the concept;
* a **deprecated** label must still MATCH — somebody searching an old term
  should find the current concept — while never being *displayed*, or the
  retirement never lands;
* a **language tag** is what stops an English label and its translation from
  looking like two competing names for one thing.

Product-scoped like everything else, so a product can call a shared concept
something its own people use without renaming it for the lake.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0034_terms"
down_revision = "0033_ontology_profile"
branch_labels = None
depends_on = None


def upgrade() -> None:
    conn = op.get_bind()

    conn.exec_driver_sql(
        """
        CREATE TABLE IF NOT EXISTS helix_terms (
            id           uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            org_id       uuid        NOT NULL,
            lake_id      uuid        NOT NULL,
            product_id   uuid            NULL,
            concept_id   uuid        NOT NULL,

            term         text        NOT NULL,
            -- SKOS's own three, plus `acronym` because an acronym behaves
            -- differently from a general alternate: it is short, it collides
            -- across domains, and it should not be expanded in a title.
            kind         text        NOT NULL DEFAULT 'alternate',
            -- BCP 47. Defaulted rather than nullable: an untagged label in a
            -- multilingual lake is a label nothing can rank, and "unknown
            -- language" is a state that spreads.
            language     text        NOT NULL DEFAULT 'en',
            -- skos:notation — a code in a scheme, not a name. Kept apart from
            -- `term` so a code is never rendered as a label.
            notation     text            NULL,

            -- Where it came from, so a steward can tell a machine suggestion
            -- from a decision. No default: an unattributed term is one nobody
            -- can evaluate.
            source       text        NOT NULL,
            state        text        NOT NULL DEFAULT 'proposed',
            approved_by  uuid            NULL,
            approved_at  timestamptz     NULL,

            data_class   text        NOT NULL DEFAULT 'operational_metadata',
            created_at   timestamptz NOT NULL DEFAULT now(),
            updated_at   timestamptz     NULL,

            CONSTRAINT uq_helix_terms_org_id UNIQUE (org_id, id),
            CONSTRAINT ck_helix_terms_kind CHECK (
                kind IN ('preferred','alternate','deprecated','acronym')),
            CONSTRAINT ck_helix_terms_state CHECK (
                state IN ('proposed','approved','rejected')),
            CONSTRAINT ck_helix_terms_source CHECK (
                source IN ('ontology-engine','steward','import','backfill')),
            CONSTRAINT ck_helix_terms_nonempty CHECK (length(btrim(term)) > 0),
            CONSTRAINT ck_helix_terms_approved CHECK (
                (approved_at IS NULL) = (approved_by IS NULL)),
            CONSTRAINT ck_helix_terms_approved_state CHECK (
                state <> 'approved' OR approved_at IS NOT NULL)
        );

        -- One spelling of one term per concept per language. `product_id` is in
        -- the key, so NULLS NOT DISTINCT: without it two lake-shared rows for
        -- the same term stop colliding and the duplicate this prevents comes
        -- back one layer down.
        CREATE UNIQUE INDEX IF NOT EXISTS uq_helix_terms_spelling
            ON helix_terms (org_id, concept_id, product_id, language, lower(term))
            NULLS NOT DISTINCT;

        -- THE RETRIEVAL READ: term -> concept, within a layer. Lower-cased
        -- because a lexical seed matches case-insensitively and an index on the
        -- raw column would not be used.
        CREATE INDEX IF NOT EXISTS ix_helix_terms_lookup
            ON helix_terms (org_id, lake_id, product_id, lower(term))
            WHERE state = 'approved';

        CREATE INDEX IF NOT EXISTS ix_helix_terms_concept
            ON helix_terms (org_id, concept_id);

        ALTER TABLE helix_terms DROP CONSTRAINT IF EXISTS fk_terms_lake_id;
        ALTER TABLE helix_terms ADD CONSTRAINT fk_terms_lake_id
            FOREIGN KEY (org_id, lake_id) REFERENCES helix_lakes (org_id, id)
            ON DELETE CASCADE;

        ALTER TABLE helix_terms DROP CONSTRAINT IF EXISTS fk_terms_concept_id;
        ALTER TABLE helix_terms ADD CONSTRAINT fk_terms_concept_id
            FOREIGN KEY (org_id, concept_id)
            REFERENCES helix_concepts (org_id, id) ON DELETE CASCADE;

        ALTER TABLE helix_terms DROP CONSTRAINT IF EXISTS fk_terms_product_id;
        ALTER TABLE helix_terms ADD CONSTRAINT fk_terms_product_id
            FOREIGN KEY (org_id, product_id)
            REFERENCES helix_context_products (org_id, id) ON DELETE CASCADE;
        """
    )

    op.execute("SELECT helix_apply_tenancy('helix_terms'::regclass)")

    op.execute(
        """
        COMMENT ON TABLE helix_terms IS
        'SKOS labels as rows: preferred / alternate / deprecated / acronym, each '
        'language-tagged and separately approvable. A deprecated term still '
        'MATCHES so an old name finds the current concept, and is never '
        'displayed so the retirement lands.'
        """
    )

    granted = conn.execute(sa.text("SELECT helix_reconcile_grants()")).scalar_one()
    if not granted:
        raise RuntimeError(
            "helix_reconcile_grants() touched no relations after 0034; the "
            "tenancy conventions pack is not installed on this database."
        )


def downgrade() -> None:
    op.get_bind().exec_driver_sql("DROP TABLE IF EXISTS helix_terms;")
