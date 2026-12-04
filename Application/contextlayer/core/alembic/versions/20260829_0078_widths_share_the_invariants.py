"""The embedding invariants were written for one column. Teach them the second.

`0077` added `embedding_2048` and its indexes, and the write still failed --
because three older rules each name `embedding` and only `embedding`:

  * `ck_helix_passages_embedding_complete` -- "vector, timestamp and model
    together, or none of them". Writing `embedding_2048` with `embedded_at` and
    `embedding_model_id` set trips it, because `embedding` is still NULL:

        CheckViolation: new row for relation "helix_passages" violates check
        constraint "ck_helix_passages_embedding_complete"

  * `helix_concept_embeddings.embedding` is **NOT NULL**, so a 2048-only row
    cannot be inserted at all.

  * `ck_helix_concept_embeddings_attributed` -- "a vector names its model and
    its width" -- is satisfied vacuously by a NULL `embedding`, so a 2048 row
    could carry no attribution and nothing would object.

All three are good rules. None of them was wrong; each was written when there
was one column, and each says `embedding` where it means "the vector". This
rewrites them to mean what they say.

WHAT IS NOT RELAXED. The invariants keep their force: a row still carries a
vector with its model and timestamp, or carries none. What changes is only
WHICH column counts as "the vector".

AND A ROW HOLDS ONE WIDTH, NOT TWO. `embedding_model_id` names a single model,
so a row with vectors in both columns has one that no longer matches its own
attribution -- a stale vector that still answers queries. The write path clears
the other column; this constraint makes that a rule rather than a habit.

Revision ID: 0078_widths_share_invariants

KEPT UNDER 32 CHARACTERS -- `alembic_version_helix.version_num` is varchar(32).
Revises: 0077_second_embedding_width
"""

from __future__ import annotations

from alembic import op

revision = "0078_widths_share_invariants"
down_revision = "0077_second_embedding_width"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # ---- passages: "the vector" means either column --------------------- #
    op.execute("ALTER TABLE helix_passages "
               "  DROP CONSTRAINT IF EXISTS ck_helix_passages_embedding_complete")
    op.execute(
        """
        ALTER TABLE helix_passages
          ADD CONSTRAINT ck_helix_passages_embedding_complete CHECK (
              (embedding IS NULL AND embedding_2048 IS NULL
               AND embedded_at IS NULL AND embedding_model_id IS NULL)
           OR ((embedding IS NOT NULL OR embedding_2048 IS NOT NULL)
               AND embedded_at IS NOT NULL AND embedding_model_id IS NOT NULL)
          )
        """
    )
    # ONE WIDTH PER ROW. `embedding_model_id` names one model; a row holding
    # both widths has a vector that disagrees with its own attribution.
    op.execute("ALTER TABLE helix_passages "
               "  DROP CONSTRAINT IF EXISTS ck_helix_passages_one_width")
    op.execute(
        "ALTER TABLE helix_passages ADD CONSTRAINT ck_helix_passages_one_width "
        "  CHECK (embedding IS NULL OR embedding_2048 IS NULL)"
    )

    # ---- concept embeddings: the column may be empty now ---------------- #
    #
    # NOT NULL was correct while `embedding` was the only place a vector could
    # go. It now means "every row must carry a 1536-wide vector", which refuses
    # every 2048 row outright.
    op.execute("ALTER TABLE helix_concept_embeddings "
               "  ALTER COLUMN embedding DROP NOT NULL")

    # A row must still carry a vector SOMEWHERE -- dropping NOT NULL without
    # this would permit a row with no vector at all, which the old schema could
    # not express and nothing downstream expects.
    op.execute("ALTER TABLE helix_concept_embeddings "
               "  DROP CONSTRAINT IF EXISTS ck_helix_concept_embeddings_has_vector")
    op.execute(
        "ALTER TABLE helix_concept_embeddings "
        "  ADD CONSTRAINT ck_helix_concept_embeddings_has_vector "
        "  CHECK (embedding IS NOT NULL OR embedding_2048 IS NOT NULL)"
    )
    op.execute("ALTER TABLE helix_concept_embeddings "
               "  DROP CONSTRAINT IF EXISTS ck_helix_concept_embeddings_one_width")
    op.execute(
        "ALTER TABLE helix_concept_embeddings "
        "  ADD CONSTRAINT ck_helix_concept_embeddings_one_width "
        "  CHECK (embedding IS NULL OR embedding_2048 IS NULL)"
    )

    # Attribution, for whichever column holds the vector.
    op.execute("ALTER TABLE helix_concept_embeddings "
               "  DROP CONSTRAINT IF EXISTS ck_helix_concept_embeddings_attributed")
    op.execute(
        """
        ALTER TABLE helix_concept_embeddings
          ADD CONSTRAINT ck_helix_concept_embeddings_attributed CHECK (
              (embedding IS NULL AND embedding_2048 IS NULL)
           OR (model_id IS NOT NULL AND dim IS NOT NULL)
          )
        """
    )

    op.execute("SELECT helix_reconcile_grants()")


def downgrade() -> None:
    # Any 2048-only concept row would violate the restored NOT NULL, so it goes.
    # There is nowhere to put it: that is what the narrower schema means.
    op.execute("DELETE FROM helix_concept_embeddings "
               " WHERE embedding IS NULL AND embedding_2048 IS NOT NULL")
    op.execute("UPDATE helix_passages "
               "   SET embedded_at = NULL, embedding_model_id = NULL, "
               "       embedding_2048 = NULL "
               " WHERE embedding IS NULL AND embedding_2048 IS NOT NULL")

    for table in ("helix_passages", "helix_concept_embeddings"):
        op.execute(f"ALTER TABLE {table} DROP CONSTRAINT IF EXISTS ck_{table}_one_width")
    op.execute("ALTER TABLE helix_concept_embeddings "
               "  DROP CONSTRAINT IF EXISTS ck_helix_concept_embeddings_has_vector")
    op.execute("ALTER TABLE helix_concept_embeddings "
               "  ALTER COLUMN embedding SET NOT NULL")

    op.execute("ALTER TABLE helix_concept_embeddings "
               "  DROP CONSTRAINT IF EXISTS ck_helix_concept_embeddings_attributed")
    op.execute("ALTER TABLE helix_concept_embeddings "
               "  ADD CONSTRAINT ck_helix_concept_embeddings_attributed "
               "  CHECK (embedding IS NULL OR (model_id IS NOT NULL AND dim IS NOT NULL))")

    op.execute("ALTER TABLE helix_passages "
               "  DROP CONSTRAINT IF EXISTS ck_helix_passages_embedding_complete")
    op.execute(
        """
        ALTER TABLE helix_passages
          ADD CONSTRAINT ck_helix_passages_embedding_complete CHECK (
              (embedding IS NULL AND embedded_at IS NULL AND embedding_model_id IS NULL)
           OR (embedding IS NOT NULL AND embedded_at IS NOT NULL
               AND embedding_model_id IS NOT NULL)
          )
        """
    )
    op.execute("SELECT helix_reconcile_grants()")
