"""Restore model_registry_id on guardrail_catalogue

Revision ID: g9h0i1j2k3l4
Revises: f9d8c7b6a5e4
Create Date: 2026-02-27 12:00:00.000000
"""

from __future__ import annotations

from typing import Sequence, Union

from alembic import op


# revision identifiers, used by Alembic.
revision: str = "g9h0i1j2k3l4"
down_revision: Union[str, None] = "f9d8c7b6a5e4"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute(
        """
        ALTER TABLE IF EXISTS guardrail_catalogue
            ADD COLUMN IF NOT EXISTS model_registry_id UUID;
        """
    )

    op.execute(
        """
        CREATE INDEX IF NOT EXISTS ix_guardrail_catalogue_model_registry_id
            ON guardrail_catalogue (model_registry_id);
        """
    )

    op.execute(
        """
        DO $$
        BEGIN
            -- REFERENCES platform_model_registry, not model_registry. The
            -- AgentCore table was merged into the platform one (platform 0013)
            -- and dropped (acc5dropmr01), and platform 0014 repointed exactly
            -- this constraint on databases built before the merge. This is the
            -- same repointing for a database built after it.
            --
            -- Guarded on the TARGET as well as the constraint: the platform
            -- lineage is a separate alembic chain, and an AgentCore-only build
            -- must skip the foreign key rather than fail on it. The column is
            -- created either way, so nothing is lost when platform runs later.
            IF NOT EXISTS (
                SELECT 1
                FROM pg_constraint
                WHERE conname = 'fk_guardrail_catalogue_model_registry_id_model_registry'
            ) AND to_regclass('public.platform_model_registry') IS NOT NULL THEN
                ALTER TABLE guardrail_catalogue
                    ADD CONSTRAINT fk_guardrail_catalogue_model_registry_id_model_registry
                    FOREIGN KEY (model_registry_id)
                    REFERENCES platform_model_registry (id);
            END IF;
        END $$;
        """
    )


def downgrade() -> None:
    op.execute(
        """
        ALTER TABLE IF EXISTS guardrail_catalogue
            DROP CONSTRAINT IF EXISTS fk_guardrail_catalogue_model_registry_id_model_registry;
        """
    )
    op.execute("DROP INDEX IF EXISTS ix_guardrail_catalogue_model_registry_id;")
    op.execute("ALTER TABLE IF EXISTS guardrail_catalogue DROP COLUMN IF EXISTS model_registry_id;")
