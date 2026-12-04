"""drop the job queue, the IdP mapping pair, and four more unbuilt tables

REMOVED ON REQUEST. Seven tables, in three groups.

THE JOB QUEUE, and this one is residue I created. Every row in
`platform_jobs` -- 78 of them, 39 succeeded and 39 ready -- is an
`escalation_timer` written by the approval engine, which 0015 deleted. Nothing
has written that table since. `platform_job_dispatch` is its fair-scheduling
companion and was never written at all.

Both are named in `platform_global_control_plane_allowlist`, which lists the
tables legitimately holding no org_id. Those two rows are deleted with them: an
allowlist naming tables that do not exist is a guard that has stopped
describing the schema.

THE IDP PAIR is self-contained. `platform_idp_groups` had exactly one foreign
key pointing at it and that key is in `platform_idp_group_role_maps`, its own
partner -- so the two drop together with nothing left dangling. They were the
unbuilt half of SSO provisioning: "anyone in the Entra group Finance gets
department_admin". app/api/oidc.py never touched them.

    platform_inference_rules      sensitivity-classification rules, never written
    platform_isolation_metrics    isolation-violation counters, never written

THE MARKETPLACE IS DIFFERENT and the difference is recorded here deliberately.
`platform_marketplace_listings` is NOT free-standing: `listing_installs`, in
helix/core/sql_source/06_consumption_hub_marketplace_autopilot.sql:704, has
`listing_id uuid NOT NULL REFERENCES` it. It is empty because Helix has never
built on this host, not because nothing wants it.

Removing it therefore takes the same shape as the connector tables in 0016:
the platform copy goes, and scripts/prefix_transform.py sends
`marketplace_listings` to the helix_ namespace so `listing_installs` points at
`helix_marketplace_listings` instead of at a table this migration deleted. The
transform change is the other half and does not belong in a migration.

Revision ID: 0018_drop_jobs_idp_marketplace
Revises: 0017_drop_unbuilt_governance
"""

from __future__ import annotations

from alembic import op

revision = "0018_drop_jobs_idp_marketplace"
down_revision = "0017_drop_unbuilt_governance"
branch_labels = None
depends_on = None

# Child before parent: role_maps references idp_groups.
TABLES = [
    "platform_job_dispatch",
    "platform_jobs",
    "platform_idp_group_role_maps",
    "platform_idp_groups",
    "platform_inference_rules",
    "platform_isolation_metrics",
    "platform_marketplace_listings",
]


def upgrade() -> None:
    for table in TABLES:
        op.execute(f"DROP TABLE IF EXISTS {table} CASCADE")

    # The allowlist must stop naming tables that are gone. Written as "any row
    # whose table no longer exists" rather than as a list of names, because a
    # list only cleans up after THIS migration: 0017 dropped
    # platform_deletion_certificates and left its allowlist row behind, which
    # is exactly the omission this form makes impossible.
    #
    # The allowlist is read by the 0001 baseline's final assertion, which fails
    # the migration if a tenant table lacks FORCE ROW LEVEL SECURITY and is not
    # listed here. A row naming a dropped table is a guard that has quietly
    # stopped describing the schema.
    op.execute("""
        DELETE FROM platform_global_control_plane_allowlist
         WHERE to_regclass('public.' || relname) IS NULL
    """)


def downgrade() -> None:
    msg = ("0018 removes seven tables and their allowlist entries. The tables "
           "are still declared in helix/core/sql_source; reverting the commit "
           "is the honest path.")
    raise NotImplementedError(msg)
