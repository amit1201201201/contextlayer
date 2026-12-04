"""Align concept embeddings with passages: halfvec, and a model that is recorded.

Two changes to `helix_concept_embeddings`, both free **only while the table is
empty**, which it is — 0 rows at the time of writing. Doing this later means
re-embedding the estate.

**1 · `vector(1536)` becomes `halfvec(1536)`.** Two bytes per dimension instead
of four. On the projected corpus — 20,000 documents, roughly 600,000 passages —
that is 1.8 GB rather than 3.6 GB before index overhead, for a recall difference
that is not measurable at 1536 dimensions. `helix_passages` was created as
`halfvec` in 0008; leaving concepts as `vector` would mean two vector types, two
index types, and a retrieval layer that has to know which table it is querying.

**2 · A CHECK that an embedding carries its provenance.** The columns
`model_id` and `dim` existed and nothing required them to be populated
alongside the vector. A row with a vector and no `model_id` is unattributable,
and unattributable vectors are what make a model swap unsafe: two models do not
share a vector space, so a table holding both returns confidently-ranked
nonsense, and without `model_id` there is no way to find which rows to rebuild.

The same constraint already guards `helix_passages`. Making them agree means one
rule rather than two, and the rule is: **a vector and the identity of the model
that produced it travel together, or neither is stored.**

Revision ID: 0009_embedding_align
Revises: 0008_passages
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0009_embedding_align"
down_revision = "0008_passages"
branch_labels = None
depends_on = None


def upgrade() -> None:
    conn = op.get_bind()

    # This migration is only free on an empty table. On a populated one the type
    # change would silently halve the precision of every stored vector, and the
    # CHECK would fail against any row written before it existed. Refusing is
    # the correct behaviour: the operator needs to re-embed deliberately.
    rows = conn.execute(sa.text("SELECT count(*) FROM helix_concept_embeddings")).scalar_one()
    if rows:
        raise RuntimeError(
            f"helix_concept_embeddings holds {rows} rows. This migration converts "
            "vector(1536) to halfvec(1536), which would silently reduce the "
            "precision of existing vectors. Re-embed deliberately instead: "
            "TRUNCATE the table, run this migration, then run the embedding job."
        )

    # The HNSW index is bound to the column type and must be rebuilt around it.
    op.execute("DROP INDEX IF EXISTS helix_concept_embeddings_hnsw")
    op.execute(
        "ALTER TABLE helix_concept_embeddings "
        "ALTER COLUMN embedding TYPE halfvec(1536) USING embedding::halfvec(1536)"
    )
    op.execute(
        "CREATE INDEX helix_concept_embeddings_hnsw ON helix_concept_embeddings "
        "USING hnsw (embedding halfvec_cosine_ops) WITH (m = 16, ef_construction = 64)"
    )

    op.execute(
        """
        ALTER TABLE helix_concept_embeddings
          ADD CONSTRAINT ck_helix_concept_embeddings_attributed CHECK (
              embedding IS NULL
              OR (model_id IS NOT NULL AND dim IS NOT NULL)
          )
        """
    )

    op.execute(
        """
        COMMENT ON COLUMN helix_concept_embeddings.model_id IS
        'Which model produced this vector. Required whenever a vector is present: '
        'two models do not share a vector space, so a swap must be able to find '
        'exactly which rows to rebuild.'
        """
    )

    n = conn.execute(sa.text("SELECT helix_reconcile_grants()")).scalar_one()
    if not n:
        raise RuntimeError("helix_reconcile_grants() touched no relations")


def downgrade() -> None:
    op.execute(
        "ALTER TABLE helix_concept_embeddings "
        "DROP CONSTRAINT IF EXISTS ck_helix_concept_embeddings_attributed"
    )
    op.execute("DROP INDEX IF EXISTS helix_concept_embeddings_hnsw")
    op.execute(
        "ALTER TABLE helix_concept_embeddings "
        "ALTER COLUMN embedding TYPE vector(1536) USING embedding::vector(1536)"
    )
    op.execute(
        "CREATE INDEX helix_concept_embeddings_hnsw ON helix_concept_embeddings "
        "USING hnsw (embedding vector_cosine_ops) WITH (m = 16, ef_construction = 64)"
    )
