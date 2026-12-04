"""A second embedding width, stored beside the first rather than instead of it.

`halfvec` is a FIXED-WIDTH type and an HNSW index needs a fixed width to build,
so one column cannot hold both 1536- and 2048-wide vectors. That is pgvector,
not a policy — which is why a 2048-wide model could not be indexed at all and
Compose reported "the model returned 2048-dimensional vectors; this deployment
stores 1536", then fell back to lexical retrieval.

`db/types.py` already named the intended escapes:

    native Matryoshka truncation where the provider supports it, a projection
    matrix where it does not

Both are unavailable here. `nvidia/nemotron-3-embed-1b` refuses truncation --
`"dimensions must be one of 2048"` -- and the projection matrix was documented
and never written. So the third option: give the second width its own column.

WHY A COLUMN AND NOT A WIDER ONE
--------------------------------
Widening `embedding` to 2048 would invalidate every vector already stored, and
would solve nothing the next time a model returns 1024. A column per width
costs one nullable column and one index per width actually in use, and rows of
different widths simply never meet -- which is correct, because a 1536 vector
and a 2048 vector are not comparable and any query that mixed them would return
confident nonsense.

NOTHING IS RE-EMBEDDED. Existing rows keep `embedding`; a product built with a
2048-wide model fills `embedding_2048`. The two are independent, and a lake may
hold both.

Revision ID: 0077_second_embedding_width

KEPT UNDER 32 CHARACTERS -- `alembic_version_helix.version_num` is varchar(32).
Revises: 0076_a_verb_declares_symmetry
"""

from __future__ import annotations

from alembic import op

revision = "0077_second_embedding_width"
down_revision = "0076_a_verb_declares_symmetry"
branch_labels = None
depends_on = None

#: The widths this deployment can store, and the column each lives in. Adding a
#: third means one more entry, one more column and one more index -- and no
#: change to any query, because every read resolves its column from here.
WIDTHS = {2048: "embedding_2048"}

TABLES = ("helix_passages", "helix_concept_embeddings")


def upgrade() -> None:
    for dim, column in WIDTHS.items():
        for table in TABLES:
            op.execute(
                f"ALTER TABLE {table} ADD COLUMN IF NOT EXISTS {column} halfvec({dim})"
            )
            # HNSW, cosine, same operator class as the 1536 index beside it.
            # Built unconditionally rather than lazily: an index created on
            # first use is created while somebody waits, on a table that by
            # then has rows.
            op.execute(
                f"CREATE INDEX IF NOT EXISTS ix_{table}_hnsw_{dim} "
                f"  ON {table} USING hnsw ({column} halfvec_cosine_ops)"
            )

    # The dimension domain sanctions what a registration may DECLARE. It listed
    # 1536 and 3072; a registration at 2048 was refused here before any vector
    # existed to store.
    op.execute("ALTER DOMAIN helix_embedding_dim_t DROP CONSTRAINT IF EXISTS "
               "helix_embedding_dim_t_check")
    op.execute("ALTER DOMAIN helix_embedding_dim_t ADD CONSTRAINT "
               "helix_embedding_dim_t_check CHECK (VALUE IN (1536, 2048, 3072))")

    op.execute("SELECT helix_reconcile_grants()")


def downgrade() -> None:
    # The columns go, and with them any vector stored at the new width. That is
    # the honest downgrade: there is nowhere else to put a 2048-wide vector, and
    # silently truncating one to fit `embedding` would leave a number that looks
    # like an embedding and retrieves like noise.
    for dim, column in WIDTHS.items():
        for table in TABLES:
            op.execute(f"DROP INDEX IF EXISTS ix_{table}_hnsw_{dim}")
            op.execute(f"ALTER TABLE {table} DROP COLUMN IF EXISTS {column}")

    op.execute("ALTER DOMAIN helix_embedding_dim_t DROP CONSTRAINT IF EXISTS "
               "helix_embedding_dim_t_check")
    op.execute("ALTER DOMAIN helix_embedding_dim_t ADD CONSTRAINT "
               "helix_embedding_dim_t_check CHECK (VALUE IN (1536, 3072))")
    op.execute("SELECT helix_reconcile_grants()")
