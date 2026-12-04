"""Rows Helix writes must be complete rows in the shared table.

Migration 0039 copied Helix's four models into `platform_model_registry` and set
every column Helix knew about. It did not set `environment`, `visibility_scope`
or `approval_status`, because Helix has no concept of any of them — and the
shared table does not require them at the database level either, so nothing
complained.

Agent Fabric's Model Registry page then went blank with "Failed to load models".
Its route does not read those rows through the model-service DTO, which supplies
defaults; it re-reads them from the database directly and validates against its
own `ModelRegistryRead`, where all three are `str` and not `str | None`:

    3 validation errors for ModelRegistryRead
      environment       Input should be a valid string
      visibility_scope  Input should be a valid string
      approval_status   Input should be a valid string

One NULL row failed the whole response, so five models rendered as zero.

**The lesson is narrower than "add the columns".** A table shared by two products
has a contract wider than either product's own reader. Helix does not use these
three fields and still has to write them, because the other product does — and
because "the column is nullable" is a statement about the database, not about
every consumer of it.

The values are Agent Fabric's own declared defaults (`uat`, `private`,
`approved`), taken from its SQLModel rather than invented here, so a row Helix
creates is indistinguishable from one Agent Fabric creates. `approved` in
particular is deliberate: these models were registered by an admin through
Helix's own gate, and parking them as `pending` would put them in an approval
queue nobody raised.

Revision ID: 0042_shared_registry_defaults
Revises: 0041_model_products_column
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0042_shared_registry_defaults"
down_revision = "0041_model_products_column"
branch_labels = None
depends_on = None

TABLE = "platform_model_registry"

#: Agent Fabric's own defaults, not values chosen here.
DEFAULTS = (
    ("environment", "uat"),
    ("visibility_scope", "private"),
    ("approval_status", "approved"),
)


def upgrade() -> None:
    bind = op.get_bind()
    if not sa.inspect(bind).has_table(TABLE):
        return
    columns = {c["name"] for c in sa.inspect(bind).get_columns(TABLE)}
    for column, value in DEFAULTS:
        if column not in columns:
            continue
        # Only the NULLs. A row that already carries a value chose it, and this
        # migration exists to fill gaps rather than to impose a house style.
        op.execute(
            sa.text(f"UPDATE {TABLE} SET {column} = :v WHERE {column} IS NULL").bindparams(v=value)
        )


def downgrade() -> None:
    # Deliberately empty. Setting these back to NULL would re-break Agent
    # Fabric's page, and there is no record of which rows were NULL before --
    # so a "faithful" downgrade would have to null them all, which is worse than
    # leaving correct values in place.
    pass
