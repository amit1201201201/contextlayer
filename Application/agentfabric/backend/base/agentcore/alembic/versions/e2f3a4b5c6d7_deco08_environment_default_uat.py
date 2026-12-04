"""DECO-08 - the model registry defaulted to an environment nothing admits.

Revision ID: e2f3a4b5c6d7
Revises: d1e2c0up1ing
Create Date: 2026-08-06

THE PYTHON DEFAULTS WERE ONLY HALF OF IT. `agentcore_model_registry.environment`
carries a DATABASE-side default of 'test':

    agentcore_model_registry.environment  default 'test'::character varying

The monolith's own enum for this table is {uat, prod}. So ANY insert that omits
the column -- from any of the three services, or from psql, or from a fixture --
lands a value the model that owns the table is not defined over. Changing the
three Python defaults does not touch that; only this does.

WHY IT SURVIVED. api/mcp_registry.py:95 quietly rewrites test/dev -> uat on the
way in, so the disagreement was absorbed rather than raised. A shim that hides a
divergence keeps it alive: nothing fails, so nothing gets fixed, and the three
copies drift further apart.

EXISTING ROWS ARE MIGRATED TOO, not just the default. A default only affects
future inserts; rows already holding 'test' or 'dev' would keep a value the
backend cannot classify, and Step 7's dual-read would then report them as a
catalogue difference that no amount of syncing could clear.

REVERSIBLE. downgrade() restores the 'test' default. It deliberately does NOT
put the row values back: it cannot know which rows were 'test' before, and
guessing would corrupt rows that were legitimately uat all along. Losing a
default is recoverable; inventing data is not.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "e2f3a4b5c6d7"
down_revision: str | None = "d1e2c0up1ing"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _table_exists(bind, name: str) -> bool:
    return bind.execute(
        sa.text("SELECT to_regclass(:n)"), {"n": f"public.{name}"}
    ).scalar() is not None


def upgrade() -> None:
    bind = op.get_bind()
    # Guarded: this migration runs in the chain BEFORE some environments have
    # the table, and a fresh build applies the whole chain in order.
    if not _table_exists(bind, "agentcore_model_registry"):
        return

    op.alter_column(
        "agentcore_model_registry", "environment",
        existing_type=sa.String(),
        server_default="uat",
    )
    # Rows first-written under the old default. UPDATE ... WHERE keeps this a
    # no-op on a database that never had any, which is the common case.
    bind.execute(sa.text(
        "UPDATE agentcore_model_registry SET environment = 'uat' "
        "WHERE lower(environment) IN ('test', 'dev')"))


def downgrade() -> None:
    bind = op.get_bind()
    if not _table_exists(bind, "agentcore_model_registry"):
        return
    op.alter_column(
        "agentcore_model_registry", "environment",
        existing_type=sa.String(),
        server_default="test",
    )
