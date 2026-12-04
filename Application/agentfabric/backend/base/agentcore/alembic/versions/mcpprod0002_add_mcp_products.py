"""`products` on the MCP registry — one shelf, two sub-products.

The model registry was unified first (`contextlayer/core` 0039–0041) and this is
the same move for MCP servers: `agentcore_mcp_registry` becomes the one place an
organisation records which MCP servers it consumes, and each row says which
sub-products may reach it.

**Why the MCP page needed this and the Helix one did not exist yet.** Agent
Fabric's MCP Servers page is an INBOUND registry — external servers the
organisation consumes. Context Helix's page of the same name is the opposite: it
lists the endpoints Helix *exposes*, one per context product. They are not two
implementations of one page, they are two different pages that were given the
same name. So Helix has never had a consumer-side registry at all, and rather
than build a second one it now reads this table through the same mcp-service both
products already point at.

**Named `products`, and the reasoning is worth repeating** because the model
registry got it wrong first. There is a `deployment_env` on this table and a
`visibility` and a `public_scope`; none of them means "which sub-product", and
overloading any of them would have produced a filter that silently emptied
somebody's page. A new question gets a new column.

`NULL` means every product — these rows were written when there was one product
that could consume them, and hiding them would take working servers off the page
that registered them.

Revision ID: mcpprod0002
Revises: mcpauth0001
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "mcpprod0002"
down_revision = "mcpauth0001"
branch_labels = None
depends_on = None

TABLE = "agentcore_mcp_registry"
COLUMN = "products"


def _has_column(bind, table: str, column: str) -> bool:
    inspector = sa.inspect(bind)
    if not inspector.has_table(table):
        return False
    return column in {c["name"] for c in inspector.get_columns(table)}


def upgrade() -> None:
    bind = op.get_bind()
    if not sa.inspect(bind).has_table(TABLE):
        return
    if _has_column(bind, TABLE, COLUMN):
        return
    op.add_column(TABLE, sa.Column(COLUMN, sa.JSON(), nullable=True))
    # Existing rows are left NULL rather than stamped `["agentfabric"]`. NULL
    # already means "every product" to every reader, and writing the narrower
    # value would take servers off Agent Fabric's page the day Helix's page
    # ships — a migration that removes working configuration to add a feature.


def downgrade() -> None:
    bind = op.get_bind()
    if not _has_column(bind, TABLE, COLUMN):
        return
    op.drop_column(TABLE, COLUMN)
