"""backfill the AgentCore org membership the console never wrote

WHY ANYTHING NEEDS BACKFILLING. `POST /platform/v1/identities` set
`agentcore_user.org_id` and stopped. AgentCore's whoami never reads that
column -- api/users.py:_resolve_user_organization_name resolves the
organisation through a join:

    agentcore_organization
      JOIN agentcore_user_organization_membership ON membership.org_id = org.id
     WHERE membership.user_id = :uid
       AND membership.status IN ('accepted','active')

Both tables were empty, so the console showed "pwc" and AgentCore showed "N/A"
for the same person on the same screen refresh.

The endpoint now writes both. This carries the accounts created before it did.

THE MIRROR ROW KEEPS THE PLATFORM'S ID -- the same UUID in
platform_organizations and agentcore_organization -- so the two never need
mapping to each other, and consolidating them later is a foreign-key repoint
rather than a data migration.

Status is 'active', not 'invited'. An operator placing somebody in an
organisation IS the acceptance; 'invited' would satisfy the NOT NULL and still
read as N/A, because only accepted/active memberships count.

Revision ID: 0012_backfill_org_membership
Revises: 0011_scoped_counts
"""

from __future__ import annotations

from alembic import op

revision = "0012_backfill_org_membership"
down_revision = "0011_scoped_counts"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Guarded on AgentCore being present: the platform lineage has to build on
    # a database that has no AgentCore in it at all.
    op.execute("""
        DO $$
        DECLARE orgs integer; members integer;
        BEGIN
          IF to_regclass('public.agentcore_user_organization_membership') IS NULL
             OR to_regclass('public.agentcore_organization') IS NULL THEN
            RAISE NOTICE 'no AgentCore tables; nothing to backfill';
            RETURN;
          END IF;

          -- The mirror rows. owner_user_id and created_by are NOT NULL and
          -- point at agentcore_user, so the owner is the earliest account
          -- placed in that organisation -- the only defensible answer
          -- available after the fact.
          INSERT INTO agentcore_organization
                 (id, name, tier, status, owner_user_id, created_by,
                  created_at, updated_at)
          SELECT p.id, p.name, 'standard', 'active', first_user.id,
                 first_user.id, now(), now()
            FROM platform_organizations p
            JOIN LATERAL (
                  SELECT u.id FROM agentcore_user u
                   WHERE u.org_id = p.id AND u.deleted_at IS NULL
                   ORDER BY u.create_at
                   LIMIT 1
            ) AS first_user ON TRUE
           WHERE NOT EXISTS (SELECT 1 FROM agentcore_organization a
                              WHERE a.id = p.id);
          GET DIAGNOSTICS orgs = ROW_COUNT;

          INSERT INTO agentcore_user_organization_membership
                 (id, user_id, org_id, status, role_id, accepted_at,
                  created_at, updated_at)
          SELECT gen_random_uuid(), u.id, u.org_id, 'active', r.id, now(),
                 now(), now()
            FROM agentcore_user u
            JOIN agentcore_role r ON r.name = u.role
            JOIN agentcore_organization o ON o.id = u.org_id
           WHERE u.org_id IS NOT NULL
             AND u.deleted_at IS NULL
             AND NOT EXISTS (
                  SELECT 1 FROM agentcore_user_organization_membership m
                   WHERE m.user_id = u.id AND m.org_id = u.org_id);
          GET DIAGNOSTICS members = ROW_COUNT;

          RAISE NOTICE 'backfilled % organisation mirror(s), % membership(s)',
                       orgs, members;
        END $$;
    """)


def downgrade() -> None:
    # Deliberately not implemented. These rows are indistinguishable from ones
    # created normally through the console, and deleting by shape would take
    # real memberships with them.
    msg = ("0012 backfills rows that are identical to normally-created ones; "
           "there is no safe way to tell them apart in order to remove them.")
    raise NotImplementedError(msg)
