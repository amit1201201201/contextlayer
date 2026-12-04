"""Which representation a product compiles its meaning into.

There is more than one defensible way to turn tables and documents into a
context graph, and they are good at different things: an OKF bundle of markdown
is portable and diffable, typed rows in Postgres scale and carry two clocks, RDF
in a triple store reasons, a property graph walks long paths. Which produces the
best *answers* on a particular customer's corpus is an empirical question, so
the Creator chooses and the platform measures.

**Stored on the product, not the lake**, because the product is the unit of
work: two products in one lake may legitimately compile differently.

**Nullable, meaning "the default".** Backfilling every existing product with
`pg_edges` would record a choice nobody made — and then a later change of
default would silently not apply to them. NULL says *"has not chosen"*, which is
the truth, and the resolver turns it into today's default at read time.

The CHECK deliberately lists the keys rather than accepting free text: a typo in
a method name would otherwise resolve to the default and compile the wrong way
round with no error anywhere.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0019_compilation_method"
down_revision = "0018_backfill_attribution"
branch_labels = None
depends_on = None

#: Kept in step with `app/compile/registry.py`. A method registered in code but
#: missing here cannot be saved; one here but not in code falls back to the
#: default at read time. `test_compilation_method.py` asserts the two agree.
METHODS = ("okf_files", "pg_edges", "fuseki_rdf", "neo4j_graphrag")


def upgrade() -> None:
    op.get_bind().exec_driver_sql(
        f"""
        ALTER TABLE helix_context_products
            ADD COLUMN IF NOT EXISTS compilation_method text;

        ALTER TABLE helix_context_products
            DROP CONSTRAINT IF EXISTS ck_helix_context_products_compilation_method;
        ALTER TABLE helix_context_products
            ADD CONSTRAINT ck_helix_context_products_compilation_method
            CHECK (compilation_method IS NULL
                   OR compilation_method IN ({', '.join(repr(m) for m in METHODS)}));
        """
    )

    op.execute(
        """
        COMMENT ON COLUMN helix_context_products.compilation_method IS
        'How this product turns sources into meaning. NULL means it has not '
        'chosen and gets the platform default at read time — recording a '
        'choice nobody made would freeze them out of a later default change.'
        """
    )

    conn = op.get_bind()
    n = conn.execute(sa.text("SELECT helix_reconcile_grants()")).scalar_one()
    if not n:
        raise RuntimeError("helix_reconcile_grants() touched no relations")


def downgrade() -> None:
    op.get_bind().exec_driver_sql(
        """
        ALTER TABLE helix_context_products
            DROP CONSTRAINT IF EXISTS ck_helix_context_products_compilation_method;
        ALTER TABLE helix_context_products DROP COLUMN IF EXISTS compilation_method;
        """
    )
