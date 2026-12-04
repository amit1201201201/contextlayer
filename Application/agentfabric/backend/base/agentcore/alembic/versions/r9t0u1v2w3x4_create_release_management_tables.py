"""create release management tables

Revision ID: r9t0u1v2w3x4
Revises: abc123merge01
Create Date: 2026-03-10 00:00:00.000000
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "r9t0u1v2w3x4"
down_revision: Union[str, Sequence[str], None] = "abc123merge01"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("package", schema=None) as batch_op:
        batch_op.add_column(sa.Column("release_id", sa.Uuid(), nullable=True))
        batch_op.create_index(batch_op.f("ix_package_release_id"), ["release_id"], unique=False)
        # No foreign key: product_release is gone (acc4droprel1). The
        # column stays nullable because five sidecar services still
        # write it and resolve the target with to_regclass at runtime.


def downgrade() -> None:
    with op.batch_alter_table("package", schema=None) as batch_op:
        batch_op.drop_constraint("fk_package_release_id_product_release", type_="foreignkey")
        batch_op.drop_index(batch_op.f("ix_package_release_id"))
        batch_op.drop_column("release_id")


