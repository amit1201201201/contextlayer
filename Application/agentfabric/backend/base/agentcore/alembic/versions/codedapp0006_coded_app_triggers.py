"""Coded apps: email/folder triggers that call a coded agent (plan 6.6).

`agentcore_trigger_config` rows can now target a coded app instead of a canvas agent: `coded_app_id` is new, and
`agent_id` may be empty when it is set (a CHECK keeps exactly one of the two). Every existing row already has an
`agent_id` and no `coded_app_id`, so canvas triggers read and run exactly as before (decision D7).

Downgrade removes coded apps' trigger rows first (their logs go with them), then restores NOT NULL.

Revision ID: codedapp0006
Revises: codedapp0005
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "codedapp0006"
down_revision = "codedapp0005"
branch_labels = None
depends_on = None

TABLE = "agentcore_trigger_config"
CHECK = "one_target"   # the naming convention makes it ck_agentcore_trigger_config_one_target


def upgrade() -> None:
    if "coded_app_id" in {c["name"] for c in sa.inspect(op.get_bind()).get_columns(TABLE)}:
        return
    op.add_column(TABLE, sa.Column("coded_app_id", sa.Uuid(),
                                   sa.ForeignKey("agentcore_coded_app.id", ondelete="CASCADE"), nullable=True))
    op.create_index("ix_trigger_config_coded_app", TABLE, ["coded_app_id"])
    op.alter_column(TABLE, "agent_id", existing_type=sa.Uuid(), nullable=True)
    op.create_check_constraint(CHECK, TABLE, "(agent_id IS NULL) <> (coded_app_id IS NULL)")


def downgrade() -> None:
    if "coded_app_id" not in {c["name"] for c in sa.inspect(op.get_bind()).get_columns(TABLE)}:
        return
    op.execute("DELETE FROM agentcore_trigger_execution_log WHERE trigger_config_id IN "
               "(SELECT id FROM agentcore_trigger_config WHERE coded_app_id IS NOT NULL)")
    op.execute("DELETE FROM agentcore_trigger_config WHERE coded_app_id IS NOT NULL")
    op.drop_constraint(CHECK, TABLE, type_="check")
    op.alter_column(TABLE, "agent_id", existing_type=sa.Uuid(), nullable=False)
    op.drop_index("ix_trigger_config_coded_app", table_name=TABLE)
    op.drop_column(TABLE, "coded_app_id")
