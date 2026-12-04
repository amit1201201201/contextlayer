"""`helix_models` — Helix's lens on the shared registry.

0039 moved the rows; this is how Helix reads them.

**Why a view and not twenty-three edits.** Helix queries the model registry from
seven modules and twenty-three places, and the shared table spells two columns
differently (`display_name`, `helix_key`) from the names those queries use. A
straight substitution would have meant touching every SELECT and getting the
column aliases right twenty-three times.

**Why it is not named `helix_model_registrations`.** That was a table that owned
its rows. Re-using the name for a view over somebody else's table is the kind of
thing that reads as ownership to the next person who opens the file, and they
would go looking for the writer. `helix_models` is a lens, and the name says so.

**The `show_in` filter is the whole product-targeting feature, in one place.**
A model registered as Agent-Fabric-only simply is not in this view, so every
Helix reader — the slot resolver, the embed job, the induct completer, the
catalogue page — honours the targeting without any of them knowing it exists.
Putting the filter in twenty-three WHERE clauses would have meant twenty-three
chances to omit it, and the one that was omitted would be the one that leaked a
model into a product whose owner never approved it.

`show_in IS NULL` counts as both. Rows predating the column were registered when
there was only one product to appear in, and defaulting them to invisible would
be a silent regression for every one of them.

**Writes do not come through here.** `model_routes.py` writes
`platform_model_registry` directly. A view that accepted writes would put a
second writer on the shared table with different validation, which is how the
two products come to disagree about what a valid registration is.

Revision ID: 0040_helix_models_view
Revises: 0039_one_model_registry
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0040_helix_models_view"
down_revision = "0039_one_model_registry"
branch_labels = None
depends_on = None

VIEW = "helix_models"
TARGET = "platform_model_registry"

#: Column-for-column what Helix's queries already ask for. `status` is derived
#: rather than passed through: Agent Fabric rows carry lifecycle values Helix's
#: readers do not know (`proposed`, `pending_approval`), and a slot resolver that
#: picked one of those would bind a model nobody has approved to a live task.
DDL = f"""
CREATE OR REPLACE VIEW {VIEW} AS
SELECT
    m.id,
    m.org_id,
    m.helix_key                                   AS key,
    COALESCE(m.display_name, m.model_name)        AS name,
    m.provider,
    m.model_name,
    m.base_url,
    COALESCE(m.wire, 'openai')                    AS wire,
    m.credential_ref,
    m.credential_rotated_at,
    COALESCE(m.capabilities, '{{}}'::jsonb)       AS capabilities,
    CASE WHEN m.status = 'active' AND COALESCE(m.is_active, TRUE)
         THEN 'active' ELSE 'inactive' END        AS status,
    m.last_tested_at,
    m.last_test_ok,
    m.last_test_detail,
    m.registered_by,
    m.model_type,
    m.show_in,
    m.data_class,
    m.created_at,
    m.updated_at
FROM {TARGET} m
WHERE m.show_in IS NULL
   -- Cast, because `show_in` is `json` and not `jsonb`: PostgreSQL defines the
   -- containment operator only on the binary type, so the uncast form is not a
   -- slow query but a hard `operator does not exist` at view-creation time.
   OR m.show_in::jsonb @> '["helix"]'::jsonb
"""


def upgrade() -> None:
    bind = op.get_bind()
    if not sa.inspect(bind).has_table(TARGET):
        return
    op.execute(DDL)


def downgrade() -> None:
    op.execute(f"DROP VIEW IF EXISTS {VIEW}")
