"""drop five unbuilt governance tables

REMOVED ON REQUEST. All five are empty, no code reads or writes them, and --
unlike the connector tables removed in 0016 -- nothing in Helix's own DDL
references them either. The access-review pair references only each other.

    platform_access_review_items        0 rows
    platform_access_review_campaigns    0 rows   (items FK into it)
    platform_binding_templates          0 rows
    platform_deletion_certificates      0 rows
    platform_external_secret_backends   0 rows

WHAT GOES WITH THEM, recorded so the loss is findable rather than discovered:

  * ACCESS REVIEW was the machinery behind `helix.access.recertify` -- the
    periodic "does this person still need this?" campaign, one item per
    binding under review. The action key survives in the catalogue; the way
    to run a campaign does not.

  * DELETION CERTIFICATES was the proof that an organisation's data was
    actually erased. `platform_organizations` keeps `soft_delete_at` and
    `erase_at`, so the SCHEDULE for erasure remains and the RECORD that it
    happened does not. That asymmetry is worth knowing about before an
    auditor asks for the second half.

  * EXTERNAL SECRET BACKENDS would have let a customer point at their own Key
    Vault rather than the platform's. BINDING TEMPLATES were reusable
    role-grant presets. Neither had any dependant.

These tables are still DECLARED in helix/core/sql_source (files 01, 02 and
02b), which is what generates the baseline. Regenerating the seed would bring
them back; this migration removes them from a database that has already been
built, in the same create-then-drop shape as 0015 and 0016.

Revision ID: 0017_drop_unbuilt_governance
Revises: 0016_drop_connector_tables
"""

from __future__ import annotations

from alembic import op

revision = "0017_drop_unbuilt_governance"
down_revision = "0016_drop_connector_tables"
branch_labels = None
depends_on = None

# Child before parent: items references campaigns.
TABLES = [
    "platform_access_review_items",
    "platform_access_review_campaigns",
    "platform_binding_templates",
    "platform_deletion_certificates",
    "platform_external_secret_backends",
]


def upgrade() -> None:
    for table in TABLES:
        op.execute(f"DROP TABLE IF EXISTS {table} CASCADE")


def downgrade() -> None:
    msg = ("0017 removes five unbuilt governance tables. They can be recreated "
           "from helix/core/sql_source, which still declares them; reverting "
           "the commit is the honest path.")
    raise NotImplementedError(msg)
