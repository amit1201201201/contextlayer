"""Playground sessions: a conversation you can come back to.

``helix_playground_runs`` recorded every question and its answer, and nothing
grouped them. So the Playground had no memory: each question was an island, a
reviewer could not scroll back through what they had already asked, and there
was no way to keep one line of enquiry apart from another. Agent Fabric's
playground has had sessions all along — listed, renamed, deleted, persisted —
and testing a Context Product deserves the same.

**A session is a row, not a column on every run.** Storing the title on each run
would mean a rename rewrote every row of the conversation and two rows could
disagree about what the session is called. The table owns the identity; runs
point at it.

``session_id`` is NULLABLE, deliberately. Forty-three runs already exist and
belong to no session, and inventing one for them would fabricate a conversation
that never happened. They stay readable exactly as they are; the grouping starts
from here.

``ON DELETE CASCADE``: deleting a session in the UI means deleting the
conversation. Leaving orphaned runs pointing at a session that no longer exists
would make the transcript unreadable and the count wrong.

Revision ID: 0046_playground_sessions
Revises: 0045_release_self_approval
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0046_playground_sessions"
down_revision = "0045_release_self_approval"
branch_labels = None
depends_on = None

TABLE = "helix_playground_sessions"


def upgrade() -> None:
    op.create_table(
        TABLE,
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("org_id", sa.Uuid(), nullable=False),
        sa.Column("product_id", sa.Uuid(), nullable=False),
        # What the person called it. Defaulted from the first question rather
        # than left blank -- an untitled list of sessions is a list of dates.
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column("created_by", sa.Uuid(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True),
                  nullable=False, server_default=sa.text("now()")),
        sa.Column("updated_at", sa.DateTime(timezone=True),
                  nullable=False, server_default=sa.text("now()")),
        sa.Column("data_class", sa.Text(), nullable=False,
                  server_default=sa.text("'operational_metadata'")),
    )
    # The list query is always "this product's sessions, newest activity first".
    op.create_index(
        f"ix_{TABLE}_product", TABLE, ["org_id", "product_id", "updated_at"]
    )

    op.add_column(
        "helix_playground_runs", sa.Column("session_id", sa.Uuid(), nullable=True)
    )
    op.create_index(
        "ix_helix_playground_runs_session",
        "helix_playground_runs",
        ["session_id"],
        postgresql_where=sa.text("session_id IS NOT NULL"),
    )
    op.execute(
        "ALTER TABLE helix_playground_runs "
        "ADD CONSTRAINT fk_playground_runs_session "
        f"FOREIGN KEY (session_id) REFERENCES {TABLE}(id) ON DELETE CASCADE"
    )


def downgrade() -> None:
    op.execute(
        "ALTER TABLE helix_playground_runs DROP CONSTRAINT fk_playground_runs_session"
    )
    op.drop_index("ix_helix_playground_runs_session", table_name="helix_playground_runs")
    op.drop_column("helix_playground_runs", "session_id")
    op.drop_index(f"ix_{TABLE}_product", table_name=TABLE)
    op.drop_table(TABLE)
