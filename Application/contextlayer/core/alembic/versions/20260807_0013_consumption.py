"""The consumption layer — service accounts, scopes, and short-lived tokens.

The consumption surface is where every promise upstream becomes enforceable or
evaporates. A door with one static key, no expiry, no per-consumer policy and no
throttle makes RBAC, promotion gates and sensitivity tags into theatre.

**This extends what is already there rather than forking it.** The schema pack
already ships `helix_consumers` (the registry) and `helix_consumption_grants`
(product, stage, masking policy, row filters, daily quota) — and
`helix_consumers.service_account_id` already references a table nobody ever
created. Building a parallel grant model beside it would be two writers of one
rule, which is the mistake that has already cost this codebase a duplicated
mediation path.

So this migration adds exactly the three things that are missing:

**`helix_service_accounts`** — the ID card the registry already points at.
Client credentials minted in this platform's own console, not in a cloud
portal: a consumer needs exactly one thing, outbound HTTPS to the Gateway, so an
agent on a VM, on-prem box or a laptop consumes identically.

**`helix_access_tokens`** — the day-pass wristband that retires the static
`token_hash` sitting on each grant today. A stolen wristband dies in an hour; a
stolen card revokes in one click. Only the hash is stored, so a leak of this
table is not a leak of credentials.

**`helix_consumption_calls`** — per-call metering. Quotas, anomaly alerts,
usage billing and the answer-feedback vote all fall out of it rather than each
needing new capture.

Plus the columns the existing grant table lacks: `scopes` (an invoice agent
needs grades and approval limits, never pay figures), an explicit `state`, and
`requested_by` so maker-is-not-checker can be enforced by CHECK rather than by
convention.

Revision ID: 0013_consumption
Revises: 0012_decision_rules
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0013_consumption"
down_revision = "0012_decision_rules"
branch_labels = None
depends_on = None


DDL = """
-- ---------------------------------------------------------------- --
--  The robot's ID card. `helix_consumers.service_account_id` has
--  referenced this table since the schema pack shipped; it never existed.
-- ---------------------------------------------------------------- --
CREATE TABLE IF NOT EXISTS helix_service_accounts (
    id                  uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    org_id              uuid NOT NULL,
    workspace_id        uuid,

    client_id           text NOT NULL,
    -- The secret is NEVER stored. Only a hash, so "show me the secret again"
    -- is honestly impossible rather than merely discouraged.
    secret_hash         text NOT NULL,
    secret_last_four    text,
    secret_rotated_at   timestamptz,

    name                text NOT NULL,
    description         text,
    -- A named human, verified at registration rather than at first use. The
    -- estate of robots is a governed list, not a side effect of integration
    -- work: an agent nobody owns is an agent nobody switches off.
    owner_user_id       uuid NOT NULL,

    kind                text NOT NULL DEFAULT 'agent',
    status              text NOT NULL DEFAULT 'pending_approval',
    approved_by         uuid,
    approved_at         timestamptz,
    last_seen_at        timestamptz,
    disabled_reason     text,

    data_class          text NOT NULL DEFAULT 'operational_metadata',
    created_at          timestamptz NOT NULL DEFAULT now(),
    updated_at          timestamptz,

    CONSTRAINT ck_helix_service_accounts_status
        CHECK (status IN ('pending_approval','active','suspended','revoked')),
    CONSTRAINT ck_helix_service_accounts_kind
        CHECK (kind IN ('agent','copilot','workflow','ide','bi_tool','service')),
    -- Registration is an approved act. An account active without an approver
    -- is an ungoverned robot, and a CHECK makes that impossible rather than
    -- merely against policy.
    CONSTRAINT ck_helix_service_accounts_active_is_approved
        CHECK (status <> 'active' OR approved_by IS NOT NULL),
    CONSTRAINT uq_helix_service_accounts_org UNIQUE (org_id, id),
    CONSTRAINT uq_helix_service_accounts_client UNIQUE (client_id)
);

CREATE INDEX IF NOT EXISTS ix_helix_service_accounts_org
    ON helix_service_accounts (org_id, status);

-- ---------------------------------------------------------------- --
--  The day-pass wristband, retiring the static token on each grant
-- ---------------------------------------------------------------- --
CREATE TABLE IF NOT EXISTS helix_access_tokens (
    id                  uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    org_id              uuid NOT NULL,
    service_account_id  uuid NOT NULL,

    token_hash          text NOT NULL,
    -- The first characters, so a consumer can identify WHICH token is in a
    -- config file without the config file containing anything usable.
    token_prefix        text NOT NULL,

    scopes              jsonb NOT NULL DEFAULT '[]'::jsonb,
    -- Frozen at mint. A token must not widen when a grant widens: the
    -- wristband says what it said when it was issued, and a new grant means a
    -- new token rather than a quietly-upgraded old one.
    grant_ids           jsonb NOT NULL DEFAULT '[]'::jsonb,
    stage               text,

    issued_at           timestamptz NOT NULL DEFAULT now(),
    expires_at          timestamptz NOT NULL,
    revoked_at          timestamptz,
    last_used_at        timestamptz,
    use_count           integer NOT NULL DEFAULT 0,

    data_class          text NOT NULL DEFAULT 'secret',
    created_at          timestamptz NOT NULL DEFAULT now(),
    updated_at          timestamptz,

    CONSTRAINT uq_helix_access_tokens_org UNIQUE (org_id, id),
    CONSTRAINT uq_helix_access_tokens_hash UNIQUE (token_hash),
    CONSTRAINT ck_helix_access_tokens_ttl CHECK (expires_at > issued_at),
    CONSTRAINT fk_helix_access_tokens_account
        FOREIGN KEY (org_id, service_account_id)
        REFERENCES helix_service_accounts (org_id, id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS ix_helix_access_tokens_live
    ON helix_access_tokens (token_hash) WHERE revoked_at IS NULL;

-- ---------------------------------------------------------------- --
--  Metering. Quotas, anomalies, billing and the answer vote all
--  fall out of this rather than each needing new capture.
-- ---------------------------------------------------------------- --
CREATE TABLE IF NOT EXISTS helix_consumption_calls (
    id                  uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    org_id              uuid NOT NULL,
    service_account_id  uuid,
    consumer_id         uuid,
    grant_id            uuid,
    product_id          uuid,

    surface             text NOT NULL,
    operation           text NOT NULL,
    stage               text,

    outcome             text NOT NULL,
    latency_ms          integer,
    tokens_used         integer,
    -- Named, not counted. "3 fields masked" is a statistic; the list is an
    -- explanation a consumer can act on.
    policy_actions      jsonb NOT NULL DEFAULT '[]'::jsonb,
    ledger_entry_id     uuid,

    -- The vote rides the call record rather than a new table: the ledger id
    -- already pins version, citations, persona and maskings, so a vote is one
    -- field over existing state.
    feedback_vote       text,
    feedback_reason     text,
    feedback_at         timestamptz,

    data_class          text NOT NULL DEFAULT 'operational_metadata',
    created_at          timestamptz NOT NULL DEFAULT now(),
    updated_at          timestamptz,

    CONSTRAINT ck_helix_consumption_calls_outcome
        CHECK (outcome IN ('answer','no_grounded_answer','clarification_needed',
                           'refused','error','rate_limited')),
    CONSTRAINT ck_helix_consumption_calls_vote
        CHECK (feedback_vote IS NULL OR feedback_vote IN ('up','down')),
    CONSTRAINT uq_helix_consumption_calls_org UNIQUE (org_id, id)
);

CREATE INDEX IF NOT EXISTS ix_helix_consumption_calls_meter
    ON helix_consumption_calls (org_id, service_account_id, created_at DESC);
CREATE INDEX IF NOT EXISTS ix_helix_consumption_calls_ledger
    ON helix_consumption_calls (org_id, ledger_entry_id);

-- ---------------------------------------------------------------- --
--  What the existing grant table lacks
-- ---------------------------------------------------------------- --
-- Scopes: what THIS consumer may do, not what the product can do.
ALTER TABLE helix_consumption_grants
    ADD COLUMN IF NOT EXISTS scopes jsonb NOT NULL DEFAULT '[]'::jsonb;
-- An explicit lifecycle. Deriving state from `revoked_at IS NULL AND
-- expires_at > now()` scatters the same three-way condition across every
-- caller, and one of them always gets it wrong.
ALTER TABLE helix_consumption_grants
    ADD COLUMN IF NOT EXISTS state text NOT NULL DEFAULT 'pending_approval';
ALTER TABLE helix_consumption_grants
    ADD COLUMN IF NOT EXISTS requested_by uuid;
ALTER TABLE helix_consumption_grants
    ADD COLUMN IF NOT EXISTS qps_cap integer;
ALTER TABLE helix_consumption_grants
    ADD COLUMN IF NOT EXISTS service_account_id uuid;
-- An approval with no timestamp cannot be audited: "who approved this and
-- when" is one question, and the schema pack could only answer half of it.
ALTER TABLE helix_consumption_grants
    ADD COLUMN IF NOT EXISTS approved_at timestamptz;
ALTER TABLE helix_consumption_grants
    ADD COLUMN IF NOT EXISTS revoked_by uuid;

ALTER TABLE helix_consumption_grants
    DROP CONSTRAINT IF EXISTS ck_helix_consumption_grants_state;
ALTER TABLE helix_consumption_grants
    ADD CONSTRAINT ck_helix_consumption_grants_state
    CHECK (state IN ('pending_approval','active','expired','revoked'));

-- Maker is not checker. The first grant to a new consumer IS an approval, and
-- a grant that approved itself is the whole gate defeated.
ALTER TABLE helix_consumption_grants
    DROP CONSTRAINT IF EXISTS ck_helix_consumption_grants_four_eyes;
ALTER TABLE helix_consumption_grants
    ADD CONSTRAINT ck_helix_consumption_grants_four_eyes
    CHECK (approved_by IS NULL OR requested_by IS NULL
           OR approved_by <> requested_by);

ALTER TABLE helix_consumption_grants
    DROP CONSTRAINT IF EXISTS ck_helix_consumption_grants_active_approved;
ALTER TABLE helix_consumption_grants
    ADD CONSTRAINT ck_helix_consumption_grants_active_approved
    CHECK (state <> 'active' OR approved_by IS NOT NULL);

CREATE INDEX IF NOT EXISTS ix_helix_consumption_grants_lookup
    ON helix_consumption_grants (org_id, service_account_id, product_id, state);
"""


def upgrade() -> None:
    op.get_bind().exec_driver_sql(DDL)

    for table in ("helix_service_accounts", "helix_access_tokens",
                  "helix_consumption_calls"):
        op.execute(f"SELECT helix_apply_tenancy('{table}'::regclass)")

    op.execute(
        """
        COMMENT ON TABLE helix_access_tokens IS
        'Short-lived tokens minted from a service account, retiring the static '
        'per-grant token. Only the hash is stored: the token is shown once at '
        'mint and is unrecoverable afterwards.'
        """
    )

    conn = op.get_bind()
    n = conn.execute(sa.text("SELECT helix_reconcile_grants()")).scalar_one()
    if not n:
        raise RuntimeError("helix_reconcile_grants() touched no relations")


def downgrade() -> None:
    op.get_bind().exec_driver_sql(
        "DROP TABLE IF EXISTS helix_consumption_calls; "
        "DROP TABLE IF EXISTS helix_access_tokens; "
        "DROP TABLE IF EXISTS helix_service_accounts; "
        "ALTER TABLE helix_consumption_grants "
        "  DROP COLUMN IF EXISTS scopes, "
        "  DROP COLUMN IF EXISTS state, "
        "  DROP COLUMN IF EXISTS requested_by, "
        "  DROP COLUMN IF EXISTS qps_cap, "
        "  DROP COLUMN IF EXISTS service_account_id;"
    )
