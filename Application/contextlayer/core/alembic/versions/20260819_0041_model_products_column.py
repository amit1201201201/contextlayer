"""`products` — which sub-product a model appears in. Not `show_in`.

0039 unified the registries and 0040 gave Helix a filtered view over the result.
Both used `show_in` to carry the product, which was wrong, and the mistake is
worth recording because it very nearly shipped invisible.

`show_in` already existed and already meant something: **where inside Agent
Fabric** a model appears — `["orchestrator"]`, `["agent"]`, or both. The
Model Catalogue page renders exactly those two chips off it. Reusing the column
for `["helix"]` / `["agentfabric"]` puts two unrelated axes in one list, and the
consequence is not a tidy-ness problem:

* Agent Fabric's own list filters `show_in @> ["agentfabric"]`. Every model it
  has ever registered carries `["orchestrator","agent"]`, which does not contain
  `agentfabric` — so Agent Fabric's catalogue would have gone **empty**.
* It reads as correct today only because that table had no Agent Fabric rows in
  it yet. The first model registered there would have vanished from the page
  that registered it.

So the product lives in its own column, and `show_in` keeps the meaning its
readers already depend on. Two questions, two columns.

`NULL` means every product, for the same reason it does elsewhere here: rows
written before the column existed were registered when there was one product to
appear in, and hiding them would be a silent regression for all of them.

Revision ID: 0041_model_products_column
Revises: 0040_helix_models_view
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0041_model_products_column"
down_revision = "0040_helix_models_view"
branch_labels = None
depends_on = None

TARGET = "platform_model_registry"
VIEW = "helix_models"

# DROP then CREATE, not CREATE OR REPLACE: replacing a view cannot RENAME a
# column, and this one turns `show_in` into `products`. `OR REPLACE` fails
# with `cannot change name of view column`, mid-migration, after the column
# has already been added.
VIEW_DDL = f"""
DROP VIEW IF EXISTS {VIEW};
CREATE VIEW {VIEW} AS
SELECT
    m.id,
    m.org_id,
    m.helix_key                                   AS key,
    COALESCE(m.display_name, m.model_name)        AS name,
    m.provider,
    m.model_name,
    m.base_url,
    COALESCE(m.wire, 'openai')                    AS wire,
    m.credential_ref,
    m.credential_rotated_at,
    COALESCE(m.capabilities, '{{}}'::jsonb)       AS capabilities,
    CASE WHEN m.status = 'active' AND COALESCE(m.is_active, TRUE)
         THEN 'active' ELSE 'inactive' END        AS status,
    m.last_tested_at,
    m.last_test_ok,
    m.last_test_detail,
    m.registered_by,
    m.model_type,
    m.products,
    m.data_class,
    m.created_at,
    m.updated_at
FROM {TARGET} m
WHERE m.products IS NULL
   OR m.products::jsonb @> '["helix"]'::jsonb
"""


def upgrade() -> None:
    bind = op.get_bind()
    if not sa.inspect(bind).has_table(TARGET):
        return

    columns = {c["name"] for c in sa.inspect(bind).get_columns(TARGET)}
    if "products" not in columns:
        op.add_column(TARGET, sa.Column("products", sa.JSON(), nullable=True))

    # The four rows 0039 carried over from Helix. Keyed on `helix_key` being
    # present rather than on `show_in`, because `show_in` is about to stop
    # meaning what 0039 briefly made it mean.
    op.execute(
        f"""
        UPDATE {TARGET}
           SET products = '["helix"]'::json,
               show_in = NULL
         WHERE helix_key IS NOT NULL
           AND products IS NULL
        """
    )

    # `show_in` is returned to Agent Fabric's meaning. A row 0039 stamped
    # `["helix"]` would otherwise show neither the orchestrator nor the agent
    # chip, which is at least honest, but it would also survive as a decoy for
    # the next person reading the column.
    op.execute(
        f"""
        UPDATE {TARGET}
           SET show_in = NULL
         WHERE show_in::jsonb @> '["helix"]'::jsonb
            OR show_in::jsonb @> '["agentfabric"]'::jsonb
        """
    )

    op.execute(VIEW_DDL)


def downgrade() -> None:
    bind = op.get_bind()
    if not sa.inspect(bind).has_table(TARGET):
        return
    # The view goes back to reading `show_in`, which is what 0040 created.
    op.execute(VIEW_DDL.replace("m.products IS NULL", "m.show_in IS NULL")
                       .replace("m.products::jsonb", "m.show_in::jsonb")
                       .replace("    m.products,", "    m.show_in,"))
    op.drop_column(TARGET, "products")
