"""Separate change planning from document evidence application.

Revision ID: 0038_document_pulse_application
Revises: 0037_document_ingest_items
"""
from alembic import op

revision = "0038_document_pulse_application"
down_revision = "0037_document_ingest_items"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        ALTER TABLE helix_change_events
            ADD COLUMN IF NOT EXISTS evidence_applied_at timestamptz;

        ALTER TABLE helix_derivation_jobs
            ADD COLUMN IF NOT EXISTS attempts integer NOT NULL DEFAULT 0,
            ADD COLUMN IF NOT EXISTS run_after timestamptz,
            ADD COLUMN IF NOT EXISTS dead_lettered_at timestamptz,
            ADD COLUMN IF NOT EXISTS trigger_event_ids jsonb NOT NULL DEFAULT '[]'::jsonb;

        CREATE INDEX IF NOT EXISTS ix_helix_change_events_evidence_pending
            ON helix_change_events (org_id, lake_id, connection_id, captured_at)
            WHERE evidence_applied_at IS NULL
              AND dead_lettered_at IS NULL
              AND op IN ('content_changed', 'doc_modified',
                         'object_added', 'doc_added');

        COMMENT ON COLUMN helix_change_events.evidence_applied_at IS
        'When changed document bytes reached Document concepts/passages. '
        'Independent of processed_at, which means derivation was planned.';

        COMMENT ON COLUMN helix_derivation_jobs.attempts IS
        'Execution attempts. Transient failures return to queued with backoff; '
        'the third failed attempt is retained as a dead letter.';
        """
    )


def downgrade() -> None:
    op.execute(
        """
        DROP INDEX IF EXISTS ix_helix_change_events_evidence_pending;
        ALTER TABLE helix_derivation_jobs
            DROP COLUMN IF EXISTS trigger_event_ids,
            DROP COLUMN IF EXISTS dead_lettered_at,
            DROP COLUMN IF EXISTS run_after,
            DROP COLUMN IF EXISTS attempts;
        ALTER TABLE helix_change_events
            DROP COLUMN IF EXISTS evidence_applied_at;
        """
    )
