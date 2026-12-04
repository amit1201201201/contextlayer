"""drop the platform connector tables — Helix will own its own connections

REMOVED ON REQUEST. All three are empty and no product code reads or writes
them:

    platform_connections             0 rows
    platform_connector_definitions   0 rows
    platform_connector_installs      0 rows

WHAT THIS REVERSES, recorded so it is findable later. Decision 009 R1 made
`platform_connections` the rename target of `helix_connections`, and
`helix/core/sql_source/03_connect_and_pulse.sql` declares ELEVEN
`ON DELETE CASCADE` foreign keys into it -- Context Pulse's whole
connect-and-sync subsystem:

    connection_scopes, discovered_schemas, discovered_objects,
    schema_drift_events, connection_health_current, sync_schedules,
    capture_watermarks, cdc_slots, trigger_installations,
    webhook_subscriptions

`platform_connector_definitions` carries two more.

They are empty today because HELIX HAS NEVER BEEN BUILT on this host -- pgvector
has no Windows binary for PostgreSQL 18, so file 05 stops at its first vector
column and 06 cascades off it. There are 0 helix_ tables in the database. The
emptiness is the absence of the product, not the absence of a use.

The decision taken is that connections belong to Helix rather than to the
platform, so those eleven FKs will point at `helix_connections` when Helix
builds. Until scripts/prefix_transform.py maps `connections` to the helix
prefix instead of the platform one, file 03 references a table this migration
has removed -- that mapping is the other half of this change and does not
belong in a migration.

Revision ID: 0016_drop_connector_tables
Revises: 0015_drop_approval_engine
"""

from __future__ import annotations

from alembic import op

revision = "0016_drop_connector_tables"
down_revision = "0015_drop_approval_engine"
branch_labels = None
depends_on = None

# installs and connections both reference definitions; connections last.
TABLES = [
    "platform_connector_installs",
    "platform_connections",
    "platform_connector_definitions",
]


def upgrade() -> None:
    for table in TABLES:
        op.execute(f"DROP TABLE IF EXISTS {table} CASCADE")


def downgrade() -> None:
    msg = ("0016 removes the platform connector tables. Recreating them empty "
           "would not restore decision 009 R1's rename target or the eleven "
           "Context Pulse foreign keys; revert the commit instead.")
    raise NotImplementedError(msg)
