"""drop agentcore_model_registry — the platform owns the registry now

THE TABLE MOVED, and this is the AgentCore half of that move. The platform
lineage merged the two registries (0013) and carried the rows, foreign keys and
the drop across (0014); every reader in this repository -- six AgentCore API
modules, model-service and guardrails-service -- now names
`platform_model_registry`.

WHY A DROP HERE AS WELL. The create-migrations that made this table are already
applied in existing databases, so they cannot be edited: alembic would never
re-run them, and a database built from the edited history would disagree with
one built from the original. A fresh database therefore still CREATES the table
on the way through this lineage, and something has to remove it afterwards.

Both drops use IF EXISTS, so the two lineages are order-independent: whichever
runs second finds the table already gone and does nothing. That matters because
AgentCore and the control plane each run `upgrade head` on their own boot, with
no ordering guarantee between them.

Revision ID: acc5dropmr01
Revises: acc4droprel1
"""

from __future__ import annotations

from alembic import op

revision = "acc5dropmr01"
down_revision = "acc4droprel1"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # CASCADE because on a FRESH database this lineage has just created the
    # dependent tables and their foreign keys, and the platform lineage may not
    # have run yet to repoint them. On an existing database the platform
    # migration has already moved those constraints and this is a no-op.
    op.execute("DROP TABLE IF EXISTS agentcore_model_registry CASCADE")


def downgrade() -> None:
    msg = ("acc5dropmr01 removes a table whose data now lives in "
           "platform_model_registry. Recreating it empty would give AgentCore "
           "a second, silently divergent model list.")
    raise NotImplementedError(msg)
