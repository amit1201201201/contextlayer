"""drop version_scope from release_detail

Revision ID: u8v9w0x1y2z3
Revises: t9u8v7w6x5y4
Create Date: 2026-03-11 23:59:00.000000
"""

from __future__ import annotations
from typing import Union

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op


# revision identifiers, used by Alembic.
revision: str = "u8v9w0x1y2z3"
down_revision: Union[str, Sequence[str], None] = "t9u8v7w6x5y4"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _has_column(bind, table_name: str, column_name: str) -> bool:
    inspector = sa.inspect(bind)
    if table_name not in inspector.get_table_names():
        return False
    return any(col["name"] == column_name for col in inspector.get_columns(table_name))


def upgrade() -> None:
    # NO-OP SINCE acc4/acc5. This revision built a release_detail change, which
    # acc4droprel1 removes. A fresh database never creates it, so there is
    # nothing here to run -- the revision ID stays because an existing
    # database may record it and alembic must still be able to walk the
    # chain through it.
    pass


def downgrade() -> None:
    # NO-OP SINCE acc4/acc5. This revision built a release_detail change, which
    # acc4droprel1 removes. A fresh database never creates it, so there is
    # nothing here to run -- the revision ID stays because an existing
    # database may record it and alembic must still be able to walk the
    # chain through it.
    pass

