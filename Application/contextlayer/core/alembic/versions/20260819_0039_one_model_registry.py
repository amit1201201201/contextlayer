"""One model registry for both products.

Context Helix and Agent Fabric each kept their own list of registered models.
Helix wrote `helix_model_registrations` (4 live rows, driving Compose → Generate,
Build the Model, the Playground and every embed); Agent Fabric wrote
`platform_model_registry` through the decoupled model-service. Two shelves for
one concept, so a model onboarded in one product was invisible in the other, and
the answer to "which models may this organisation use" depended on which page you
were standing on.

`platform_model_registry` wins because it is the one behind the shared service in
`platform/services`, which is where both products' pages already point.

**THE SECRETS DO NOT MOVE, AND THAT IS THE POINT.** The two products mint
credentials into different stores: Helix wraps material into
`helix_connection_credentials` and keeps a `vault://scope/uuid` reference; the
platform service keeps an Azure Key Vault reference in `api_key_secret_ref`.
Migrating one into the other would mean decrypting live customer keys and
re-wrapping them under a different KEK — as a side effect of unifying two web
pages. So a registry row now carries **whichever reference it was created with**,
and each product resolves the kind it understands. Nothing is decrypted here.
Nothing is re-wrapped. The four working models keep the exact references they
already had, which is why they keep working.

**IDs ARE PRESERVED.** `helix_model_bindings.model_endpoint_id` holds 70 rows
pointing at these four models, and `helix_task_slot_mappings` holds six more
without a constraint. Copying rows with fresh ids would silently orphan every one
of them — the bindings would still be there, the joins would return nothing, and
every task slot would resolve to "no model bound" with no error anywhere. So the
copy carries `id` and `org_id` across verbatim and the foreign key is repointed
rather than rebuilt.

**The old table is renamed, not dropped.** `helix_model_registrations_pre_0039`
keeps the original rows until somebody has watched a build run against the new
one. A migration that destroys the only copy of working configuration on its way
past is a migration nobody can undo at the moment they discover they need to.

Revision ID: 0039_one_model_registry
Revises: 0038_document_pulse_application
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0039_one_model_registry"
# REPARENTED ON MERGE, for the reason above: both this chain and the workspace
# scope chain (0039_lake_scope_path -> 0040_workspace_fk) were written against
# 0038_document_pulse_application, so the Helix lineage had two heads. The
# workspace chain is already applied -- alembic_version_helix reads
# 0040_workspace_fk -- so this one moves.
#
# NOTE THE FILE NAMES NOW READ OUT OF ORDER: 0039_one_model_registry follows
# 0040_workspace_fk. The names are labels; the revision graph is what alembic
# walks, and renumbering eight files would change eight revision ids that
# other migrations already name as parents.
down_revision = "0040_workspace_fk"
branch_labels = None
depends_on = None

TARGET = "platform_model_registry"
LEGACY = "helix_model_registrations"
KEPT = "helix_model_registrations_pre_0039"

#: Columns Helix needs that the platform registry did not have. Added rather
#: than mapped onto lookalikes: `wire` is the request FORMAT (openai, anthropic)
#: and is not the same fact as `provider`, and a row whose provider is `azure`
#: speaking the openai wire is exactly the case that would break if they were
#: collapsed.
HELIX_COLUMNS = (
    ("helix_key", sa.Text()),
    ("wire", sa.Text()),
    ("credential_ref", sa.Text()),
    ("credential_rotated_at", sa.DateTime(timezone=True)),
    ("last_tested_at", sa.DateTime(timezone=True)),
    ("last_test_ok", sa.Boolean()),
    ("last_test_detail", sa.Text()),
    ("registered_by", sa.Text()),
)


def _has_table(bind, name: str) -> bool:
    return sa.inspect(bind).has_table(name)


def _columns(bind, table: str) -> set[str]:
    if not _has_table(bind, table):
        return set()
    return {c["name"] for c in sa.inspect(bind).get_columns(table)}


def upgrade() -> None:
    bind = op.get_bind()
    if not _has_table(bind, TARGET):
        # Agent Fabric's service owns this table. A Helix deployment that has
        # never run the platform migrations has nothing to unify with, and
        # failing here would block an upgrade for a defect that does not apply.
        return

    have = _columns(bind, TARGET)
    for name, type_ in HELIX_COLUMNS:
        if name not in have:
            op.add_column(TARGET, sa.Column(name, type_, nullable=True))

    # `helix_key` is Helix's stable slug and its upsert key. Unique per org so
    # two organisations may both register `openai_gpt_5_mini`.
    op.execute(
        f"CREATE UNIQUE INDEX IF NOT EXISTS uq_{TARGET}_helix_key "
        f"ON {TARGET} (org_id, helix_key) WHERE helix_key IS NOT NULL"
    )

    if not _has_table(bind, LEGACY):
        return

    # ---- the copy ------------------------------------------------------- #
    #
    # `ON CONFLICT (id) DO NOTHING` so re-running is free, and so a row already
    # carried across by hand during bring-up is left exactly as it is rather
    # than overwritten by this migration's idea of it.
    #
    # `show_in` is stamped `["helix"]`: these models were registered in Helix
    # and nobody has said they should appear in Agent Fabric's picker. Defaulting
    # to both would put four models into a product whose owner never approved
    # them, which is the opposite of what a registry is for.
    op.execute(
        f"""
        INSERT INTO {TARGET} (
            id, org_id, provider, display_name, model_name, base_url,
            capabilities, status, data_class, created_at, updated_at,
            helix_key, wire, credential_ref, credential_rotated_at,
            last_tested_at, last_test_ok, last_test_detail, registered_by,
            model_family, model_id, provider_snapshot_id, region,
            data_retention_class, is_active, show_in, model_type
        )
        SELECT
            m.id, m.org_id, m.provider, m.name, m.model_name, m.base_url,
            COALESCE(m.capabilities, '{{}}'::jsonb), m.status,
            -- NOT carried across. Helix classes a model registration `control`;
            -- the platform's `data_class_t` domain admits only `content` and
            -- `operational_metadata`, so passing the value through fails the
            -- domain check outright. A registration row is configuration about
            -- an endpoint and holds no customer content, which is what
            -- `operational_metadata` means on this side -- the same judgement
            -- `connect/files.py` makes about a discovery row.
            'operational_metadata',
            m.created_at, m.updated_at,
            m.key, m.wire, m.credential_ref, m.credential_rotated_at,
            m.last_tested_at, m.last_test_ok, m.last_test_detail,
            m.registered_by::text,
            'unspecified', COALESCE(m.model_name, 'unspecified'), 'unspecified',
            'unspecified', 'standard',
            (m.status = 'active'),
            '["helix"]'::jsonb,
            CASE
                WHEN COALESCE(m.capabilities->>'embeddings', 'false') = 'true'
                     OR m.model_name ILIKE '%embedding%' THEN 'embedding'
                ELSE 'llm'
            END
        FROM {LEGACY} m
        ON CONFLICT (id) DO NOTHING
        """
    )

    # ---- repoint the bindings ------------------------------------------- #
    #
    # Dropped by name discovered at runtime: the constraint was created by an
    # earlier migration and its name is not something to hard-code twice.
    for row in bind.execute(
        sa.text(
            """
            SELECT tc.constraint_name
              FROM information_schema.table_constraints tc
              JOIN information_schema.constraint_column_usage ccu
                ON ccu.constraint_name = tc.constraint_name
             WHERE tc.constraint_type = 'FOREIGN KEY'
               AND tc.table_name = 'helix_model_bindings'
               AND ccu.table_name = :legacy
            """
        ),
        {"legacy": LEGACY},
    ).all():
        op.execute(
            f'ALTER TABLE helix_model_bindings DROP CONSTRAINT IF EXISTS "{row[0]}"'
        )

    op.execute(
        f"""
        ALTER TABLE helix_model_bindings
          ADD CONSTRAINT fk_helix_model_bindings_endpoint
          FOREIGN KEY (model_endpoint_id) REFERENCES {TARGET} (id)
          ON DELETE RESTRICT
        """
    )

    op.execute(f"ALTER TABLE {LEGACY} RENAME TO {KEPT}")


def downgrade() -> None:
    bind = op.get_bind()
    if not _has_table(bind, KEPT):
        return

    op.execute("ALTER TABLE helix_model_bindings "
               "DROP CONSTRAINT IF EXISTS fk_helix_model_bindings_endpoint")
    op.execute(f"ALTER TABLE {KEPT} RENAME TO {LEGACY}")
    op.execute(
        f"""
        ALTER TABLE helix_model_bindings
          ADD CONSTRAINT fk_helix_model_bindings_endpoint
          FOREIGN KEY (model_endpoint_id) REFERENCES {LEGACY} (id)
          ON DELETE RESTRICT
        """
    )
    # Rows copied into the platform registry are LEFT THERE. Deleting them would
    # remove models Agent Fabric may since have bound to, and the legacy table
    # still holds its own copy — so a downgrade costs a duplicate, never a loss.
