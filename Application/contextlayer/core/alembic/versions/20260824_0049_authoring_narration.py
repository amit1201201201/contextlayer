"""An authoring run remembers what it did while it was doing it.

The orchestration narrates itself — nine readers starting, each batch landing,
the synthesis pass binding what the lexical matcher could not. That narration
existed only in the HTTP response, which meant two things went wrong for the
person watching:

* **A tab switch lost the run.** Come back to the Context Studio and the panel
  was blank, with a run still going in the background and no way to see it. The
  work was fine; the evidence of it was gone.
* **Nothing could show progress.** The response arrives when the run is over, so
  a ninety-second read showed a spinner and then everything at once. A run that
  shows nothing for ninety seconds is one people reload halfway through, and a
  reloaded run leaves artifacts nobody knows about.

`narration` fixes both by making progress durable. It is written from its OWN
connection, committed as each phase lands, so a reader polling the run sees the
orchestration unfold while the run's own transaction — the one holding the
artifacts — stays open and atomic. Progress is telemetry; artifacts are the
transaction; conflating them would mean a crash halfway through left half a
registry behind.

`stage` carries the phase currently running, so a UI can render the right state
without replaying the whole array.
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0049_authoring_narration"
down_revision = "0048_context_layer_types"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "helix_context_authoring_runs",
        sa.Column(
            "narration", postgresql.JSONB(astext_type=sa.Text()),
            nullable=False, server_default=sa.text("'[]'::jsonb"),
        ),
    )
    op.add_column(
        "helix_context_authoring_runs",
        sa.Column("stage", sa.Text(), nullable=True),
    )
    # The sync writes into the same row so a reader has one place to look for
    # "what happened to this document" — read, proposed, approved, synced.
    op.add_column(
        "helix_context_authoring_runs",
        sa.Column(
            "sync_result", postgresql.JSONB(astext_type=sa.Text()), nullable=True,
        ),
    )


def downgrade() -> None:
    op.drop_column("helix_context_authoring_runs", "sync_result")
    op.drop_column("helix_context_authoring_runs", "stage")
    op.drop_column("helix_context_authoring_runs", "narration")
