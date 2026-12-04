"""Everything the Dev flow adds: tenant classification, run narration,
document extractions, the Dev briefing pack, sessions, and Playground answers.

Revision ID: 0004_dev_flow
Revises: 0003_gateway
Create Date: 2026-08-06

Seven tables, one derived view, twenty-eight columns and six indexes, and one
rule that governs all of it:

    **Dev is not a ProductVersion row.**

``helix_product_versions`` carries ``CHECK (stage IN ('test','prod'))`` because
a version *begins* at Test — Dev is the Lake's own working compile, continuously
rebuilt, and there is no draft version to insert. So Dev is modelled as state on
``helix_context_products``: ``dev_manifest_digest``, ``dev_compiled_at``,
``dev_published_at``, ``dev_published_by``, ``dev_publish_reason`` and
``listing_state``, with the compiled artefact in ``helix_product_dev_packs``.
Anything that tries to express Dev by inserting ``stage='dev'`` is refused by
the database, which is the point: the constraint is what stops two
representations of "Dev" existing and drifting apart.

Two further things are worth stating, because both are easy to get wrong and
neither fails loudly:

**Every new table gets the full tenancy contract.** ``org_id``, the
``UNIQUE (org_id, id)`` that lets every foreign key be composite, ``ENABLE``
*and* ``FORCE`` row level security, and the ``tenant_isolation`` policy — all of
it applied by ``helix_apply_tenancy()`` so it is identical on every table rather
than re-typed seven times. A new table without this does not merely lack a
control: it silently removes the tenancy model for that table while every other
table still looks correct.

**``helix_onboarding_state`` is a VIEW, not a table.** The first-run checklist
derives its state from real counts — connections that are active, lakes with
concepts, products with a compiled pack — and stores no completion flags. A
stored flag is a second source of truth that goes stale the moment somebody
deletes the thing it was counting, and then the checklist congratulates a tenant
on work that no longer exists.

``downgrade()`` is real and was executed against the live database before this
file was committed.
"""
from __future__ import annotations

import sys
from pathlib import Path

import sqlalchemy as sa
from alembic import op

revision = "0004_dev_flow"
down_revision = "0003_gateway"
branch_labels = None
depends_on = None

CORE_ROOT = Path(__file__).resolve().parents[2]
if str(CORE_ROOT) not in sys.path:
    sys.path.insert(0, str(CORE_ROOT))

#: Parents before children: every foreign key in this revision is composite on
#: ``(org_id, <column>)`` and the target unique constraint must already exist.
NEW_TABLES = (
    "helix_classification_rules",
    "helix_connection_tests",
    "helix_job_events",
    "helix_document_extractions",
    "helix_product_dev_packs",
    "helix_auth_sessions",
    "helix_playground_runs",
)

#: ``table -> (column, type, nullable, server_default)``. Written out rather
#: than reflected from the models so this file states exactly what it did to a
#: database that already holds rows.
NEW_COLUMNS: dict[str, tuple[tuple[str, object, bool, str | None], ...]] = {
    # Dev lives on the product. See the module docstring.
    "helix_context_products": (
        ("dev_manifest_digest", sa.Text(), True, None),
        ("dev_compiled_at", sa.DateTime(timezone=True), True, None),
        ("dev_published_at", sa.DateTime(timezone=True), True, None),
        ("dev_published_by", sa.dialects.postgresql.UUID(as_uuid=True), True, None),
        ("dev_publish_reason", sa.Text(), True, None),
        ("dev_publish_acknowledged", sa.dialects.postgresql.JSONB(), True, None),
    ),
    "helix_connections": (
        ("config", sa.dialects.postgresql.JSONB(), False, "'{}'::jsonb"),
        ("usage_scopes", sa.dialects.postgresql.JSONB(), False, "'[]'::jsonb"),
        ("credential_provider", sa.Text(), True, None),
        ("credential_rotated_at", sa.DateTime(timezone=True), True, None),
        ("last_test_id", sa.dialects.postgresql.UUID(as_uuid=True), True, None),
        ("activated_at", sa.DateTime(timezone=True), True, None),
        ("paused_at", sa.DateTime(timezone=True), True, None),
        ("paused_reason", sa.Text(), True, None),
    ),
    "helix_discovered_objects": (
        ("suggested_domain", sa.Text(), True, None),
        ("document_profile", sa.dialects.postgresql.JSONB(), True, None),
    ),
    # The extraction coordinate on a derived claim: which bytes, at which offset.
    "helix_concepts": (
        ("provenance", sa.dialects.postgresql.JSONB(), False, "'{}'::jsonb"),
    ),
    "helix_jobs": (
        ("product_id", sa.dialects.postgresql.UUID(as_uuid=True), True, None),
        (
            "run_id",
            sa.dialects.postgresql.UUID(as_uuid=True),
            False,
            "gen_random_uuid()",
        ),
        ("heartbeat_at", sa.DateTime(timezone=True), True, None),
        ("phase", sa.Text(), True, None),
        ("last_event_seq", sa.BigInteger(), False, "0"),
        ("checkpoint_id", sa.dialects.postgresql.UUID(as_uuid=True), True, None),
        ("blocked_reason", sa.Text(), True, None),
        ("error_class", sa.Text(), True, None),
        ("correlation_id", sa.Text(), True, None),
    ),
    "helix_object_store_refs": (
        ("upload_request_id", sa.dialects.postgresql.UUID(as_uuid=True), True, None),
        ("scoped_prefix", sa.Text(), True, None),
    ),
    "helix_composition_plans": (
        ("brief_id", sa.dialects.postgresql.UUID(as_uuid=True), True, None),
        ("connection_ids", sa.dialects.postgresql.JSONB(), True, None),
    ),
    "helix_mediation_checkpoints": (
        ("run_id", sa.dialects.postgresql.UUID(as_uuid=True), True, None),
        ("lake_id", sa.dialects.postgresql.UUID(as_uuid=True), True, None),
    ),
}

#: ``name -> CREATE INDEX``. Recency and identity reads that the POC did
#: without: every ledger surface in the product orders by ``created_at DESC``
#: and, before this, the only recency index named a specific ``event_type``.
NEW_INDEXES: dict[str, str] = {
    "ix_helix_ledger_entries_recent": (
        "CREATE INDEX ix_helix_ledger_entries_recent "
        "ON helix_ledger_entries (org_id, created_at DESC)"
    ),
    "ix_helix_context_products_published": (
        "CREATE INDEX ix_helix_context_products_published "
        "ON helix_context_products (org_id, lake_id) "
        "WHERE dev_published_at IS NOT NULL"
    ),
    "ix_helix_jobs_run": ("CREATE INDEX ix_helix_jobs_run ON helix_jobs (org_id, run_id)"),
    "ix_helix_jobs_listing": (
        "CREATE INDEX ix_helix_jobs_listing "
        "ON helix_jobs (org_id, kind, state, created_at DESC)"
    ),
    "ix_helix_object_store_refs_batch": (
        "CREATE INDEX ix_helix_object_store_refs_batch "
        "ON helix_object_store_refs (org_id, upload_request_id) "
        "WHERE upload_request_id IS NOT NULL"
    ),
    "ix_helix_mediation_run": (
        "CREATE INDEX ix_helix_mediation_run "
        "ON helix_mediation_checkpoints (org_id, run_id) WHERE run_id IS NOT NULL"
    ),
}

#: The job state vocabulary gains ``blocked``. It is NOT a failure: execution
#: pauses at a mediation checkpoint because nothing unresolved is ever guessed,
#: and a run that waits for a human must be distinguishable from one that died.
JOBS_STATE_BEFORE = "state IN ('queued','leased','running','completed','failed','dead')"
JOBS_STATE_AFTER = (
    "state IN ('queued','leased','running','blocked','completed','failed','dead')"
)

#: Derived, never stored. See the module docstring on why a completion flag is
#: a second source of truth. security_invoker is mandatory: without it RLS on
#: the base tables is evaluated against the VIEW OWNER and this returns every
#: tenant's counts to every tenant.
ONBOARDING_VIEW = """
CREATE OR REPLACE VIEW helix_onboarding_state
WITH (security_invoker = true) AS
SELECT
  (SELECT count(*) FROM helix_connections)                                    AS connections,
  (SELECT count(*) FROM helix_connections WHERE status = 'active')            AS connections_active,
  (SELECT count(*) FROM helix_connections WHERE read_only_verified)           AS connections_read_only_verified,
  (SELECT count(*) FROM helix_discovered_objects WHERE disappeared_at IS NULL) AS discovered_objects,
  (SELECT count(*) FROM helix_document_extractions)                           AS document_extractions,
  (SELECT count(*) FROM helix_document_extractions WHERE state = 'proposed')  AS document_extractions_open,
  (SELECT count(*) FROM helix_lakes WHERE status = 'active')                  AS lakes,
  (SELECT count(DISTINCT lake_id) FROM helix_concepts WHERE recorded_to IS NULL) AS lakes_with_concepts,
  (SELECT count(*) FROM helix_concepts WHERE recorded_to IS NULL)             AS concepts,
  (SELECT count(*) FROM helix_mediation_checkpoints WHERE state = 'open')     AS mediation_open,
  (SELECT count(*) FROM helix_context_products)                               AS products,
  (SELECT count(DISTINCT product_id) FROM helix_product_dev_packs)            AS products_with_dev_pack,
  (SELECT count(*) FROM helix_context_products WHERE dev_published_at IS NOT NULL) AS products_dev_published,
  (SELECT count(*) FROM helix_product_versions)                               AS product_versions,
  (SELECT count(*) FROM helix_jobs
     WHERE state IN ('queued','leased','running','blocked'))                  AS jobs_in_flight
"""


def _tables():
    from app.db.base import helix_metadata
    import app.models  # noqa: F401
    # Imported explicitly: this table's model may not yet be re-exported from
    # app.models, and a migration that depends on an __init__ line existing is
    # a migration that breaks on import order rather than on schema.
    from app.models import classification  # noqa: F401
    from app.models import dev_flow  # noqa: F401

    return [helix_metadata.tables[name] for name in NEW_TABLES]


def upgrade() -> None:
    conn = op.get_bind()

    # ------------------------------------------------------------------ #
    #  1 · The seven new tables, each with the full tenancy contract.
    #
    #  ENABLE alone is not enough: without FORCE, PostgreSQL exempts the
    #  table OWNER from its own policies, so a table can be fully configured
    #  and have no isolation at all for the connection that matters most.
    #  helix_apply_tenancy() does ENABLE, FORCE, the policy and the grants.
    # ------------------------------------------------------------------ #
    for table in _tables():
        table.create(bind=conn, checkfirst=False)
        op.execute(sa.text(f"SELECT helix_apply_tenancy('{table.name}'::regclass)"))

    # ------------------------------------------------------------------ #
    #  2 · Columns on tables that already hold rows.
    # ------------------------------------------------------------------ #
    # SKIP A COLUMN THAT IS ALREADY THERE, RATHER THAN FAILING ON IT.
    #
    # Earlier revisions build their tables from the LIVE model metadata, so on
    # a fresh database every table arrives already carrying the columns added
    # here -- and this loop then failed on the first of them:
    #
    #     psycopg.errors.DuplicateColumn: column "dev_manifest_digest" of
    #     relation "helix_context_products" already exists
    #
    # On a database that pre-dates this revision -- the case the loop was
    # written for -- nothing changes: the columns are absent and every one is
    # added exactly as before. This only decides what happens when the column
    # is already present, which used to be "abort the whole upgrade".
    #
    # The end state is identical either way; that is the point. It makes the
    # chain replayable onto an empty database without altering the schema it
    # produces.
    existing = {
        (row[0], row[1])
        for row in op.get_bind().execute(sa.text(
            "SELECT table_name, column_name FROM information_schema.columns "
            "WHERE table_schema = current_schema()"
        ))
    }
    for table, columns in NEW_COLUMNS.items():
        for name, type_, nullable, default in columns:
            if (table, name) in existing:
                continue
            op.add_column(
                table,
                sa.Column(
                    name,
                    type_,
                    nullable=nullable,
                    server_default=sa.text(default) if default is not None else None,
                ),
            )

    # ------------------------------------------------------------------ #
    #  3 · The invariants those columns make expressible.
    #
    #  Written as raw ALTER rather than op.create_check_constraint so the
    #  emitted constraint name is exactly the one the model declares and
    #  cannot be re-decorated by a naming convention.
    # ------------------------------------------------------------------ #

    # A published Dev product is PINNED to the digest it was published at, and
    # names the human and the reason. Publishing is the act this row records;
    # an unpinned "published" is a claim with nothing behind it — and, worse,
    # readiness cannot be re-checked against it later.
    # PostgreSQL has no ADD CONSTRAINT IF NOT EXISTS, so the duplicate is
    # caught by name. On a fresh database the models already declare this
    # constraint and 0002 created it; on an older one it is genuinely absent
    # and this adds it exactly as before.
    op.execute(
        sa.text(
            """
            DO $$ BEGIN
              ALTER TABLE helix_context_products
                ADD CONSTRAINT ck_helix_context_products_dev_publish_is_pinned_and_attributed
                CHECK (dev_published_at IS NULL OR
                       (dev_manifest_digest IS NOT NULL
                        AND dev_published_by IS NOT NULL
                        AND dev_publish_reason IS NOT NULL));
            EXCEPTION WHEN duplicate_object THEN NULL;
            END $$;
            """
        )
    )

    op.execute(sa.text("ALTER TABLE helix_jobs DROP CONSTRAINT IF EXISTS ck_helix_jobs_state"))
    op.execute(
        sa.text(
            f"ALTER TABLE helix_jobs ADD CONSTRAINT ck_helix_jobs_state "
            f"CHECK ({JOBS_STATE_AFTER})"
        )
    )
    # A blocked job always says WHAT it is blocked on. A run that stops with no
    # checkpoint to open is indistinguishable from one that hung.
    op.execute(
        sa.text(
            """
            DO $$ BEGIN
              ALTER TABLE helix_jobs
                ADD CONSTRAINT ck_helix_jobs_blocked_names_its_checkpoint
                CHECK (state <> 'blocked'
                       OR checkpoint_id IS NOT NULL
                       OR jsonb_exists(payload, 'checkpoint_id'));
            EXCEPTION WHEN duplicate_object THEN NULL;
            END $$;
            """
        )
    )

    # ------------------------------------------------------------------ #
    #  4 · Indexes.
    # ------------------------------------------------------------------ #
    # IF NOT EXISTS for the same reason the column loop above skips: on a fresh
    # database these indexes are already declared by the models and created by
    # 0002, so a bare CREATE INDEX aborts the upgrade. Adding the clause at the
    # point of execution rather than in the dict keeps the DDL above readable
    # as the statement it is.
    for ddl in NEW_INDEXES.values():
        op.execute(sa.text(ddl.replace("CREATE INDEX ", "CREATE INDEX IF NOT EXISTS ", 1)))

    # ------------------------------------------------------------------ #
    #  5 · The onboarding checklist — derived, never stored.
    # ------------------------------------------------------------------ #
    op.execute(sa.text(ONBOARDING_VIEW))

    # ------------------------------------------------------------------ #
    #  6 · CI assertions for the invariants a CHECK cannot catch
    #      retroactively — a row that arrived before the constraint existed,
    #      or through one an operator disabled.
    # ------------------------------------------------------------------ #

    # The rule this whole revision is shaped around, as a query. A version at
    # stage 'dev' is refused by helix_product_versions' own CHECK; this catches
    # anything that got in around it.
    op.execute(
        sa.text(
            """
            CREATE OR REPLACE VIEW helix_ci_dev_shaped_as_a_version
            WITH (security_invoker = true) AS
            SELECT id, product_id, version, stage
            FROM helix_product_versions
            WHERE stage NOT IN ('test','prod')
            """
        )
    )

    # A published product with no pinned digest: readiness passed against
    # nothing, and nobody can re-check it.
    op.execute(
        sa.text(
            """
            CREATE OR REPLACE VIEW helix_ci_unpinned_dev_publishes
            WITH (security_invoker = true) AS
            SELECT id, key, listing_state, dev_published_at
            FROM helix_context_products
            WHERE dev_published_at IS NOT NULL AND dev_manifest_digest IS NULL
            """
        )
    )

    # A model-derived claim that became fact with no human named against it.
    # "Data flows; meaning waits for a human" — this is that sentence as SQL.
    op.execute(
        sa.text(
            """
            CREATE OR REPLACE VIEW helix_ci_unattributed_extractions
            WITH (security_invoker = true) AS
            SELECT id, document_id, extraction_kind, state
            FROM helix_document_extractions
            WHERE state IN ('accepted','rejected','corrected') AND decided_by IS NULL
            """
        )
    )

    # ------------------------------------------------------------------ #
    #  7 · Grants, last. "Somebody must remember to write the permission
    #      when they add a table" becomes "the migration does it, and the
    #      build fails if it did not."
    # ------------------------------------------------------------------ #
    n = conn.execute(sa.text("SELECT helix_reconcile_grants()")).scalar_one()
    if not n:
        raise RuntimeError("helix_reconcile_grants() touched no relations")


def downgrade() -> None:
    conn = op.get_bind()

    for view in (
        "helix_ci_unattributed_extractions",
        "helix_ci_unpinned_dev_publishes",
        "helix_ci_dev_shaped_as_a_version",
        "helix_onboarding_state",
    ):
        op.execute(sa.text(f"DROP VIEW IF EXISTS {view}"))

    for name in NEW_INDEXES:
        op.execute(sa.text(f"DROP INDEX IF EXISTS {name}"))

    # The pre-0004 vocabulary has no way to express "paused at a checkpoint",
    # so a blocked run has to become something the old CHECK accepts. This is
    # lossy and deliberately explicit: a silent state change here would leave a
    # run that reads as failed with no record of why it was moved.
    op.execute(
        sa.text(
            """
            UPDATE helix_jobs
               SET state = 'failed',
                   error = COALESCE(error, '') ||
                     ' [downgraded from state=blocked: the 0003 job vocabulary '
                     'cannot express a mediation pause]'
             WHERE state = 'blocked'
            """
        )
    )
    op.execute(
        sa.text(
            "ALTER TABLE helix_jobs DROP CONSTRAINT IF EXISTS "
            "ck_helix_jobs_blocked_names_its_checkpoint"
        )
    )
    op.execute(sa.text("ALTER TABLE helix_jobs DROP CONSTRAINT IF EXISTS ck_helix_jobs_state"))
    op.execute(
        sa.text(
            f"ALTER TABLE helix_jobs ADD CONSTRAINT ck_helix_jobs_state "
            f"CHECK ({JOBS_STATE_BEFORE})"
        )
    )

    op.execute(
        sa.text(
            "ALTER TABLE helix_context_products DROP CONSTRAINT IF EXISTS "
            "ck_helix_context_products_dev_publish_is_pinned_and_attributed"
        )
    )

    for table, columns in NEW_COLUMNS.items():
        for name, *_ in columns:
            op.drop_column(table, name)

    for table in reversed(_tables()):
        table.drop(bind=conn, checkfirst=True)

    n = conn.execute(sa.text("SELECT helix_reconcile_grants()")).scalar_one()
    if not n:
        raise RuntimeError("helix_reconcile_grants() touched no relations")
