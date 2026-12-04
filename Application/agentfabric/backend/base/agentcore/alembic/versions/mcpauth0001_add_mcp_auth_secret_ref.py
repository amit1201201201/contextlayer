"""Add auth_secret_ref to the MCP registry.

Where a registered MCP server's OAuth **client credentials** live, as a Key Vault
reference beside the existing env-vars and headers references.

**Why the alternative does not work.** The obvious way to register a governed MCP
server is to paste a bearer token into `headers`, which is already Key Vault
backed. It works for one token lifetime. Every governed server — Helix included —
issues short-lived client-credentials tokens, so that row starts returning `401`
within the hour, with nothing in the registry to explain why, and the failure
presents as "the MCP server stopped working". It is also a credential frozen at
registration time: revoking the grant behind the token does not revoke the row,
so the catalogue keeps advertising a server whose access was withdrawn.

Storing the credentials instead and minting a token per connection makes a
revocation take effect at the next mint, which is where an operator can see it.

Separate from `headers_secret_ref` deliberately: a header is a value somebody
chose and a UI may reasonably reveal it for editing; a client secret is not.

Revision ID: mcpauth0001
Revises: ck1renameck01
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "mcpauth0001"
# REPARENTED ON MERGE. This was written against `ck1renameck01`, which is
# also an ancestor of the control-plane consolidation chain
# (ro1droprole01 -> mb1bindings01 -> mb2dropmemb01). Both landed on
# main-platform independently, which left the AgentCore lineage with TWO heads
# and `alembic upgrade head` picking a branch silently.
#
# Reparented onto the consolidation head rather than the other way round,
# because that head is already APPLIED: alembic_version reads mb2dropmemb01.
# Changing the parent of a revision a database has already run would leave the
# recorded history describing a path that was never taken.
#
# The two are independent -- this adds a nullable column to the MCP registry
# and touches nothing the consolidation dropped -- so the order is free.
down_revision = "mb2dropmemb01"
branch_labels = None
depends_on = None

TABLE = "agentcore_mcp_registry"
COLUMN = "auth_secret_ref"


def _has_column(bind, table: str, column: str) -> bool:
    """Idempotent by inspection.

    This graph carries a long history of merge revisions, and a column added by
    hand during bring-up is exactly the case that turns a deploy into an
    incident. Checking is cheaper than an `IF NOT EXISTS` that only some
    backends honour.
    """
    return column in {c["name"] for c in sa.inspect(bind).get_columns(table)}


def upgrade() -> None:
    bind = op.get_bind()
    if _has_column(bind, TABLE, COLUMN):
        return
    op.add_column(TABLE, sa.Column(COLUMN, sa.Text(), nullable=True))


def downgrade() -> None:
    bind = op.get_bind()
    if not _has_column(bind, TABLE, COLUMN):
        return
    # The Key Vault secrets this column referenced are NOT deleted here. A
    # downgrade that destroyed credentials would make the upgrade one-way in
    # practice, and orphaned secrets are a tidy-up; deleted ones are an outage.
    op.drop_column(TABLE, COLUMN)
