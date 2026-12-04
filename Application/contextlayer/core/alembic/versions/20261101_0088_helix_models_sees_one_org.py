"""`helix_models` shows the caller's organisation only (SDK plan, Phase 5).

The view runs as its owner, which skips RLS on `platform_model_registry`, and nothing in it filtered by org. So
every Helix tenant could read every org's Helix models: names, endpoints, credential references. It cannot simply
become `security_invoker`, because Helix's role would then need SELECT on a platform table, which the platform's
cross-product rule forbids.

So the view filters itself by `helix_current_org()`, as the tenant policy would. A read without a tenant context now
raises instead of returning every org's rows; every reader already runs in a tenant session. The conformance check
for views without `security_invoker` makes one exception: this view, and only while its definition still filters
by org.

Revision ID: 0088_helix_models_one_org
Revises: 0087_tenant_keys_composite
"""
from __future__ import annotations

from alembic import op

revision = "0088_helix_models_one_org"
down_revision = "0087_tenant_keys_composite"
branch_labels = None
depends_on = None

#: The view's columns as 0079 left them, unchanged (CREATE OR REPLACE needs the same names, types and order).
_COLUMNS = """
    id,
    org_id,
    helix_key AS key,
    COALESCE(display_name, model_name::text) AS name,
    provider,
    model_name,
    base_url,
    COALESCE(wire, 'openai'::text) AS wire,
    credential_ref,
    credential_rotated_at,
    COALESCE(capabilities, '{}'::jsonb) AS capabilities,
        CASE
            WHEN status = 'active'::text AND COALESCE(is_active, true) THEN 'active'::text
            ELSE 'inactive'::text
        END AS status,
    last_tested_at,
    last_test_ok,
    last_test_detail,
    registered_by,
    model_type,
    products,
    data_class,
    created_at,
    updated_at,
    fallback_models
"""
_FOR_HELIX = "(products IS NULL OR products::jsonb @> '[\"helix\"]'::jsonb)"


def _view(where: str) -> str:
    return f"CREATE OR REPLACE VIEW helix_models AS\n SELECT {_COLUMNS.strip()}\n FROM platform_model_registry m\n WHERE {where}"


def _ci_view(exception: str) -> str:
    return f"""
CREATE OR REPLACE VIEW helix_ci_views_without_security_invoker
WITH (security_invoker = true) AS
SELECT c.relname
FROM pg_class c
JOIN pg_namespace n ON n.oid = c.relnamespace
WHERE n.nspname = current_schema()
  AND c.relkind = 'v'
  AND c.relname LIKE 'helix\\_%'
  AND COALESCE((SELECT option_value FROM pg_options_to_table(c.reloptions)
                WHERE option_name = 'security_invoker'), 'false') <> 'true'{exception}
"""


#: helix_models reads a platform table it may not be granted, so it filters by org itself (0088).
_EXCEPTION = "\n  AND NOT (c.relname = 'helix_models' AND pg_get_viewdef(c.oid) LIKE '%helix_current_org()%')"


def upgrade() -> None:
    op.execute(_view(f"{_FOR_HELIX} AND org_id = helix_current_org()"))
    op.execute(_ci_view(_EXCEPTION))


def downgrade() -> None:
    op.execute(_ci_view(""))
    op.execute(_view(_FOR_HELIX))
