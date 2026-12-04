"""drop the secret store, the feature flags, and the fleet-upgrade machinery

REMOVED ON REQUEST. Eleven tables, all empty, in four groups.

THE FLEET-UPGRADE MACHINERY, which is the rest of the animal 0018 started on.
0018 removed `platform_jobs` (the runner) and `platform_job_dispatch` (its
fair scheduler). These are the remaining limbs:

    platform_workers    the pool that drained the queue
    platform_upgrades   the per-placement ledger the runner wrote to

The model was: publish a build, roll it out to tenants in waves, track who is
on what, roll back the failures. It earns its keep across many tenant
databases in many regions. This is one database in one region, so all of it
is 0 rows and always has been.

`platform_versions` is NOT dropped here. It is the build record the fan-out
consumed -- `platform_upgrades.from_version/to_version` were its only
dependants -- and whether the platform keeps a version ledger of its own is a
separate decision. With this migration it simply has no dependants left.

THE FEATURE FLAGS. `platform_settings` is not the settings page -- that is
`platform_timeout_settings`, which stays, and which app/api/auth.py reads on
every token mint. This is a flag table (kind, default_on, rollout_pct) with
two per-org override tables hanging off it. Nothing has ever written a flag.

    platform_settings, platform_org_settings, platform_org_feature_overrides

    platform_tenant_placement   which region/shard an org lives in
    platform_rotation_policies  90-day rotation for passwords never stored
    platform_secret_usage_events  anomaly feed nothing writes

THE SECRET STORE IS THE ONE THAT NEEDS CARE, and it takes the same shape as
the connector tables in 0016 and the marketplace in 0018.

    platform_secrets          the label: name, owner, expiry, health
    platform_secret_versions  the material: ciphertext, wrapped_dek, nonce

Two Helix foreign keys point at it -- 02_identity_approvals_secrets.sql:804
and 03_connect_and_pulse.sql:87, both `(org_id, secret_id) REFERENCES
secrets (org_id, id)`. So the platform copy goes and
scripts/prefix_transform.py sends `secrets` and `secret_versions` to the
helix_ namespace, exactly as it now does for `connections`,
`connector_definitions` and `marketplace_listings`. That transform change is
the other half of this migration and does not belong in a migration.

Nothing in the control plane loses a capability: app/api/oidc.py reads its
client secret from the environment and says so in its own docstring, and
AgentCore and model-service resolve theirs through Azure Key Vault. The
column-privilege split meant the application role could never read
`platform_secret_versions.ciphertext` anyway.

Revision ID: 0019_drop_secrets_flags_fleet
Revises: 0018_drop_jobs_idp_marketplace
"""

from __future__ import annotations

from alembic import op

revision = "0019_drop_secrets_flags_fleet"
down_revision = "0018_drop_jobs_idp_marketplace"
branch_labels = None
depends_on = None

# Children before parents: secret_versions -> secrets, and the two override
# tables -> settings. CASCADE would cover it; the order documents the shape.
TABLES = [
    "platform_secret_versions",
    "platform_secret_usage_events",
    "platform_rotation_policies",
    "platform_secrets",
    "platform_service_clients",
    "platform_org_feature_overrides",
    "platform_org_settings",
    "platform_settings",
    "platform_tenant_placement",
    "platform_upgrades",
    "platform_workers",
]


def upgrade() -> None:
    for table in TABLES:
        op.execute(f"DROP TABLE IF EXISTS {table} CASCADE")

    # Same self-correcting form 0018 introduced: any allowlist row whose table
    # no longer exists. Three of these eleven were allowlisted (tenant_placement,
    # upgrades, workers) and naming them individually is how 0017 left a stale
    # row behind.
    op.execute("""
        DELETE FROM platform_global_control_plane_allowlist
         WHERE to_regclass('public.' || relname) IS NULL
    """)


def downgrade() -> None:
    msg = ("0019 removes the secret store, the feature flags and the fleet "
           "runner. Recreating them empty would not restore the two Helix "
           "foreign keys into `secrets`, which now resolve to the helix_ "
           "namespace; revert the commit instead.")
    raise NotImplementedError(msg)
