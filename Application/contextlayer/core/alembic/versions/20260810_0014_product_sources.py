"""Which sources a Context Product compiles from.

**The defect this closes.** A product's overview listed every active connection
in the organisation under "Sources it reads", from a query with no filter on it
at all — not by product, not by lake, not even by workspace. The caption beside
it said *"Connections bind to the LAKE and are read by every product in it"*,
which is wrong twice: `helix_connections` carries `workspace_id` and no
`lake_id`, so connections do not bind to a lake, and the query did not filter on
the workspace either. A creator opening a brand-new product was told it reads
three databases it had never been asked about.

**Why a new table rather than a column.** The relationship is many-to-many and
carries its own facts — who bound it, when, and why it was dropped — so it is an
entity, not a foreign key. `helix_instance_source_bindings` already exists and is
NOT this: that one binds a **frozen product version** to a physical instance for
runtime reads (`non_prod_replica` | `production_readonly_masked` | `none`). This
one is the **compile-time** question — which sources this product's own meaning
layer is authored from — and the two answers differ legitimately: a product may
compile from a warehouse and read a masked replica at run time.

**Absence means "all", deliberately.** A product with no rows here reads every
source bound to its lake's workspace. That keeps the two-layer overlay's default
intact — a product that has expressed no opinion inherits the lake's world — and
means this migration changes no existing behaviour on the day it lands. Only a
product that has actually chosen gets narrowed.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0014_product_sources"
down_revision = "0013_consumption"
branch_labels = None
depends_on = None


DDL = """
CREATE TABLE IF NOT EXISTS helix_product_source_bindings (
    id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    org_id          uuid NOT NULL,

    product_id      uuid NOT NULL,
    connection_id   uuid NOT NULL,

    -- Who chose, and when. A source set that changed under somebody is the
    -- first question asked when a compile produces different concepts than it
    -- did last week, and "the config changed at some point" is not an answer.
    bound_by        uuid NOT NULL,
    bound_at        timestamptz NOT NULL DEFAULT now(),

    -- Unbinding is a supersession, never a DELETE: the record of what a past
    -- compile actually read has to survive the decision to stop reading it,
    -- or the provenance of concepts already authored points at nothing.
    unbound_at      timestamptz,
    unbound_by      uuid,
    unbound_reason  text,

    data_class      text NOT NULL DEFAULT 'operational_metadata',
    created_at      timestamptz NOT NULL DEFAULT now(),
    updated_at      timestamptz,

    CONSTRAINT uq_helix_product_source_bindings_org UNIQUE (org_id, id),

    -- An unbinding has both halves or neither. Half a supersession reads as a
    -- live binding to every query that filters on `unbound_at IS NULL`.
    CONSTRAINT ck_helix_product_source_bindings_unbound_pair
        CHECK ((unbound_at IS NULL) = (unbound_by IS NULL))
);

-- One LIVE binding per (product, connection). Partial, so the same source can
-- be bound, dropped and bound again — which is ordinary, and which a total
-- unique index would refuse on the second bind.
CREATE UNIQUE INDEX IF NOT EXISTS uq_helix_product_source_bindings_live
    ON helix_product_source_bindings (org_id, product_id, connection_id)
    WHERE unbound_at IS NULL;

CREATE INDEX IF NOT EXISTS ix_helix_product_source_bindings_product
    ON helix_product_source_bindings (org_id, product_id)
    WHERE unbound_at IS NULL;

-- Composite FKs, never single-column: an FK check executes in a context that
-- BYPASSES row-level security, so a single-column reference into a tenant table
-- leaks existence across organisations through referential errors alone.
ALTER TABLE helix_product_source_bindings
    DROP CONSTRAINT IF EXISTS fk_helix_product_source_bindings_product;
ALTER TABLE helix_product_source_bindings
    ADD CONSTRAINT fk_helix_product_source_bindings_product
    FOREIGN KEY (org_id, product_id)
    REFERENCES helix_context_products (org_id, id) ON DELETE CASCADE;

ALTER TABLE helix_product_source_bindings
    DROP CONSTRAINT IF EXISTS fk_helix_product_source_bindings_connection;
ALTER TABLE helix_product_source_bindings
    ADD CONSTRAINT fk_helix_product_source_bindings_connection
    FOREIGN KEY (org_id, connection_id)
    REFERENCES helix_connections (org_id, id) ON DELETE CASCADE;
"""


def upgrade() -> None:
    op.get_bind().exec_driver_sql(DDL)

    op.execute("SELECT helix_apply_tenancy('helix_product_source_bindings'::regclass)")

    op.execute(
        """
        COMMENT ON TABLE helix_product_source_bindings IS
        'Which sources a Context Product compiles its own meaning layer from. '
        'NO ROWS MEANS ALL — a product that has expressed no opinion reads '
        'every source in its workspace. Distinct from '
        'helix_instance_source_bindings, which binds a frozen VERSION to a '
        'physical instance for runtime reads.'
        """
    )

    conn = op.get_bind()
    n = conn.execute(sa.text("SELECT helix_reconcile_grants()")).scalar_one()
    if not n:
        raise RuntimeError("helix_reconcile_grants() touched no relations")


def downgrade() -> None:
    op.get_bind().exec_driver_sql("DROP TABLE IF EXISTS helix_product_source_bindings;")
