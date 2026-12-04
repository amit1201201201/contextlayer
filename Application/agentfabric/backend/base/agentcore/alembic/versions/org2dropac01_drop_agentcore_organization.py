"""Repoint every organisation foreign key at the control plane, drop the copy.

WHAT THIS FINISHES. `org1linkorg01` proved the two tables agree: it backfilled
`agentcore_organization.platform_org_id = id` and put a unique index on it, and
the check that followed found ONE row on each side and ZERO orphans. This
migration acts on that: the forty foreign keys that referenced
`agentcore_organization(id)` now reference `platform_organizations(id)`, and the
projection table goes.

WHY A `DO` BLOCK AND NOT FORTY PAIRS OF HAND-WRITTEN STATEMENTS. Forty
constraint names typed out is forty chances to typo one, and the list would go
stale the moment somebody adds a table with an org column before this runs.
`pg_constraint` already knows the answer. The block reads each constraint's own
name and delete rule and reproduces both, so a `SET NULL` column stays
`SET NULL` and a `NO ACTION` column stays `NO ACTION` -- the two rules actually
present in this database, checked before writing this rather than assumed.

THE `agentcore_` SCOPE ON THE CHILD IS LOAD-BEARING, AND ONLY THE DOWNGRADE
SHOWS WHY. Going forward, every child of `agentcore_organization` is an
AgentCore table, so the filter changes nothing. Coming back, the parent is
`platform_organizations` -- and FOUR CONTROL-PLANE TABLES already reference it
(platform_operator_actions, platform_org_kms_keys, platform_org_quotas,
platform_publishers). Without this clause the downgrade would drag the control
plane's own foreign keys onto a table AgentCore had just recreated. The filter
keeps a rollback from reaching into another lineage.

WHY THIS CANNOT SILENTLY ORPHAN A ROW. Postgres validates a new foreign key
against existing data as it is added. If any child row pointed at an org id
absent from `platform_organizations`, the ADD CONSTRAINT raises and the whole
migration rolls back. That safety is the database's, not this comment's.

NO `format()` HERE, ON PURPOSE. `format('... %I ...')` is the idiomatic way to
write dynamic DDL, but this string travels through `op.execute` to a driver
that reads `%` as the start of a parameter placeholder. `quote_ident` and `||`
say the same thing with no character the driver wants to interpret.

THE DOWNGRADE WORKS. It rebuilds the table from `platform_organizations` and
sends the AgentCore keys back. What it cannot restore is `source` -- which row
was mirrored from the platform versus created locally -- because after this runs
there is one table and nothing records the distinction. Rebuilt rows come back
as 'platform', which is what they now are.
"""
from typing import Sequence, Union

from alembic import op

revision: str = "org2dropac01"
down_revision: Union[str, None] = "org1linkorg01"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, None] = None


def _repoint(from_table: str, to_table: str) -> str:
    """Move every single-column FK on an `agentcore_*` table from one parent to
    another, keeping each constraint's own name and ON DELETE rule."""
    return """
DO $$
DECLARE r RECORD;
BEGIN
    FOR r IN
        SELECT c.conname,
               t.relname AS child,
               a.attname AS col,
               CASE c.confdeltype WHEN 'a' THEN 'NO ACTION'
                                  WHEN 'r' THEN 'RESTRICT'
                                  WHEN 'c' THEN 'CASCADE'
                                  WHEN 'n' THEN 'SET NULL'
                                  WHEN 'd' THEN 'SET DEFAULT' END AS del
          FROM pg_constraint c
          JOIN pg_class t ON t.oid = c.conrelid
          JOIN pg_class p ON p.oid = c.confrelid
          JOIN pg_attribute a ON a.attrelid = t.oid AND a.attnum = c.conkey[1]
         WHERE c.contype = 'f'
           AND p.relname = '__FROM__'
           AND t.relname LIKE 'agentcore\\_%'
           AND array_length(c.conkey, 1) = 1
    LOOP
        EXECUTE 'ALTER TABLE ' || quote_ident(r.child)
             || ' DROP CONSTRAINT ' || quote_ident(r.conname);
        EXECUTE 'ALTER TABLE ' || quote_ident(r.child)
             || ' ADD CONSTRAINT ' || quote_ident(r.conname)
             || ' FOREIGN KEY (' || quote_ident(r.col) || ')'
             || ' REFERENCES __TO__ (id) ON DELETE ' || r.del;
    END LOOP;
END $$;
""".replace("__FROM__", from_table).replace("__TO__", to_table)


def upgrade() -> None:
    op.execute(_repoint("agentcore_organization", "platform_organizations"))
    op.execute("DROP TABLE IF EXISTS agentcore_organization")


def downgrade() -> None:
    # Rebuild the projection with the shape it had, then refill it from the
    # control plane. `org_tier_enum` / `org_status_enum` were never dropped, so
    # they are still here to be used.
    op.execute("""
        CREATE TABLE IF NOT EXISTS agentcore_organization (
            id               UUID PRIMARY KEY,
            name             VARCHAR(255) NOT NULL,
            description      TEXT,
            tier             org_tier_enum   NOT NULL DEFAULT 'standard',
            status           org_status_enum NOT NULL DEFAULT 'active',
            owner_user_id    UUID,
            created_by       UUID,
            updated_by       UUID,
            platform_org_id  UUID,
            source           VARCHAR(32) NOT NULL DEFAULT 'local',
            soft_delete_at   TIMESTAMPTZ,
            erase_at         TIMESTAMPTZ,
            created_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
            updated_at       TIMESTAMPTZ
        )""")
    op.execute("""
        INSERT INTO agentcore_organization
               (id, name, description, tier, status, owner_user_id, created_by,
                updated_by, platform_org_id, source, soft_delete_at, erase_at,
                created_at, updated_at)
        SELECT  id, name, description,
                tier::org_tier_enum, status::org_status_enum,
                owner_user_id, created_by, updated_by,
                id, 'platform', soft_delete_at, erase_at, created_at, updated_at
          FROM  platform_organizations
        ON CONFLICT (id) DO NOTHING""")
    op.execute("""
        CREATE UNIQUE INDEX IF NOT EXISTS uq_agentcore_organization_platform_org_id
            ON agentcore_organization (platform_org_id)
         WHERE platform_org_id IS NOT NULL""")
    op.execute(_repoint("platform_organizations", "agentcore_organization"))
