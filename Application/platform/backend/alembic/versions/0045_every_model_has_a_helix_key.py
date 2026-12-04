"""Every registered model has a Helix key, whichever product registered it.

Helix finds a model by `helix_key` (its pickers, slot bindings, per-call choices). Only Helix's own "Register a
model" wrote one, so a model registered in Agent Fabric and made available to Context Helix was listed in Helix and
could not be chosen: the picker had no key to send, and the lookup answered "No model registration named ...".

A trigger now fills a missing key on every insert and update, with the slug Helix uses (lower case, anything but a
letter or digit becomes `_`, at most 60 characters), numbered when the organisation already has that key. The rows
missing one get it here. A key, once set, never changes: lakes and products may hold it.

Revision ID: 0045_every_model_has_helix_key
Revises: 0044_removal_records_roles
"""
from __future__ import annotations

from alembic import op

revision = "0045_every_model_has_helix_key"
down_revision = "0044_removal_records_roles"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
CREATE OR REPLACE FUNCTION platform_model_registry_helix_key() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE base text; candidate text; n int := 1;
BEGIN
  IF NEW.helix_key IS NOT NULL THEN
    RETURN NEW;
  END IF;
  base := left(regexp_replace(lower(COALESCE(NULLIF(NEW.display_name, ''), NEW.model_name::text, 'model')),
                              '[^a-z0-9]', '_', 'g'), 60);
  candidate := base;
  WHILE EXISTS (SELECT 1 FROM platform_model_registry
                 WHERE org_id = NEW.org_id AND helix_key = candidate AND id IS DISTINCT FROM NEW.id) LOOP
    n := n + 1;
    candidate := left(base, 56) || '_' || n;
  END LOOP;
  NEW.helix_key := candidate;
  RETURN NEW;
END $$
""")
    op.execute("DROP TRIGGER IF EXISTS trg_model_registry_helix_key ON platform_model_registry")
    op.execute("""
CREATE TRIGGER trg_model_registry_helix_key BEFORE INSERT OR UPDATE ON platform_model_registry
FOR EACH ROW EXECUTE FUNCTION platform_model_registry_helix_key()
""")
    # The trigger fills each missing key as the row is touched.
    op.execute("UPDATE platform_model_registry SET helix_key = NULL WHERE helix_key IS NULL")


def downgrade() -> None:
    op.execute("DROP TRIGGER IF EXISTS trg_model_registry_helix_key ON platform_model_registry")
    op.execute("DROP FUNCTION IF EXISTS platform_model_registry_helix_key()")
