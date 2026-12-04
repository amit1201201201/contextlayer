"""an organisation names the product(s) it exists in

WHY A COLUMN AND NOT A SECOND TABLE. An organisation belongs to AgentCore, to
Helix, or to both, and that is the whole of the relationship -- there is no
per-product attribute to hang off a join row. `platform_role_bindings` already
carries `app` and answers "what may this person do in which product"; this
answers the different question the console asks first: "which products is this
organisation set up for at all", which has to be answerable before any binding
exists.

DEFAULT '{agentcore}', not '{agentcore,helix}'. Every organisation that exists
today was created through a console that only served AgentCore, so claiming
they are Helix organisations too would be inventing a fact. An org is added to
Helix deliberately.

The CHECK is what makes the column mean anything: an empty array would be an
organisation that belongs to no product, which no screen can render and no
binding can reference.

Revision ID: 0008_org_products
Revises: 0007_org_columns
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0008_org_products"
down_revision = "0007_org_columns"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # IF NOT EXISTS, because the 0001 baseline also creates this column now --
    # it was added there so a FRESH database gets the final shape directly.
    # Without the guard, a fresh build runs 0001 (creates it) then 0008 (adds
    # it again) and dies with DuplicateColumn. Existing databases, which got
    # the column from this migration, are unaffected either way.
    op.execute("""
        ALTER TABLE platform_organizations
          ADD COLUMN IF NOT EXISTS products TEXT[]
          DEFAULT ARRAY['agentcore']::text[] NOT NULL
    """)
    op.execute("ALTER TABLE platform_organizations "
               "DROP CONSTRAINT IF EXISTS ck_platform_organizations_products")
    op.execute("""
        ALTER TABLE platform_organizations
          ADD CONSTRAINT ck_platform_organizations_products
          CHECK (products <@ ARRAY['agentcore','helix']::text[]
                 AND array_length(products, 1) >= 1)
    """)
    # Read on every organisation list and filtered by product on two console
    # pages. GIN because the predicate is array containment, which btree
    # cannot serve.
    op.execute("CREATE INDEX IF NOT EXISTS ix_platform_organizations_products "
               "ON platform_organizations USING GIN (products)")


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS ix_platform_organizations_products")
    op.execute("ALTER TABLE platform_organizations "
               "DROP CONSTRAINT IF EXISTS ck_platform_organizations_products")
    op.drop_column("platform_organizations", "products")
