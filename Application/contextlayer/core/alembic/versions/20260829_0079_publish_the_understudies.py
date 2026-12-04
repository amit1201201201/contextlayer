"""Publish the understudies through the view, and record who actually answered.

Platform `0033` put `fallback_models` on `platform_model_registry`.
`helix_models` is a VIEW over that table and selects its columns BY NAME, so a
new column is invisible to Helix until the view is republished. This
republishes it.

AND THE LEDGER LEARNS A SECOND MODEL NAME. With a fallback chain the model that
SERVED a request is frequently not the one that was ASKED -- that is the entire
point -- and OpenRouter reports which in the response's own `model` field. With
nowhere to put that, every fallback is billed to the primary and "what did this
build cost, and on what?" is answerable only wrongly.

`model_name` keeps its meaning: what we asked for. `served_by_model` records
what answered, and is left NULL when that was the primary -- so "calls that
fell back" is `WHERE served_by_model IS NOT NULL`, and the common case costs no
storage.

Revision ID: 0079_who_answered

KEPT UNDER 32 CHARACTERS -- `alembic_version_helix.version_num` is varchar(32).
Revises: 0078_widths_share_invariants
"""

from __future__ import annotations

from alembic import op

revision = "0079_who_answered"
down_revision = "0078_widths_share_invariants"
branch_labels = None
depends_on = None


#: The columns the view had before this migration, in order. Held as a list so
#: the two definitions below cannot drift: the only difference between them is
#: the one appended name.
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
    updated_at
"""

_FROM = """
   FROM platform_model_registry m
  WHERE products IS NULL OR products::jsonb @> '["helix"]'::jsonb
"""


def _view(columns: str) -> str:
    return f"CREATE VIEW helix_models AS\n SELECT {columns.strip()}\n{_FROM}"


def upgrade() -> None:
    # DROP AND CREATE, NOT REPLACE. `CREATE OR REPLACE VIEW` may append a
    # column but the downgrade has to REMOVE one, which it cannot do -- so both
    # directions use the same mechanism rather than one that works only
    # forwards.
    op.execute("DROP VIEW IF EXISTS helix_models")
    op.execute(_view(_COLUMNS + ",\n    fallback_models"))

    # WHICH MODEL ACTUALLY ANSWERED. NULL means "the one we asked for".
    op.execute("ALTER TABLE helix_model_calls "
               "  ADD COLUMN IF NOT EXISTS served_by_model text")

    # The view is new, so its grants are new. Every migration ends with this
    # for exactly this reason.
    op.execute("SELECT helix_reconcile_grants()")


def downgrade() -> None:
    op.execute("DROP VIEW IF EXISTS helix_models")
    op.execute(_view(_COLUMNS))
    op.execute("ALTER TABLE helix_model_calls DROP COLUMN IF EXISTS served_by_model")
    op.execute("SELECT helix_reconcile_grants()")
