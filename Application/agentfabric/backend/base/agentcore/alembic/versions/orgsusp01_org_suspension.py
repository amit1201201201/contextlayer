"""Deleting an organisation remembers what was running (docs/agent-product-deletion-plan.md, phase U3).

Root deletes an organisation restorably: its status becomes `soft_deleted`. Agent Fabric's sweep then stops the UAT
and PROD deployments and the triggers that were running there -- the Control Panel's Stop, so their pods go -- and
writes one row here for each. Restoring the organisation restarts exactly those rows' items and deletes the rows.

**Additive only.** Downgrade drops this one table.

Revision ID: orgsusp01
Revises: usr0002
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "orgsusp01"
down_revision = "usr0002"
branch_labels = None
depends_on = None

TABLE = "agentcore_org_suspension"


def upgrade() -> None:
    if TABLE in set(sa.inspect(op.get_bind()).get_table_names()):
        return
    op.create_table(
        TABLE,
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("org_id", sa.Uuid(), nullable=False),
        sa.Column("kind", sa.String(12), nullable=False),
        sa.Column("item_id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_org_suspension_org", TABLE, ["org_id"])


def downgrade() -> None:
    if TABLE in set(sa.inspect(op.get_bind()).get_table_names()):
        op.drop_table(TABLE)
