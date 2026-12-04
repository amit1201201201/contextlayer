"""platform_model_registry becomes THE model registry, for both products

FINISHING DECISION 009 R1. That decision already folded Helix's registry in:

    helix_model_registry_entries -> platform_model_registry

and app/api/catalogue.py records why the table exists at all -- "AgentCore's
model list is defined THREE times today (backend, model-service,
guardrails-service) with different column sets... Helix would have made a
fourth." AgentCore's own registry was the one half never carried across, which
is why model-service -- a service that now lives in platform/services/ -- was
still writing `agentcore_model_registry`.

WHAT THIS MIGRATION HAS TO RECONCILE. The two tables answered different
questions. AgentCore's said "somebody registered a model": model_name,
base_url, api_key_secret_ref, an approval workflow, per-department visibility.
The platform's said "this model is approved to run": region, retention class,
credential mode, workspace allowlist. Neither was a superset.

  * The 27 product columns are ADDED, all nullable -- the rows already here
    have no values for them and inventing some would be worse than a null.

  * The provider CHECK is WIDENED. It admitted seven providers and the only
    real registration in the system is `groq`, so as it stood this table
    could not hold the one model anybody had actually created.

  * Five NOT NULL columns had no defaults and are not collected by
    model-service: model_family, model_id, provider_snapshot_id, region,
    data_retention_class. They get DEFAULTS rather than being made nullable,
    deliberately: those columns are the governance contract Helix's
    consolidation required, and dropping the NOT NULL would quietly weaken it
    for both products. A default keeps the guarantee enforceable and gives an
    AgentCore registration an honest placeholder instead of a hole.

  * The 140 seeded rows (Alpha, Beta, Retired) are DELETED. They are fixtures
    from the baseline, and once this table is what AgentCore reads they would
    appear in its registry as models with no model_name.

Revision ID: 0013_model_registry_merge
Revises: 0012_backfill_org_membership
"""

from __future__ import annotations

from alembic import op

revision = "0013_model_registry_merge"
down_revision = "0012_backfill_org_membership"
branch_labels = None
depends_on = None

# Every column agentcore_model_registry had that this table did not.
PRODUCT_COLUMNS = [
    ("description", "TEXT"),
    ("model_name", "VARCHAR"),
    ("base_url", "VARCHAR"),
    ("api_key_secret_ref", "TEXT"),
    ("environment", "VARCHAR"),
    ("provider_config", "JSON"),
    ("default_params", "JSON"),
    ("is_active", "BOOLEAN"),
    ("created_by", "VARCHAR"),
    ("public_dept_ids", "JSON"),
    ("model_type", "VARCHAR"),
    ("source_model_id", "UUID"),
    ("dept_id", "UUID"),
    ("created_by_id", "UUID"),
    ("visibility_scope", "VARCHAR"),
    ("approval_status", "VARCHAR"),
    ("requested_by", "UUID"),
    ("request_to", "UUID"),
    ("requested_at", "TIMESTAMPTZ"),
    ("reviewed_at", "TIMESTAMPTZ"),
    ("reviewed_by", "UUID"),
    ("review_comments", "TEXT"),
    ("review_attachments", "JSON"),
    ("environments", "JSON"),
    ("show_in", "JSON"),
    ("rate_limit_rpm", "INTEGER"),
    ("rate_limit_tpm", "INTEGER"),
]

# The providers AgentCore actually supports, on top of the governed seven.
PROVIDERS = [
    "openai", "azure_openai", "anthropic", "vertex", "bedrock", "mistral",
    "self_hosted", "groq", "google", "cohere", "together", "fireworks",
    "deepseek", "xai", "ollama", "huggingface", "custom",
]

# NOT NULL, no default, and not collected by model-service. See the docstring:
# defaults rather than nullable, so the governance contract stays enforceable.
BACKFILL_DEFAULTS = {
    "model_family": "unspecified",
    "model_id": "unspecified",
    "provider_snapshot_id": "unspecified",
    "region": "unspecified",
    "data_retention_class": "standard",
}


def upgrade() -> None:
    for name, type_ in PRODUCT_COLUMNS:
        op.execute(f"ALTER TABLE platform_model_registry "
                   f"ADD COLUMN IF NOT EXISTS {name} {type_}")

    # A registration that names no model is not a registration, so model_name
    # is the one product column worth defaulting rather than leaving null on
    # the rows that predate this.
    op.execute("UPDATE platform_model_registry SET model_name = display_name "
               " WHERE model_name IS NULL")

    for column, default in BACKFILL_DEFAULTS.items():
        op.execute(f"ALTER TABLE platform_model_registry "
                   f"ALTER COLUMN {column} SET DEFAULT '{default}'")

    allowed = ", ".join(f"'{p}'" for p in PROVIDERS)
    op.execute("ALTER TABLE platform_model_registry DROP CONSTRAINT IF EXISTS "
               "ck_platform_model_registry_platform_model_registry_prov_c843")
    op.execute(f"""
        ALTER TABLE platform_model_registry
          ADD CONSTRAINT ck_platform_model_registry_provider
          CHECK (provider IN ({allowed}))
    """)

    # The fixtures. Named explicitly rather than "everything that exists":
    # deleting by shape would take real rows with it if this ever runs twice.
    # All 140 rows are fixtures: Alpha, Beta, Gamma and Retired, 35 each,
    # seeded by the baseline so the catalogue endpoint had something to return.
    # Named explicitly rather than deleting by shape -- "everything that looks
    # seeded" would take real registrations with it the day one resembles them.
    op.execute("""
        DELETE FROM platform_model_registry
         WHERE display_name IN ('Alpha', 'Beta', 'Gamma', 'Retired')
    """)


def downgrade() -> None:
    op.execute("ALTER TABLE platform_model_registry DROP CONSTRAINT IF EXISTS "
               "ck_platform_model_registry_provider")
    for column in BACKFILL_DEFAULTS:
        op.execute(f"ALTER TABLE platform_model_registry "
                   f"ALTER COLUMN {column} DROP DEFAULT")
    for name, _type in PRODUCT_COLUMNS:
        op.execute(f"ALTER TABLE platform_model_registry DROP COLUMN IF EXISTS {name}")
    # The deleted fixtures are NOT restored: they were demo data, and
    # recreating them would put invented models back into a live catalogue.
