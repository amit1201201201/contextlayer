"""A compile scope chooses its MODELS, exactly as it chooses its sources.

Model choice lived in two places and neither was the one a builder works in.
Org-wide task-slot mappings sat in the Catalogue, where a platform admin binds
one model per slot for the whole organisation; and a per-call `X-Helix-Model`
header let whoever was on screen pick a model for that request alone. Between
them there was no way to say the thing people actually want to say: *this lake
is built with this model.*

So this mirrors `helix_source_bindings` deliberately, down to the layering:

    (lake_id = L, product_id IS NULL)  the LAKE's model choice
    (lake_id = L, product_id = P)      that product's model choice

and resolution walks the same ladder every other overlay in this platform
walks — **the product's choice, then its lake's, then the org's slot mapping,
then the deterministic fallback each call site already declares.** Nothing loses
a behaviour it had; a scope that has expressed no opinion resolves exactly as it
did before this table existed.

`slot_key` is the existing task-slot vocabulary (`autopilot.plan`,
`graph.induct`, `index.embed`, …) rather than a new one, because the whole point
is that the same seam resolves it. `eval.judge` is refused at the API rather
than in the schema: the judge carve-out is a policy about who may choose, and
policies belong where they can carry a message explaining themselves.
"""

from __future__ import annotations

from alembic import op

revision = "0025_scope_model_bindings"
down_revision = "0024_domain_predicates"
branch_labels = None
depends_on = None


def upgrade() -> None:
    conn = op.get_bind()

    conn.exec_driver_sql(
        """
        CREATE TABLE IF NOT EXISTS helix_model_bindings (
            org_id            uuid        NOT NULL,
            id                uuid        NOT NULL DEFAULT gen_random_uuid(),
            lake_id           uuid        NOT NULL,
            product_id        uuid            NULL,
            slot_key          text        NOT NULL,
            model_endpoint_id uuid        NOT NULL,
            chosen_by         uuid            NULL,
            reason            text            NULL,
            created_at        timestamptz NOT NULL DEFAULT now(),
            updated_at        timestamptz NOT NULL DEFAULT now(),
            PRIMARY KEY (org_id, id)
        );

        -- One model per slot per scope. The upsert path depends on this, and
        -- without it a double-click on Save silently produces two bindings and
        -- resolution starts depending on insert order.
        CREATE UNIQUE INDEX IF NOT EXISTS uq_helix_model_bindings_scope
            ON helix_model_bindings (
                org_id, lake_id, COALESCE(product_id, '00000000-0000-0000-0000-000000000000'::uuid), slot_key
            );

        CREATE INDEX IF NOT EXISTS ix_helix_model_bindings_lake
            ON helix_model_bindings (org_id, lake_id);
        """
    )

    # A binding must not outlive the lake, the product or the registration it
    # points at. ON DELETE CASCADE on the scope; RESTRICT on the registration,
    # because deleting a model that a lake is actively built with should fail
    # loudly rather than silently drop the lake back to a different model.
    conn.exec_driver_sql(
        """
        ALTER TABLE helix_model_bindings
            DROP CONSTRAINT IF EXISTS fk_helix_model_bindings_lake;
        ALTER TABLE helix_model_bindings
            ADD CONSTRAINT fk_helix_model_bindings_lake
            FOREIGN KEY (org_id, lake_id) REFERENCES helix_lakes (org_id, id)
            ON DELETE CASCADE;

        ALTER TABLE helix_model_bindings
            DROP CONSTRAINT IF EXISTS fk_helix_model_bindings_product;
        ALTER TABLE helix_model_bindings
            ADD CONSTRAINT fk_helix_model_bindings_product
            FOREIGN KEY (org_id, product_id) REFERENCES helix_context_products (org_id, id)
            ON DELETE CASCADE;

        ALTER TABLE helix_model_bindings
            DROP CONSTRAINT IF EXISTS fk_helix_model_bindings_model;
        ALTER TABLE helix_model_bindings
            ADD CONSTRAINT fk_helix_model_bindings_model
            FOREIGN KEY (org_id, model_endpoint_id)
            REFERENCES helix_model_registrations (org_id, id)
            ON DELETE RESTRICT;
        """
    )

    # RLS, on the same terms as every other tenant table — `helix_current_org()`
    # and the policy name `tenant_isolation`, both of which every other table in
    # this lineage uses. Writing the predicate as a raw `current_setting` here
    # instead was a silent divergence: the table read fine and every INSERT was
    # refused, which reads as a permissions bug rather than a typo.
    #
    # A binding names which model an org's lake reasons with — exactly the kind
    # of row that must never cross a tenant boundary.
    conn.exec_driver_sql(
        """
        ALTER TABLE helix_model_bindings ENABLE ROW LEVEL SECURITY;
        ALTER TABLE helix_model_bindings FORCE ROW LEVEL SECURITY;

        DROP POLICY IF EXISTS tenant_isolation ON helix_model_bindings;
        CREATE POLICY tenant_isolation ON helix_model_bindings
            USING (org_id = helix_current_org())
            WITH CHECK (org_id = helix_current_org());

        GRANT SELECT, INSERT, UPDATE, DELETE ON helix_model_bindings TO helix_app_rw;
        """
    )


def downgrade() -> None:
    op.get_bind().exec_driver_sql("DROP TABLE IF EXISTS helix_model_bindings;")
