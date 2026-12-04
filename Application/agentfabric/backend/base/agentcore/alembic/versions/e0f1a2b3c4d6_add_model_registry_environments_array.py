"""add environments array to model_registry

Revision ID: e0f1a2b3c4d6
Revises: cfa14f7f9648
Create Date: 2026-03-16 17:05:00.000000

"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "e0f1a2b3c4d6"
down_revision: Union[str, None] = "cfa14f7f9648"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # NO-OP SINCE acc4/acc5. This revision built a model_registry column, which
    # acc5dropmr01 removes. A fresh database never creates it, so there is
    # nothing here to run -- the revision ID stays because an existing
    # database may record it and alembic must still be able to walk the
    # chain through it.
    pass


def downgrade() -> None:
    # NO-OP SINCE acc4/acc5. This revision built a model_registry column, which
    # acc5dropmr01 removes. A fresh database never creates it, so there is
    # nothing here to run -- the revision ID stays because an existing
    # database may record it and alembic must still be able to walk the
    # chain through it.
    pass
