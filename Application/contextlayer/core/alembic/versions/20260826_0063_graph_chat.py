"""Conversations against a context graph, and the turns inside them.

**Its own tables, not `helix_playground_*`.** Two reasons, and the second is the
one that decided it.

`helix_playground_runs.grant_id` is NOT NULL. An OKF playground run is asked
through a named consumer's grant, and that is deliberate — the run proves what a
consumer would actually receive. A graph sandbox has no grant: it is the builder
testing their own graph before anything is released, which is a different act
with a different audience.

And `helix_playground_sessions` currently has no writer anywhere in the codebase
— no route inserts one — so "reuse" would have meant becoming the sole writer of
another workstream's table while their own feature is still unfinished. Coupling
to that would make their repair my regression.

Revision ID: 0063_graph_chat
Revises: 0062_what_a_model_costs

RENUMBERED ON MERGE. It was 0052, chained onto `0051_graph_enrichment` --
but main-platform had already merged that revision into its own line at
`0057_merge_graph_and_pulse`, so this one dangled as a SECOND HEAD.

Moved to the end rather than merged with a merge revision: it only creates
two new tables and depends on nothing in either branch, so the honest
position is last, and the number should say so.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0063_graph_chat"
down_revision = "0062_what_a_model_costs"
branch_labels = None
depends_on = None

SESSIONS = "helix_graph_chats"
TURNS = "helix_graph_chat_turns"


def upgrade() -> None:
    op.create_table(
        SESSIONS,
        sa.Column("id", sa.dialects.postgresql.UUID(as_uuid=True),
                  primary_key=True, server_default=sa.text("gen_random_uuid()")),
        sa.Column("org_id", sa.dialects.postgresql.UUID(as_uuid=True), nullable=False,
                  server_default=sa.text("helix_current_org()")),
        sa.Column("product_id", sa.dialects.postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("title", sa.Text(), nullable=False, server_default="New chat"),
        sa.Column("created_by", sa.dialects.postgresql.UUID(as_uuid=True)),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.text("now()")),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.text("now()")),
    )

    op.create_table(
        TURNS,
        sa.Column("id", sa.dialects.postgresql.UUID(as_uuid=True),
                  primary_key=True, server_default=sa.text("gen_random_uuid()")),
        sa.Column("org_id", sa.dialects.postgresql.UUID(as_uuid=True), nullable=False,
                  server_default=sa.text("helix_current_org()")),
        # CASCADE: a deleted conversation takes its turns. There is nothing to
        # audit here -- a sandbox turn is a rehearsal, not a released answer.
        sa.Column("chat_id", sa.dialects.postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("product_id", sa.dialects.postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("question", sa.Text(), nullable=False),
        sa.Column("answer_md", sa.Text()),
        # The context the answer was drawn from, kept verbatim. An answer whose
        # evidence was not stored cannot be re-examined later, and re-running the
        # question does not reproduce it: the graph moves underneath.
        sa.Column("context", sa.dialects.postgresql.JSONB(),
                  server_default=sa.text("'{}'::jsonb")),
        # `matched` = the words found nodes. `overview` = they did not, and the
        # answer describes what the graph holds. Different claims about precision.
        sa.Column("breadth", sa.Text()),
        sa.Column("grounded", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("model", sa.Text()),
        sa.Column("error", sa.Text()),
        sa.Column("latency_ms", sa.Integer()),
        sa.Column("asked_by", sa.dialects.postgresql.UUID(as_uuid=True)),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.text("now()")),
        sa.ForeignKeyConstraint(["chat_id"], [f"{SESSIONS}.id"], ondelete="CASCADE"),
    )

    op.create_index(f"ix_{SESSIONS}_product", SESSIONS, ["org_id", "product_id", "updated_at"])
    op.create_index(f"ix_{TURNS}_chat", TURNS, ["org_id", "chat_id", "created_at"])

    for table in (SESSIONS, TURNS):
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
        op.execute(
            f"CREATE POLICY {table}_tenant ON {table} "
            "USING (org_id = helix_current_org()) "
            "WITH CHECK (org_id = helix_current_org())"
        )

    # The application role cannot read a table it was never granted, and RLS
    # above decides WHICH rows -- not whether the table is reachable at all.
    op.execute("SELECT helix_reconcile_grants();")


def downgrade() -> None:
    op.drop_table(TURNS)
    op.drop_table(SESSIONS)
