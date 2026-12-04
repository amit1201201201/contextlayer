"""add service_name to release_package_snapshot

Revision ID: pk2b3c4d5e6f
Revises: pk1a2b3c4d5e
Create Date: 2026-03-14 20:10:00.000000
"""

from __future__ import annotations
from typing import Union

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op


# revision identifiers, used by Alembic.
revision: str = "pk2b3c4d5e6f"
down_revision: Union[str, Sequence[str], None] = "pk1a2b3c4d5e"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _has_column(bind, table_name: str, column_name: str) -> bool:
    return any(col.get("name") == column_name for col in sa.inspect(bind).get_columns(table_name))


def _has_index(bind, table_name: str, index_name: str) -> bool:
    return any(ix.get("name") == index_name for ix in sa.inspect(bind).get_indexes(table_name))


def _has_unique_constraint(bind, table_name: str, constraint_name: str) -> bool:
    return any(c.get("name") == constraint_name for c in sa.inspect(bind).get_unique_constraints(table_name))


def upgrade() -> None:
    # NO-OP SINCE acc4/acc5. This revision built release_package_snapshot columns, which
    # acc4droprel1 removes. A fresh database never creates it, so there is
    # nothing here to run -- the revision ID stays because an existing
    # database may record it and alembic must still be able to walk the
    # chain through it.
    pass


def downgrade() -> None:
    # NO-OP SINCE acc4/acc5. This revision built release_package_snapshot columns, which
    # acc4droprel1 removes. A fresh database never creates it, so there is
    # nothing here to run -- the revision ID stays because an existing
    # database may record it and alembic must still be able to walk the
    # chain through it.
    pass

