"""The semantics a catalogue cannot state, cached against the schema it describes.

**A context layer is the meaning, not the diagram.** Tables, columns and foreign
keys are free and exact, and they say almost nothing a person or an agent needs:
that `cust_mstr` is a Customer, that this table is one row per order LINE rather
than per order, that `status='X'` means deleted, that these two columns join even
though nobody declared a key. That is judgement, it comes from a model, and
without it the graph is a schema diagram with better labels.

**So why cache it rather than derive it every build.** Enrichment is the only
expensive part of building a context graph over a database — the projection
itself is deterministic and free. A nightly rebuild that re-derived the same
sentences about the same unchanged tables would pay for them every night and
produce a slightly different graph each time, because a model asked twice
answers twice.

`enrichment_hash` fingerprints the STRUCTURE the enrichment describes: table and
column names, types, and declared keys. Unchanged schema, unchanged hash, cached
answer, no model call. A column added anywhere invalidates it and the next build
re-derives — which is the moment the description is actually stale, and the only
moment paying again is worth anything.

The fingerprint deliberately ignores row counts and freshness: a table that grew
overnight has not changed what it MEANS, and a hash that moved on volume would
re-enrich the whole estate daily for no semantic gain.
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0051_graph_enrichment"
down_revision = "0050_graph_ontology"
branch_labels = None
depends_on = None

TABLE = "helix_graph_ontologies"


def upgrade() -> None:
    op.add_column(
        TABLE,
        #: `{tables: {qualified_name: {...}}, entities: {key: {...}},
        #:   inferred_relationships: [...]}`
        #:
        #: Stored beside the ontology rather than in its own table because it is
        #: derived FROM this ontology against these sources — it has no meaning
        #: apart from the row it hangs on, and superseding the ontology must
        #: discard it rather than leave it pointing at a schema nobody agreed to.
        sa.Column(
            "enrichment",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
    )
    op.add_column(
        TABLE,
        #: The fingerprint of the structure `enrichment` describes. NULL means
        #: never enriched; a mismatch means the schema moved and the cached
        #: sentences are describing something that is no longer there.
        sa.Column("enrichment_hash", sa.Text(), nullable=True),
    )
    op.add_column(
        TABLE,
        sa.Column("enriched_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        TABLE,
        sa.Column("enriched_by_model", sa.Text(), nullable=True),
    )


def downgrade() -> None:
    for column in ("enriched_by_model", "enriched_at", "enrichment_hash", "enrichment"):
        op.drop_column(TABLE, column)
