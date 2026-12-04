"""add release document hash

Revision ID: r6e7l8h9a0s1
Revises: r1e2l3d4o5c6
Create Date: 2026-03-23
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op


revision: str = "r6e7l8h9a0s1"
down_revision: str | Sequence[str] | None = "r1e2l3d4o5c6"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # NO-OP SINCE acc4/acc5. This revision built a product_release column, which
    # acc4droprel1 removes. A fresh database never creates it, so there is
    # nothing here to run -- the revision ID stays because an existing
    # database may record it and alembic must still be able to walk the
    # chain through it.
    pass


def downgrade() -> None:
    # NO-OP SINCE acc4/acc5. This revision built a product_release column, which
    # acc4droprel1 removes. A fresh database never creates it, so there is
    # nothing here to run -- the revision ID stays because an existing
    # database may record it and alembic must still be able to walk the
    # chain through it.
    pass
