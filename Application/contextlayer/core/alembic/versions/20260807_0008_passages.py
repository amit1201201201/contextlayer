"""Passages — the evidence layer beneath the concepts.

A document today becomes **one** `Document` concept with its entire text in
`body_md`. For a two-page note that is fine. For a 180-page insurance policy it
fails three ways at once, and the third is the one that matters:

* the body alone exceeds any sensible context budget;
* embedding it produces a single averaged vector that means nothing;
* and there is **nothing to cite**. The best a citation can say is "the policy
  PDF", which is not an answer an auditor accepts.

So the document's *text* moves here, split into passages that each know their
page and their heading path, while the `Document` concept remains what it always
was — the governed record of the document: title, source, owner, sensitivity,
summary, certification. That concept is still what OKF serialises.

**Passages are not concepts, and this is not a distinction of taste.** They are
never registered as a node type, never certified, never versioned, and never
part of the ontology. They are grounding. Where a passage contains something
that *means* something — a definition, a rule — a human promotes it into a real
concept, and that concept carries a `grounded_in` edge back to the passage that
justified it. The ratio is the point: twenty thousand documents produce roughly
six hundred thousand passages and perhaps six hundred concepts.

Three consequences follow, and each shows up in the DDL:

1. **Passages are replaced, not superseded.** A concept's history is governance
   evidence, so concepts supersede and keep every revision. A passage is a
   derived artifact of a conversion run; when a document is re-converted the old
   passages are deleted and new ones written. There is therefore no
   `recorded_from`/`recorded_to` pair here, deliberately — carrying bitemporality
   on a derived artifact would imply an audit trail that does not exist.
2. **`ON DELETE CASCADE` from the document.** A passage without its document is
   unreachable and uncitable. Orphans here would be pure cost.
3. **`halfvec`, not `vector`.** Two bytes per dimension instead of four. At
   600k passages that is 1.8 GB rather than 3.6 GB before index overhead, for a
   recall difference that is not measurable at 1536 dimensions. The choice is
   made now because it is free while the table is empty and expensive later.
   `helix_concept_embeddings` is still `vector(1536)` and is also still empty —
   Phase 2 should align it while that remains true.

Revision ID: 0008_passages
Revises: 0007_discovered_uniq
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0008_passages"
down_revision = "0007_discovered_uniq"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE helix_passages (
            id                  uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            org_id              uuid NOT NULL,
            lake_id             uuid NOT NULL,
            -- NULL means the shared lake layer; set means this product's own
            -- layer. Same overlay rule as concepts, so a product that forks a
            -- document's meaning forks its evidence with it.
            product_id          uuid,
            document_concept_id uuid NOT NULL,
            connection_id       uuid,

            -- Position within the document. Ordinal is the reading order, which
            -- is not always page order: a sidebar on page 3 may belong after the
            -- body text of page 4.
            ordinal             integer NOT NULL,
            text                text NOT NULL,

            -- What this passage IS, because the retrieval budget should not
            -- spend itself on page furniture, and a table must never be
            -- summarised as though it were prose.
            kind                text NOT NULL DEFAULT 'prose',

            -- A passage may span pages. Both are recorded so a citation can say
            -- "pages 11-12" rather than guessing.
            page_from           integer,
            page_to             integer,

            -- The author's own structure. `section` is the nearest heading;
            -- `heading_path` is the full trail from the document title down.
            -- This is what makes "(b) dental treatment" legible as an exclusion
            -- rather than a coverage statement.
            section             text,
            heading_path        text[] NOT NULL DEFAULT '{}',

            token_count         integer NOT NULL DEFAULT 0,
            char_count          integer NOT NULL,

            -- Hash of the normalised text. Re-converting an unchanged document
            -- must cost zero model calls, and Pulse must be able to re-embed
            -- ONLY the passages that actually moved.
            content_hash        text NOT NULL,

            -- How the text was obtained: 'docling/pdf', 'docling/ocr:tesseract',
            -- 'docling/docx'. An answer sourced from OCR carries more risk than
            -- one sourced from a text layer, and a reader is entitled to know.
            extraction          text NOT NULL,

            embedding           halfvec(1536),
            embedding_model_id  text,
            embedded_at         timestamptz,

            data_class          text NOT NULL DEFAULT 'internal',
            created_at          timestamptz NOT NULL DEFAULT now(),
            updated_at          timestamptz NOT NULL DEFAULT now(),

            -- Composite FK, never a single-column one. A single-column FK into a
            -- tenant table is checked in a context that BYPASSES row-level
            -- security, so a referential error leaks the existence of another
            -- tenant's row.
            CONSTRAINT fk_helix_passages_document
                FOREIGN KEY (org_id, document_concept_id)
                REFERENCES helix_concepts (org_id, id) ON DELETE CASCADE,

            CONSTRAINT uq_helix_passages_position
                UNIQUE (org_id, document_concept_id, ordinal),

            CONSTRAINT ck_helix_passages_kind CHECK (
                kind IN ('prose','table','list','heading','caption','code','furniture')),

            -- A page range that runs backwards is a bug in the converter, and
            -- it should surface as a failed write rather than as a citation
            -- that reads "pages 12-11".
            CONSTRAINT ck_helix_passages_pages CHECK (
                page_from IS NULL OR page_to IS NULL OR page_from <= page_to),

            -- An embedding and its provenance travel together. Half of the pair
            -- alone means the row cannot be attributed to a model, which makes
            -- a later model swap unauditable.
            CONSTRAINT ck_helix_passages_embedding_complete CHECK (
                (embedding IS NULL AND embedded_at IS NULL AND embedding_model_id IS NULL)
                OR
                (embedding IS NOT NULL AND embedded_at IS NOT NULL
                 AND embedding_model_id IS NOT NULL)),

            CONSTRAINT ck_helix_passages_text_present CHECK (length(text) > 0)
        )
        """
    )

    # Reading a document back in order — the document viewer's only query.
    op.execute(
        "CREATE INDEX ix_helix_passages_doc ON helix_passages "
        "(org_id, document_concept_id, ordinal)"
    )
    # The re-embedding short-circuit, and Pulse's changed-passage lookup.
    op.execute(
        "CREATE INDEX ix_helix_passages_hash ON helix_passages (org_id, content_hash)"
    )
    # Lake-scoped ANN prunes here before it touches the HNSW graph.
    op.execute(
        "CREATE INDEX ix_helix_passages_lake ON helix_passages (org_id, lake_id, kind)"
    )
    # The work queue: which passages still need embedding. Partial, because the
    # answer is empty in the steady state and a full index would be dead weight.
    op.execute(
        "CREATE INDEX ix_helix_passages_unembedded ON helix_passages "
        "(org_id, lake_id) WHERE embedding IS NULL"
    )
    # Vector search. m=16 / ef_construction=64 matches helix_concept_embeddings,
    # so the two indexes behave alike rather than needing separate tuning.
    op.execute(
        "CREATE INDEX ix_helix_passages_hnsw ON helix_passages "
        "USING hnsw (embedding halfvec_cosine_ops) WITH (m = 16, ef_construction = 64)"
    )

    op.execute("SELECT helix_apply_tenancy('helix_passages'::regclass)")

    op.execute(
        """
        COMMENT ON TABLE helix_passages IS
        'Evidence layer: document text split on the author''s own structure. '
        'NOT concepts — never certified, never in the ontology, replaced rather '
        'than superseded when a document is re-converted.'
        """
    )

    conn = op.get_bind()
    n = conn.execute(sa.text("SELECT helix_reconcile_grants()")).scalar_one()
    if not n:
        raise RuntimeError("helix_reconcile_grants() touched no relations")


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS helix_passages")
