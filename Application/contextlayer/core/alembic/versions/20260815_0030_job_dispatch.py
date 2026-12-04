"""The cross-tenant claim surface a worker can actually read.

`helix_jobs` carries `lease_expires_at`, `leased_by`, `heartbeat_at`,
`run_after`, `attempts` and `max_attempts`, and the Job model's own docstring
says the work is *"leased with SKIP LOCKED rather than a separate broker"*. That
sentence is the only place `SKIP LOCKED` appears in the entire application. No
process leases anything; compiles and builds run in FastAPI `BackgroundTasks`,
so a restart strands a job in `running` with nothing to reclaim it.

**Why a worker cannot simply SELECT from `helix_jobs`, and why the obvious
workaround is worse.** The claim is inherently cross-tenant — *give me the next
queued job, whoever it belongs to* — and `helix_jobs` is tenant-owned. Verified
live rather than assumed: with no tenant context set,
`SELECT helix_current_org()` raises SQLSTATE 28000 *"tenant context not set"*.
The read does not return zero rows; it **errors**. So a worker cannot ask
`helix_jobs` the one question it needs to ask first.

The two tempting answers are both wrong:

* **`BYPASSRLS` on the worker role** hands it every tenant table at once to
  solve a scheduling problem. Migration 0000 already refuses to run if any
  `helix_*` role carries it.
* **An additive policy on `helix_jobs`** leaves the fail-closed
  `tenant_isolation` policy in the OR, and whether PostgreSQL evaluates it
  before short-circuiting is not a guarantee to build a queue on.

**The convention pack already answered this.** `helix_job_dispatch` is in
`helix_global_control_plane_allowlist` with the rationale *"cross-org fair
scheduling without a tenant session"* — the exact problem — and the table was
never created. This revision creates the thing the design already sanctioned.

**What it may and may not hold.** The allowlist's own comment: *"None may carry
a content-classed column."* So this holds identifiers and scheduling state and
nothing else — no payload, no error text from a tenant's data, no lake or
product name. A worker learns *that* a job exists and *whose* it is, then
immediately re-enters tenant scope through `Principal(org_id=…)` to learn
anything about it. Exactly one cross-tenant operation, and it is a primary key
and an owner.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0030_job_dispatch"
down_revision = "0029_normalization_and_mappings"
branch_labels = None
depends_on = None


def upgrade() -> None:
    conn = op.get_bind()

    conn.exec_driver_sql(
        """
        CREATE TABLE IF NOT EXISTS helix_job_dispatch (
            -- The job this schedules. Same id as helix_jobs, so the two are one
            -- row conceptually and no mapping table is needed.
            job_id           uuid PRIMARY KEY,

            -- The ONE fact the claim is allowed to learn without a tenant
            -- session. Everything else about the job is read inside
            -- Principal(org_id = this).
            org_id           uuid        NOT NULL,

            -- Enough to schedule fairly WITHOUT reading the tenant's row: which
            -- kind of work, how urgent, when it may run.
            kind             text        NOT NULL,
            priority         integer     NOT NULL DEFAULT 100,

            -- The scheduler's own state machine, deliberately SMALLER than the
            -- job's. `helix_jobs.state` stays the system of record for what
            -- happened; this records only what a claimer must know.
            state            text        NOT NULL DEFAULT 'queued',

            run_after        timestamptz NOT NULL DEFAULT now(),
            attempts         integer     NOT NULL DEFAULT 0,
            max_attempts     integer     NOT NULL DEFAULT 3,

            leased_by        text            NULL,
            lease_expires_at timestamptz     NULL,
            heartbeat_at     timestamptz     NULL,

            -- The dead-letter mark. `helix_change_events.dead_lettered_at` has
            -- existed since Pulse was written and nothing has ever set it; this
            -- one has a writer from the first commit.
            dead_lettered_at timestamptz     NULL,

            -- An error CLASS, never a message. A message can quote a tenant's
            -- data, and this table is readable without a tenant session --
            -- which is precisely why the allowlist forbids content here.
            last_error_class text            NULL,

            created_at       timestamptz NOT NULL DEFAULT now(),
            updated_at       timestamptz     NULL,

            CONSTRAINT ck_helix_job_dispatch_state CHECK (
                state IN ('queued','leased','done','failed','dead')),
            CONSTRAINT ck_helix_job_dispatch_attempts CHECK (
                attempts >= 0 AND max_attempts > 0),
            -- A lease names its holder and its expiry, or it is not a lease. A
            -- half-set lease is how a job becomes invisible to the reaper AND
            -- to the claimer at the same time.
            CONSTRAINT ck_helix_job_dispatch_lease CHECK (
                (leased_by IS NULL) = (lease_expires_at IS NULL)),
            CONSTRAINT ck_helix_job_dispatch_leased_has_holder CHECK (
                state <> 'leased' OR leased_by IS NOT NULL),
            CONSTRAINT ck_helix_job_dispatch_dead_is_terminal CHECK (
                (dead_lettered_at IS NULL) = (state <> 'dead'))
        );

        -- THE CLAIM INDEX. Partial, so it stays the size of the backlog rather
        -- than the size of history -- a queue table's index must not grow with
        -- every job ever run.
        CREATE INDEX IF NOT EXISTS ix_helix_job_dispatch_claimable
            ON helix_job_dispatch (priority, run_after, job_id)
            WHERE state = 'queued';

        -- The reaper's index: leases that have expired.
        CREATE INDEX IF NOT EXISTS ix_helix_job_dispatch_expired
            ON helix_job_dispatch (lease_expires_at)
            WHERE state = 'leased';

        -- Per-org depth, for the fair-scheduling this table is allowlisted for.
        CREATE INDEX IF NOT EXISTS ix_helix_job_dispatch_org
            ON helix_job_dispatch (org_id, state);
        """
    )

    # NO helix_apply_tenancy HERE, AND THAT IS THE POINT.
    #
    # Every other table in this lineage gets RLS. This one is in
    # `helix_global_control_plane_allowlist` precisely so it can be read without
    # a tenant session, and applying tenancy would recreate the deadlock it
    # exists to break: the claim needs the org_id, and RLS needs the org_id to
    # return the row that carries it.
    #
    # Asserted rather than assumed, so a future edit to the allowlist cannot
    # silently leave this table both unprotected and unsanctioned.
    allowed = conn.execute(
        sa.text(
            "SELECT count(*) FROM helix_global_control_plane_allowlist "
            " WHERE relname = 'helix_job_dispatch'"
        )
    ).scalar_one()
    if not allowed:
        raise RuntimeError(
            "helix_job_dispatch is not in helix_global_control_plane_allowlist. "
            "A tenant-classed table outside the allowlist must carry FORCE RLS, "
            "and this one cannot -- add it to the allowlist deliberately or do "
            "not create it."
        )

    op.execute(
        """
        COMMENT ON TABLE helix_job_dispatch IS
        'Cross-tenant claim surface. Holds job identity, owner and scheduling '
        'state -- NO content, per the control-plane allowlist. A worker claims '
        'here with SKIP LOCKED, learns only (job_id, org_id), then re-enters '
        'tenant scope for every other read. helix_jobs remains the system of '
        'record for what the job did.'
        """
    )

    granted = conn.execute(sa.text("SELECT helix_reconcile_grants()")).scalar_one()
    if not granted:
        raise RuntimeError(
            "helix_reconcile_grants() touched no relations after 0030; the "
            "tenancy conventions pack is not installed on this database."
        )


def downgrade() -> None:
    op.get_bind().exec_driver_sql("DROP TABLE IF EXISTS helix_job_dispatch;")
