"""The remaining 51 tables: attestation, reconciliation, Atlas, Autopilot,
Connect, Pulse, Learn, and the infra spine.

Revision ID: 0002_full_lineage
Revises: 0001_graph_foundation
Create Date: 2026-08-05

Hand-written for the same reason 0001 was: the things this schema actually
depends on are the things autogenerate cannot express — HNSW index parameters,
append-only triggers, partial unique indexes with ``NULLS NOT DISTINCT``, and
the tenancy contract itself.
"""
from __future__ import annotations

import sys
from pathlib import Path

import sqlalchemy as sa
from alembic import op

revision = "0002_full_lineage"
down_revision = "0001_graph_foundation"
branch_labels = None
depends_on = None

CORE_ROOT = Path(__file__).resolve().parents[2]
if str(CORE_ROOT) not in sys.path:
    sys.path.insert(0, str(CORE_ROOT))


#: THE FIFTY-ONE TABLES THIS REVISION ADDS, NAMED RATHER THAN DERIVED.
#:
#: This list used to be computed as "every table in the model metadata except
#: the eleven the graph foundation created". That subtraction is correct only
#: on the day it is written. `helix_metadata` grows every time a model is
#: added, so the derived list silently absorbed the tables belonging to LATER
#: revisions -- 0003_gateway's consumers, 0004_dev_flow's auth sessions, and
#: every table added after them -- and created them here, several revisions
#: before the migration that is supposed to add them. Replaying the chain onto
#: a fresh database therefore failed with
#:
#:     psycopg.errors.DuplicateTable: relation "helix_consumers" already exists
#:
#: A migration is a snapshot of one moment in a schema's history and has to
#: produce the same result forever. Naming the tables freezes that moment; the
#: count matches this revision's own docstring, and a model added tomorrow
#: belongs to tomorrow's revision rather than quietly joining this one.
#:
#: Order is the metadata's topological order: parents before children, because
#: every foreign key here is composite on (org_id, id) and the target unique
#: constraint must already exist.
NEW_TABLES = (
    "helix_certification_policies",
    "helix_connections",
    "helix_jobs",
    "helix_learning_channels",
    "helix_ledger_entries",
    "helix_object_store_refs",
    "helix_queue_assignment_rules",
    "helix_sla_policies",
    "helix_task_slot_mappings",
    "helix_tool_invocations",
    "helix_ai_assist_events",
    "helix_authoritative_assignments",
    "helix_autopilot_threads",
    "helix_bulk_operations",
    "helix_capture_watermarks",
    "helix_certifications",
    "helix_change_events",
    "helix_concept_embeddings",
    "helix_concept_utilization",
    "helix_constraint_violations",
    "helix_derivation_jobs",
    "helix_discovered_objects",
    "helix_drift_items",
    "helix_freshness_slos",
    "helix_glossary_engagements",
    "helix_graph_proposals",
    "helix_improvement_proposals",
    "helix_lake_retrieval_config",
    "helix_mapping_rules",
    "helix_preference_pairs",
    "helix_proposals",
    "helix_quality_snapshots",
    "helix_reconciliation_runs",
    "helix_retrieval_traces",
    "helix_review_queue_items",
    "helix_saved_graph_views",
    "helix_schema_drift_events",
    "helix_sub_ontologies",
    "helix_autopilot_briefs",
    "helix_autopilot_memory",
    "helix_autopilot_messages",
    "helix_bulk_operation_items",
    "helix_composition_plans",
    "helix_mediation_checkpoints",
    "helix_profile_samples",
    "helix_proposal_changes",
    "helix_proposal_comments",
    "helix_reconciliation_decisions",
    "helix_attested_computations",
    "helix_plan_items",
    "helix_attestation_verdicts",
)


def _new_tables():
    from app.db.base import helix_metadata
    import app.models  # noqa: F401

    wanted = set(NEW_TABLES)
    by_name = {t.name: t for t in helix_metadata.sorted_tables}
    missing = wanted - by_name.keys()
    if missing:
        # Louder than a DuplicateTable several statements later.
        raise RuntimeError(
            f"tables named by 0002_full_lineage are absent from the model "
            f"metadata: {sorted(missing)}")
    return [t for t in helix_metadata.sorted_tables if t.name in wanted]


def upgrade() -> None:
    conn = op.get_bind()
    tables = _new_tables()

    for table in tables:
        table.create(bind=conn, checkfirst=False)

    # ---------------------------------------------------------------- #
    #  The tenancy contract on every new tenant-owned table.
    # ---------------------------------------------------------------- #
    from app.db.base import helix_metadata  # noqa: F401
    import app.models as models

    for table in tables:
        if "org_id" in table.c:
            op.execute(sa.text(f"SELECT helix_apply_tenancy('{table.name}'::regclass)"))

    for name in models.RETAINED_TABLES:
        op.execute(sa.text(f"SELECT helix_forbid_delete('{name}'::regclass)"))

    # ---------------------------------------------------------------- #
    #  The ledger: append-only, two independent mechanisms.
    #
    #  A revoked privilege can be re-granted by an operator and a trigger can be
    #  disabled by one -- but doing BOTH leaves a trail, which is the whole
    #  point of an audit ledger.
    # ---------------------------------------------------------------- #
    op.execute(sa.text("SELECT helix_make_immutable('helix_ledger_entries'::regclass)"))

    # Sequence allocation per org, so `seq` is dense per tenant and the chain is
    # verifiable row by row without scanning other tenants' entries.
    op.execute(
        sa.text(
            """
            CREATE OR REPLACE FUNCTION helix_ledger_next_seq(p_org uuid)
            RETURNS bigint LANGUAGE sql AS $$
              SELECT COALESCE(MAX(seq), 0) + 1
              FROM helix_ledger_entries WHERE org_id = p_org
            $$;
            """
        )
    )

    # ---------------------------------------------------------------- #
    #  pgvector: HNSW per lake-local access pattern.
    #
    #  Cosine distance, m=16 / ef_construction=64. These are not expressible in
    #  the model and they decide recall, so they belong in the migration where
    #  they can be reviewed and changed deliberately.
    # ---------------------------------------------------------------- #
    op.execute(
        sa.text(
            "CREATE INDEX helix_concept_embeddings_hnsw "
            "ON helix_concept_embeddings USING hnsw (embedding vector_cosine_ops) "
            "WITH (m = 16, ef_construction = 64)"
        )
    )
    op.execute(
        sa.text(
            "CREATE INDEX helix_concept_embeddings_lake "
            "ON helix_concept_embeddings (org_id, lake_id, scope) "
            "WHERE recorded_to IS NULL"
        )
    )

    # ---------------------------------------------------------------- #
    #  CI assertions specific to this half of the schema.
    # ---------------------------------------------------------------- #

    # A plan approved by nobody, or an executed plan that was never approved.
    # The Autopilot prepares; it never approves.
    op.execute(
        sa.text(
            """
            CREATE OR REPLACE VIEW helix_ci_executed_plans_without_approval
            WITH (security_invoker = true) AS
            SELECT id, thread_id, version
            FROM helix_composition_plans
            WHERE state = 'executed' AND approved_by IS NULL
            """
        )
    )

    # An Autopilot ledger entry with no human behind it. The CHECK refuses the
    # write; this catches anything that arrived before it existed.
    op.execute(
        sa.text(
            """
            CREATE OR REPLACE VIEW helix_ci_unattributed_autopilot_acts
            WITH (security_invoker = true) AS
            SELECT id, event_type, created_at
            FROM helix_ledger_entries
            WHERE actor_type = 'autopilot' AND on_behalf_of_user_id IS NULL
            """
        )
    )

    # A displayed value from an Attested Computation with no passing verdict.
    # The fourth invariant, as a query.
    op.execute(
        sa.text(
            """
            CREATE OR REPLACE VIEW helix_ci_unattested_displays
            WITH (security_invoker = true) AS
            SELECT v.id, v.computation_id, v.reason
            FROM helix_attestation_verdicts v
            WHERE NOT v.ok AND v.claimed_value IS NOT NULL
            """
        )
    )

    # A judge slot resolving to the same model family as an answer slot --
    # including on FALLBACKS, which is defect S2: checking only fallback_order=0
    # leaves the rule defeated on exactly the path that runs when the primary
    # is down.
    op.execute(
        sa.text(
            """
            CREATE OR REPLACE VIEW helix_ci_judge_family_collisions
            WITH (security_invoker = true) AS
            SELECT j.id AS judge_mapping_id, a.id AS answer_mapping_id,
                   j.model_family, j.fallback_order AS judge_fallback,
                   a.fallback_order AS answer_fallback
            FROM helix_task_slot_mappings j
            JOIN helix_task_slot_mappings a
              ON a.org_id = j.org_id
             AND COALESCE(a.workspace_id, '00000000-0000-0000-0000-000000000000'::uuid)
               = COALESCE(j.workspace_id, '00000000-0000-0000-0000-000000000000'::uuid)
             AND a.model_family = j.model_family
             AND a.slot_key = 'answer.synthesis'
            WHERE j.slot_key = 'eval.judge' AND j.model_family IS NOT NULL
            """
        )
    )

    n = conn.execute(sa.text("SELECT helix_reconcile_grants()")).scalar_one()
    if not n:
        raise RuntimeError("helix_reconcile_grants() touched no relations")


def downgrade() -> None:
    for view in (
        "helix_ci_judge_family_collisions",
        "helix_ci_unattested_displays",
        "helix_ci_unattributed_autopilot_acts",
        "helix_ci_executed_plans_without_approval",
    ):
        op.execute(sa.text(f"DROP VIEW IF EXISTS {view}"))

    op.execute(sa.text("DROP FUNCTION IF EXISTS helix_ledger_next_seq(uuid)"))
    op.execute(
        sa.text(
            "DROP TRIGGER IF EXISTS trg_immutable_helix_ledger_entries "
            "ON helix_ledger_entries"
        )
    )

    conn = op.get_bind()
    for table in reversed(_new_tables()):
        table.drop(bind=conn, checkfirst=True)

    op.execute(sa.text("DELETE FROM helix_retained_relations WHERE relname <> 'helix_concepts'"))
