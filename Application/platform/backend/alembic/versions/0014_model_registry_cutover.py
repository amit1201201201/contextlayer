"""carry AgentCore's registrations across, repoint the FKs, drop the old table

The schema merge is 0013. This is the cutover: the rows, the four foreign keys
that pointed at the old table, and its removal.

WHY THE FOREIGN KEYS MUST MOVE IN THE SAME MIGRATION as the rows. Three tables
and a self-reference point at agentcore_model_registry:

    agentcore_guardrail_catalogue.model_registry_id
    agentcore_model_approval_request.model_id
    agentcore_model_audit_log.model_id
    agentcore_model_registry.source_model_id   (self)

Dropping the table with those in place fails; repointing them before the rows
exist fails too. Rows first, then constraints, then the drop -- in one
transaction, so there is no window where a guardrail references a model nobody
can resolve.

IDS ARE PRESERVED. The copy keeps each row's primary key, which is what lets
the dependent rows keep their existing model_id values untouched. A fresh id
would have meant rewriting three child tables and hoping nothing else held a
reference in application memory.

THE OLD TABLE IS DROPPED HERE, not left as a shadow. A second table with the
same meaning is how the two drift; the whole point of decision 009 R1 was that
this list exists once. AgentCore's own lineage also drops it (acc5), so a fresh
database is correct whichever lineage runs first -- both use IF EXISTS.

Revision ID: 0014_model_registry_cutover
Revises: 0013_model_registry_merge
"""

from __future__ import annotations

from alembic import op

revision = "0014_model_registry_cutover"
down_revision = "0013_model_registry_merge"
branch_labels = None
depends_on = None

# (table, constraint, column) -- the four that name the old table.
FOREIGN_KEYS = [
    ("agentcore_guardrail_catalogue",
     "fk_guardrail_catalogue_model_registry_id_model_registry",
     "model_registry_id"),
    ("agentcore_model_approval_request",
     "fk_model_approval_request_model_id_model_registry", "model_id"),
    ("agentcore_model_audit_log",
     "fk_model_audit_log_model_id_model_registry", "model_id"),
]


def upgrade() -> None:
    op.execute("""
        DO $$
        DECLARE moved integer;
        BEGIN
          IF to_regclass('public.agentcore_model_registry') IS NULL THEN
            RAISE NOTICE 'no agentcore_model_registry; nothing to carry over';
            RETURN;
          END IF;

          -- COLUMN LIST WRITTEN OUT, not SELECT *. The two tables have
          -- different column orders, and a positional insert would put
          -- base_url into provider the day either one gains a column.
          INSERT INTO platform_model_registry
                (id, display_name, description, provider, model_name, base_url,
                 api_key_secret_ref, environment, provider_config, capabilities,
                 default_params, is_active, created_by, created_at, updated_at,
                 public_dept_ids, model_type, source_model_id, org_id, dept_id,
                 created_by_id, visibility_scope, approval_status, requested_by,
                 request_to, requested_at, reviewed_at, reviewed_by,
                 review_comments, review_attachments, environments, show_in,
                 rate_limit_rpm, rate_limit_tpm,
                 model_family, model_id, provider_snapshot_id, region,
                 data_retention_class, status)
          SELECT a.id, a.display_name, a.description, a.provider, a.model_name,
                 a.base_url, a.api_key_secret_ref, a.environment,
                 a.provider_config, a.capabilities, a.default_params,
                 a.is_active, a.created_by, a.created_at, a.updated_at,
                 a.public_dept_ids, a.model_type, a.source_model_id, a.org_id,
                 a.dept_id, a.created_by_id, a.visibility_scope,
                 a.approval_status, a.requested_by, a.request_to,
                 a.requested_at, a.reviewed_at, a.reviewed_by,
                 a.review_comments, a.review_attachments, a.environments,
                 a.show_in, a.rate_limit_rpm, a.rate_limit_tpm,
                 -- The governance columns AgentCore never collected. The
                 -- model's own name is a truer model_family/model_id than a
                 -- literal 'unspecified', so it is used where it exists.
                 COALESCE(a.model_name, 'unspecified'),
                 COALESCE(a.model_name, 'unspecified'),
                 'unspecified',
                 'unspecified',
                 'standard',
                 -- An AgentCore registration that is active IS active; one
                 -- awaiting review is 'proposed'. Mapping it to 'active'
                 -- regardless would claim approval nobody gave.
                 CASE WHEN a.is_active THEN 'active' ELSE 'proposed' END
            FROM agentcore_model_registry a
           WHERE NOT EXISTS (SELECT 1 FROM platform_model_registry p
                              WHERE p.id = a.id);
          GET DIAGNOSTICS moved = ROW_COUNT;
          RAISE NOTICE 'model registrations carried across: %', moved;
        END $$;
    """)

    for table, constraint, column in FOREIGN_KEYS:
        op.execute(f"ALTER TABLE IF EXISTS {table} "
                   f"DROP CONSTRAINT IF EXISTS {constraint}")
        op.execute(f"""
            DO $$
            BEGIN
              IF to_regclass('public.{table}') IS NOT NULL THEN
                ALTER TABLE {table}
                  ADD CONSTRAINT {constraint}
                  FOREIGN KEY ({column})
                  REFERENCES platform_model_registry (id);
              END IF;
            END $$;
        """)

    op.execute("DROP TABLE IF EXISTS agentcore_model_registry CASCADE")


def downgrade() -> None:
    # Deliberately not implemented. Recreating the table is easy; deciding
    # which of the merged rows belonged to it is not -- after this runs, an
    # AgentCore registration and a Helix one are the same shape in the same
    # table, which is the entire point. Revert the commit instead.
    msg = ("0014 merges two registries into one. Once merged the rows are "
           "indistinguishable by design; revert the commit rather than the "
           "migration.")
    raise NotImplementedError(msg)
