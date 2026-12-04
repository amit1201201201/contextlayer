"""platform baseline - the platform_ namespace, as op.create_table()

Revision ID: 0001_platform_baseline
Revises:
Create Date: 2026-08-04

SELF-CONTAINED. This revision creates every platform_ table with
op.create_table(), the same way AgentCore's 191 revisions do. It reads NOTHING
at runtime.

The previous version applied `build/*.sql`, produced by prefix_transform.py.
That was wrong for a reason that has nothing to do with taste: `build/` is
GENERATED AND GITIGNORED, so a fresh checkout could not run
`alembic upgrade head` at all -- the migration raised "build/… is missing"
before it created a single table. A migration that depends on a build step is
not a migration.

GENERATED FROM A LOADED DATABASE, NOT HAND-TYPED. 58 tables and ~1,100 column
definitions is far too much to transcribe without error, and reflection cannot
drift from DDL that has already been validated by PostgreSQL. The source of
truth remains helix/core/sql_source/; this file is its compiled form, checked
in so it needs no compiler to run.

WHAT op.create_table() CANNOT EXPRESS is in EXTRA_DDL below, inline as SQL
strings: row-level security and its FORCE flag, 40 policies, the triggers, and
the generated discriminator columns. Autogenerate silently omits every one of
them -- a diff against this schema looks clean while dropping all of its
tenancy enforcement. That is why the RLS statements are asserted at the end of
upgrade() rather than trusted.
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy import TEXT
from sqlalchemy.dialects import postgresql


class LTREE(sa.types.UserDefinedType):
    """`ltree`, which SQLAlchemy does not know and reflection returns as
    NullType -- a type that cannot be used to CREATE a column.

    Every scope_path in this schema is an ltree, and the capability hot path
    resolves through `@>` containment over a GiST index on it. Emitting these
    columns as anything else would create a schema that loads and then answers
    scope queries wrongly.
    """

    cache_ok = True

    def get_col_spec(self, **kw):        # noqa: ARG002
        return "ltree"

# alembic's own bookkeeping table for THIS lineage. Named here because
# upgrade() has to grant on it explicitly -- see the note there.
VERSION_TABLE_NAME = "alembic_version_platform"

revision = "0001_platform_baseline"
# The shared contract is NOT a revision. app/bootstrap.py applies it before
# alembic runs, and its docstring says why: roles are cluster-level, three
# lineages share them, and the event trigger needs SUPERUSER -- which a
# migration cannot degrade gracefully around and bootstrap.py can.
# 0000 DEFINES `app_current_org()`, WHICH THIS FILE CALLS 46 TIMES.
#
# This said `down_revision = None` and 0000's source file was missing from the
# tree entirely -- only its compiled .pyc survived, and git had no record of
# it. So the platform lineage had no base that created the tenancy functions,
# and `alembic upgrade head` against a FRESH database failed on the first
# policy with "function app_current_org() does not exist". Every existing
# database worked, because 0000 had run on them back when the file existed.
#
# That is the worst shape a migration defect can take: invisible everywhere it
# has already run, and fatal on the one machine that matters -- a new
# environment, a new developer, or a restore.
down_revision = "0000_shared_conventions"
branch_labels = None
depends_on = None


def _create_tables() -> None:
    op.create_table('platform_action_catalogue',
    sa.Column('id', sa.UUID(), server_default=sa.text('gen_random_uuid()'), autoincrement=False, nullable=False),
    sa.Column('key', sa.TEXT(), autoincrement=False, nullable=False),
    sa.Column('plane', sa.TEXT(), autoincrement=False, nullable=False),
    sa.Column('description', sa.TEXT(), autoincrement=False, nullable=True),
    sa.Column('risk_class', sa.TEXT(), autoincrement=False, nullable=True),
    sa.Column('requires_mfa_freshness', sa.BOOLEAN(), server_default=sa.text('false'), autoincrement=False, nullable=False),
    sa.Column('catalogue_version', sa.INTEGER(), server_default=sa.text('1'), autoincrement=False, nullable=False),
    sa.Column('deprecated_at', postgresql.TIMESTAMP(timezone=True), autoincrement=False, nullable=True),
    sa.CheckConstraint("risk_class = ANY (ARRAY['low'::text, 'medium'::text, 'high'::text, 'dual_control'::text])", name='platform_action_catalogue_risk_class_check'),
    sa.PrimaryKeyConstraint('id', name='platform_action_catalogue_pkey'),
    sa.UniqueConstraint('key', name='platform_action_catalogue_key_key', postgresql_include=[], postgresql_nulls_not_distinct=False)
    )
    op.create_table('platform_global_control_plane_allowlist',
    sa.Column('relname', sa.TEXT(), autoincrement=False, nullable=False),
    sa.Column('rationale', sa.TEXT(), autoincrement=False, nullable=False),
    sa.PrimaryKeyConstraint('relname', name='platform_global_control_plane_allowlist_pkey')
    )
    op.create_table('platform_identity_providers',
    sa.Column('id', sa.UUID(), server_default=sa.text('gen_random_uuid()'), autoincrement=False, nullable=False),
    sa.Column('org_id', sa.UUID(), server_default=sa.text('app_current_org()'), autoincrement=False, nullable=False),
    sa.Column('kind', sa.TEXT(), autoincrement=False, nullable=False),
    sa.Column('issuer', sa.TEXT(), autoincrement=False, nullable=False),
    sa.Column('client_id', sa.TEXT(), autoincrement=False, nullable=True),
    sa.Column('client_secret_id', sa.UUID(), autoincrement=False, nullable=True),
    sa.Column('jwks_uri', sa.TEXT(), autoincrement=False, nullable=True),
    sa.Column('scim_enabled', sa.BOOLEAN(), server_default=sa.text('false'), autoincrement=False, nullable=False),
    sa.Column('scim_token_secret_id', sa.UUID(), autoincrement=False, nullable=True),
    sa.Column('allowed_email_domains', postgresql.ARRAY(sa.TEXT()), autoincrement=False, nullable=True),
    sa.Column('stepup_required_actions', postgresql.ARRAY(sa.TEXT()), autoincrement=False, nullable=True),
    sa.Column('status', sa.TEXT(), server_default=sa.text("'active'::text"), autoincrement=False, nullable=False),
    sa.Column('data_class', postgresql.DOMAIN('data_class_t', TEXT()), server_default=sa.text("'operational_metadata'::text"), autoincrement=False, nullable=False),
    sa.Column('created_at', postgresql.TIMESTAMP(timezone=True), server_default=sa.text('now()'), autoincrement=False, nullable=False),
    sa.Column('updated_at', postgresql.TIMESTAMP(timezone=True), autoincrement=False, nullable=True),
    sa.CheckConstraint("kind = ANY (ARRAY['oidc'::text, 'saml'::text])", name='platform_identity_providers_kind_check'),
    sa.PrimaryKeyConstraint('id', name='platform_identity_providers_pkey'),
    sa.UniqueConstraint('org_id', 'id', name='platform_identity_providers_org_id_id_key', postgresql_include=[], postgresql_nulls_not_distinct=False),
    sa.UniqueConstraint('org_id', 'issuer', name='platform_identity_providers_org_id_issuer_key', postgresql_include=[], postgresql_nulls_not_distinct=False),
    comment='Replaces the deleted X-User-Email path. The auth_time claim is propagated so MFA freshness is evaluable as a policy condition on high-risk actions.'
    )
    op.create_table('platform_identity_reconciliation_exceptions',
    sa.Column('id', sa.UUID(), server_default=sa.text('gen_random_uuid()'), autoincrement=False, nullable=False),
    sa.Column('org_id', sa.UUID(), server_default=sa.text('app_current_org()'), autoincrement=False, nullable=False),
    sa.Column('source_user_id', sa.UUID(), autoincrement=False, nullable=False),
    sa.Column('scalar_role', sa.TEXT(), autoincrement=False, nullable=True),
    sa.Column('membership_role', sa.TEXT(), autoincrement=False, nullable=True),
    sa.Column('kind', sa.TEXT(), autoincrement=False, nullable=False),
    sa.Column('detail', postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'{}'::jsonb"), autoincrement=False, nullable=False),
    sa.Column('state', sa.TEXT(), server_default=sa.text("'open'::text"), autoincrement=False, nullable=False),
    sa.Column('resolved_as', sa.TEXT(), autoincrement=False, nullable=True),
    sa.Column('resolved_by', sa.UUID(), autoincrement=False, nullable=True),
    sa.Column('resolved_at', postgresql.TIMESTAMP(timezone=True), autoincrement=False, nullable=True),
    sa.Column('data_class', postgresql.DOMAIN('data_class_t', TEXT()), server_default=sa.text("'operational_metadata'::text"), autoincrement=False, nullable=False),
    sa.Column('created_at', postgresql.TIMESTAMP(timezone=True), server_default=sa.text('now()'), autoincrement=False, nullable=False),
    sa.CheckConstraint("kind = ANY (ARRAY['role_disagreement'::text, 'orphan_membership'::text, 'missing_membership'::text, 'duplicate_email'::text, 'unresolvable_org'::text])", name='platform_identity_reconciliation_exceptions_kind_check'),
    sa.CheckConstraint("state = 'open'::text OR resolved_as IS NOT NULL AND resolved_at IS NOT NULL", name='identity_recon_resolved_has_resolution'),
    sa.CheckConstraint("state = ANY (ARRAY['open'::text, 'resolved'::text, 'accepted_as_is'::text])", name='platform_identity_reconciliation_exceptions_state_check'),
    sa.PrimaryKeyConstraint('id', name='platform_identity_reconciliation_exceptions_pkey'),
    sa.UniqueConstraint('org_id', 'id', name='platform_identity_reconciliation_exceptions_org_id_id_key', postgresql_include=[], postgresql_nulls_not_distinct=False),
    sa.UniqueConstraint('org_id', 'source_user_id', 'kind', name='platform_identity_reconciliation_org_id_source_user_id_kind_key', postgresql_include=[], postgresql_nulls_not_distinct=False),
    comment='The import queue for rows where AgentCore scalar user.role disagrees with its membership role_id. AgentCore authorises on the scalar and never on the membership (07 3.1), so the disagreement is real and a human decides. 07 Gate 4 requires this queue drained to zero before the writer flips.'
    )
    op.create_table('platform_oidc_login_transactions',
    sa.Column('id', sa.UUID(), server_default=sa.text('gen_random_uuid()'), autoincrement=False, nullable=False),
    sa.Column('org_id', sa.UUID(), server_default=sa.text('app_current_org()'), autoincrement=False, nullable=False),
    sa.Column('state_secret', sa.TEXT(), autoincrement=False, nullable=False),
    sa.Column('nonce', sa.TEXT(), autoincrement=False, nullable=False),
    sa.Column('code_verifier', sa.TEXT(), autoincrement=False, nullable=False),
    sa.Column('redirect_uri', sa.TEXT(), autoincrement=False, nullable=False),
    sa.Column('return_to', sa.TEXT(), autoincrement=False, nullable=True),
    sa.Column('audience', sa.TEXT(), autoincrement=False, nullable=False),
    sa.Column('created_at', postgresql.TIMESTAMP(timezone=True), server_default=sa.text('now()'), autoincrement=False, nullable=False),
    sa.Column('expires_at', postgresql.TIMESTAMP(timezone=True), autoincrement=False, nullable=False),
    sa.Column('consumed_at', postgresql.TIMESTAMP(timezone=True), autoincrement=False, nullable=True),
    sa.Column('data_class', postgresql.DOMAIN('data_class_t', TEXT()), server_default=sa.text("'operational_metadata'::text"), autoincrement=False, nullable=False),
    sa.CheckConstraint("audience = ANY (ARRAY['agentcore'::text, 'helix'::text, 'platform'::text])", name='platform_oidc_login_transactions_audience_check'),
    sa.PrimaryKeyConstraint('id', name='platform_oidc_login_transactions_pkey'),
    sa.UniqueConstraint('org_id', 'id', name='platform_oidc_login_transactions_org_id_id_key', postgresql_include=[], postgresql_nulls_not_distinct=False),
    sa.UniqueConstraint('org_id', 'state_secret', name='platform_oidc_login_transactions_org_id_state_secret_key', postgresql_include=[], postgresql_nulls_not_distinct=False),
    comment='Server-side state for one authorization-code sign-in. Holds the PKCE code_verifier, which must never reach the browser, and enforces single use by consuming the row. Rows are worthless after expires_at and may be deleted freely.'
    )
    op.create_table('platform_operators',
    sa.Column('id', sa.UUID(), server_default=sa.text('gen_random_uuid()'), autoincrement=False, nullable=False),
    sa.Column('subject_id', sa.TEXT(), autoincrement=False, nullable=False),
    sa.Column('display_name', sa.TEXT(), autoincrement=False, nullable=False),
    sa.Column('status', sa.TEXT(), server_default=sa.text("'active'::text"), autoincrement=False, nullable=False),
    sa.Column('mfa_required', sa.BOOLEAN(), server_default=sa.text('true'), autoincrement=False, nullable=False),
    sa.Column('created_at', postgresql.TIMESTAMP(timezone=True), server_default=sa.text('now()'), autoincrement=False, nullable=False),
    sa.Column('created_by', sa.UUID(), autoincrement=False, nullable=True),
    sa.Column('retired_at', postgresql.TIMESTAMP(timezone=True), autoincrement=False, nullable=True),
    sa.CheckConstraint("status = ANY (ARRAY['active'::text, 'suspended'::text, 'retired'::text])", name='platform_operators_status_check'),
    sa.ForeignKeyConstraint(['created_by'], ['platform_operators.id'], name='platform_operators_created_by_fkey'),
    sa.PrimaryKeyConstraint('id', name='platform_operators_pkey'),
    sa.UniqueConstraint('subject_id', name='platform_operators_subject_id_key', postgresql_include=[], postgresql_nulls_not_distinct=False),
    comment='The platform-setup identity. No org, no binding, no tenant content -- by table placement, not by permission. At least TWO active operators are required: org provisioning and version publishing are dual-control (Doc 01 section 3.5). There is no static API-key path to Root; a long-lived shared secret granting platform authority lands in access logs, proxy logs and Referer headers.'
    )
    op.create_table('platform_org_session_policy',
    sa.Column('id', sa.UUID(), server_default=sa.text('gen_random_uuid()'), autoincrement=False, nullable=False),
    sa.Column('org_id', sa.UUID(), server_default=sa.text('app_current_org()'), autoincrement=False, nullable=False),
    sa.Column('setting_key', sa.TEXT(), autoincrement=False, nullable=False),
    sa.Column('value_seconds', sa.INTEGER(), autoincrement=False, nullable=True),
    sa.Column('value_text', sa.TEXT(), autoincrement=False, nullable=True),
    sa.Column('enabled', sa.BOOLEAN(), server_default=sa.text('true'), autoincrement=False, nullable=False),
    sa.Column('updated_by', sa.UUID(), autoincrement=False, nullable=True),
    sa.Column('data_class', postgresql.DOMAIN('data_class_t', TEXT()), server_default=sa.text("'operational_metadata'::text"), autoincrement=False, nullable=False),
    sa.Column('created_at', postgresql.TIMESTAMP(timezone=True), server_default=sa.text('now()'), autoincrement=False, nullable=False),
    sa.Column('updated_at', postgresql.TIMESTAMP(timezone=True), autoincrement=False, nullable=True),
    sa.CheckConstraint('value_seconds IS NOT NULL OR value_text IS NOT NULL', name='org_session_policy_has_a_value'),
    sa.PrimaryKeyConstraint('id', name='platform_org_session_policy_pkey'),
    sa.UniqueConstraint('org_id', 'id', name='platform_org_session_policy_org_id_id_key', postgresql_include=[], postgresql_nulls_not_distinct=False),
    sa.UniqueConstraint('org_id', 'setting_key', name='platform_org_session_policy_org_id_setting_key_key', postgresql_include=[], postgresql_nulls_not_distinct=False),
    comment='Replaces AgentCore timeout_settings, which carries UNIQUE(setting_key) and no org_id -- one session timeout for every customer. Per-org is the fix, not a feature.'
    )
    op.create_table('platform_org_units',
    sa.Column('id', sa.UUID(), server_default=sa.text('gen_random_uuid()'), autoincrement=False, nullable=False),
    sa.Column('org_id', sa.UUID(), server_default=sa.text('app_current_org()'), autoincrement=False, nullable=False),
    sa.Column('kind', sa.TEXT(), autoincrement=False, nullable=False),
    sa.Column('parent_id', sa.UUID(), autoincrement=False, nullable=True),
    sa.Column('key', postgresql.CITEXT(), autoincrement=False, nullable=False),
    sa.Column('name', sa.TEXT(), autoincrement=False, nullable=False),
    sa.Column('scope_path', LTREE(), autoincrement=False, nullable=False),
    sa.Column('policy_floor_id', sa.UUID(), autoincrement=False, nullable=True),
    sa.Column('archived_at', postgresql.TIMESTAMP(timezone=True), autoincrement=False, nullable=True),
    sa.Column('status', sa.TEXT(), autoincrement=False, nullable=True),
    sa.Column('sunset_at', postgresql.TIMESTAMP(timezone=True), autoincrement=False, nullable=True),
    sa.Column('created_by', sa.UUID(), autoincrement=False, nullable=True),
    sa.Column('data_class', postgresql.DOMAIN('data_class_t', TEXT()), server_default=sa.text("'operational_metadata'::text"), autoincrement=False, nullable=False),
    sa.Column('created_at', postgresql.TIMESTAMP(timezone=True), server_default=sa.text('now()'), autoincrement=False, nullable=False),
    sa.Column('updated_at', postgresql.TIMESTAMP(timezone=True), autoincrement=False, nullable=True),
    sa.CheckConstraint("kind <> 'domain'::text OR parent_id IS NULL", name='org_units_domain_is_root'),
    sa.CheckConstraint("kind <> 'workspace'::text OR status IS NOT NULL", name='org_units_workspace_has_status'),
    sa.CheckConstraint("kind = ANY (ARRAY['domain'::text, 'workspace'::text])", name='platform_org_units_kind_check'),
    sa.CheckConstraint("status = ANY (ARRAY['active'::text, 'deprecated'::text, 'sunset'::text, 'archived'::text])", name='platform_org_units_status_check'),
    sa.ForeignKeyConstraint(['org_id', 'parent_id'], ['platform_org_units.org_id', 'platform_org_units.id'], name='platform_org_units_org_id_parent_id_fkey'),
    sa.PrimaryKeyConstraint('id', name='platform_org_units_pkey'),
    sa.UniqueConstraint('org_id', 'id', 'kind', name='platform_org_units_org_id_id_kind_key', postgresql_include=[], postgresql_nulls_not_distinct=False),
    sa.UniqueConstraint('org_id', 'id', name='platform_org_units_org_id_id_key', postgresql_include=[], postgresql_nulls_not_distinct=False),
    sa.UniqueConstraint('org_id', 'kind', 'key', name='platform_org_units_org_id_kind_key_key', postgresql_include=[], postgresql_nulls_not_distinct=False),
    sa.UniqueConstraint('org_id', 'scope_path', name='platform_org_units_org_id_scope_path_key', postgresql_include=[], postgresql_nulls_not_distinct=False),
    comment='The scope tree. kind=domain is the optional delegation tier, created only when one person administers >=3 workspaces of a business line; kind=workspace is the collaboration boundary. Dissolving a domain re-parents its workspaces but domain-scoped bindings do NOT silently follow (Doc 01 3.8 row 13). Hard delete of a workspace is impossible while consumer grants exist: deprecate -> notify -> sunset -> archive. NOTE: the workspace boundary is enforced by a scope_path prefix predicate in the APP layer, not by RLS -- RLS alone would let a Finance creator read an HR lake inside the same org.',
    postgresql_ignore_search_path=False
    )
    # AgentCore's column names, and only the columns something reads.
    # 0007_org_columns performs the same change on databases that already
    # applied the previous shape; this is the fresh-database path, so a new
    # deployment never creates slug / home_region / residency_family /
    # isolation_mode / regulated_mode / super_admin_standing_read at all.
    op.create_table('platform_organizations',
    sa.Column('id', sa.UUID(), server_default=sa.text('gen_random_uuid()'), autoincrement=False, nullable=False),
    sa.Column('name', sa.TEXT(), autoincrement=False, nullable=False),
    sa.Column('description', sa.TEXT(), autoincrement=False, nullable=True),
    sa.Column('tier', sa.TEXT(), server_default=sa.text("'standard'::text"), autoincrement=False, nullable=False),
    # Which product(s) this organisation exists in. 0008_org_products applies
    # the same change to databases built before it.
    sa.Column('products', postgresql.ARRAY(sa.TEXT()), server_default=sa.text("ARRAY['agentcore']::text[]"), autoincrement=False, nullable=False),
    sa.Column('status', sa.TEXT(), server_default=sa.text("'active'::text"), autoincrement=False, nullable=False),
    sa.Column('owner_user_id', sa.UUID(), autoincrement=False, nullable=True),
    sa.Column('created_by', sa.UUID(), autoincrement=False, nullable=True),
    # The erasure trail, kept: platform_deletion_certificates exists to
    # outlive what it erased, and a certificate with no record of when
    # deletion fell due is not a trail.
    sa.Column('soft_delete_at', postgresql.TIMESTAMP(timezone=True), autoincrement=False, nullable=True),
    sa.Column('erase_at', postgresql.TIMESTAMP(timezone=True), autoincrement=False, nullable=True),
    sa.Column('created_at', postgresql.TIMESTAMP(timezone=True), server_default=sa.text('now()'), autoincrement=False, nullable=False),
    sa.Column('updated_by', sa.UUID(), autoincrement=False, nullable=True),
    sa.Column('updated_at', postgresql.TIMESTAMP(timezone=True), autoincrement=False, nullable=True),
    sa.CheckConstraint("status = ANY (ARRAY['provisioning'::text, 'active'::text, 'suspended'::text, 'soft_deleted'::text, 'erased'::text])", name='platform_organizations_status_check'),
    sa.CheckConstraint("products <@ ARRAY['agentcore','helix']::text[] AND array_length(products, 1) >= 1", name='ck_platform_organizations_products'),
    sa.PrimaryKeyConstraint('id', name='platform_organizations_pkey'),
    comment='Tenant root and hard trust boundary. Cannot be tenant-owned: it defines tenancy. Creation is a workflow (Doc 02 3.8), never a row insert.',
    postgresql_ignore_search_path=False
    )
    op.create_table('platform_persons',
    sa.Column('id', sa.UUID(), server_default=sa.text('gen_random_uuid()'), autoincrement=False, nullable=False),
    sa.Column('primary_idp_subject', sa.TEXT(), autoincrement=False, nullable=False),
    sa.Column('display_name', sa.TEXT(), autoincrement=False, nullable=True),
    sa.Column('contact_email', postgresql.CITEXT(), autoincrement=False, nullable=True),
    sa.Column('status', sa.TEXT(), server_default=sa.text("'active'::text"), autoincrement=False, nullable=False),
    sa.Column('purged_at', postgresql.TIMESTAMP(timezone=True), autoincrement=False, nullable=True),
    sa.Column('created_at', postgresql.TIMESTAMP(timezone=True), server_default=sa.text('now()'), autoincrement=False, nullable=False),
    sa.Column('updated_at', postgresql.TIMESTAMP(timezone=True), autoincrement=False, nullable=True),
    sa.CheckConstraint("status = ANY (ARRAY['active'::text, 'suspended'::text, 'deceased'::text, 'purged'::text])", name='platform_persons_status_check'),
    sa.PrimaryKeyConstraint('id', name='platform_persons_pkey'),
    sa.UniqueConstraint('primary_idp_subject', name='platform_persons_primary_idp_subject_key', postgresql_include=[], postgresql_nulls_not_distinct=False),
    comment='One row per human across every organisation. No org_id by design: a person working for two customers is one human with two principals. RLS is membership-derived rather than org-compared, because primary_idp_subject is a directly identifying corporate identifier and an unrestricted read would enumerate every human in every tenant of both products (07 6.2).',
    postgresql_ignore_search_path=False
    )
    op.create_table('platform_post_hoc_reviews',
    sa.Column('id', sa.UUID(), server_default=sa.text('gen_random_uuid()'), autoincrement=False, nullable=False),
    sa.Column('org_id', sa.UUID(), server_default=sa.text('app_current_org()'), autoincrement=False, nullable=False),
    sa.Column('trigger_kind', sa.TEXT(), autoincrement=False, nullable=False),
    sa.Column('source_id', sa.UUID(), autoincrement=False, nullable=False),
    sa.Column('opened_at', postgresql.TIMESTAMP(timezone=True), server_default=sa.text('now()'), autoincrement=False, nullable=False),
    sa.Column('due_at', postgresql.TIMESTAMP(timezone=True), server_default=sa.text("(now() + '48:00:00'::interval)"), autoincrement=False, nullable=False),
    sa.Column('assignee_id', sa.UUID(), autoincrement=False, nullable=True),
    sa.Column('state', sa.TEXT(), server_default=sa.text("'open'::text"), autoincrement=False, nullable=False),
    sa.Column('findings', sa.TEXT(), autoincrement=False, nullable=True),
    sa.Column('completed_at', postgresql.TIMESTAMP(timezone=True), autoincrement=False, nullable=True),
    sa.Column('data_class', postgresql.DOMAIN('data_class_t', TEXT()), server_default=sa.text("'operational_metadata'::text"), autoincrement=False, nullable=False),
    sa.Column('created_at', postgresql.TIMESTAMP(timezone=True), server_default=sa.text('now()'), autoincrement=False, nullable=False),
    sa.CheckConstraint("state = ANY (ARRAY['open'::text, 'completed'::text, 'overdue'::text])", name='platform_post_hoc_reviews_state_check'),
    sa.CheckConstraint("trigger_kind = ANY (ARRAY['expedited'::text, 'break_glass'::text, 'emergency_patch'::text, 'rollback'::text])", name='platform_post_hoc_reviews_trigger_kind_check'),
    sa.PrimaryKeyConstraint('id', name='platform_post_hoc_reviews_pkey'),
    sa.UniqueConstraint('org_id', 'id', name='platform_post_hoc_reviews_org_id_id_key', postgresql_include=[], postgresql_nulls_not_distinct=False),
    comment='Emergencies have a path, not an exemption. Speed is available; silence is not.'
    )
    op.create_table('platform_role_binding_history',
    sa.Column('id', sa.UUID(), server_default=sa.text('gen_random_uuid()'), autoincrement=False, nullable=False),
    sa.Column('org_id', sa.UUID(), server_default=sa.text('app_current_org()'), autoincrement=False, nullable=False),
    sa.Column('binding_id', sa.UUID(), autoincrement=False, nullable=False),
    sa.Column('op', sa.TEXT(), autoincrement=False, nullable=False),
    sa.Column('row_snapshot', postgresql.JSONB(astext_type=sa.Text()), autoincrement=False, nullable=False),
    sa.Column('sys_from', postgresql.TIMESTAMP(timezone=True), autoincrement=False, nullable=False),
    sa.Column('actor_id', sa.UUID(), autoincrement=False, nullable=True),
    sa.Column('data_class', postgresql.DOMAIN('data_class_t', TEXT()), server_default=sa.text("'operational_metadata'::text"), autoincrement=False, nullable=False),
    sa.Column('created_at', postgresql.TIMESTAMP(timezone=True), server_default=sa.text('now()'), autoincrement=False, nullable=False),
    sa.CheckConstraint("op = ANY (ARRAY['insert'::text, 'update'::text, 'delete'::text])", name='platform_role_binding_history_op_check'),
    sa.PrimaryKeyConstraint('id', name='platform_role_binding_history_pkey'),
    sa.UniqueConstraint('org_id', 'id', name='platform_role_binding_history_org_id_id_key', postgresql_include=[], postgresql_nulls_not_distinct=False)
    )
    op.create_table('platform_roles',
    sa.Column('id', sa.UUID(), server_default=sa.text('gen_random_uuid()'), autoincrement=False, nullable=False),
    sa.Column('app', sa.TEXT(), autoincrement=False, nullable=True),
    sa.Column('key', sa.TEXT(), autoincrement=False, nullable=False),
    sa.Column('display_name', sa.TEXT(), autoincrement=False, nullable=False, comment='The label the product shows. Stored per row, so each product renders its own words and no translation table is needed -- decision 010. AgentCore shows "Department Admin"; Helix shows "Workspace Admin".'),
    sa.Column('is_bundle', sa.BOOLEAN(), server_default=sa.text('false'), autoincrement=False, nullable=False),
    sa.Column('splits_into', postgresql.ARRAY(sa.UUID()), autoincrement=False, nullable=True),
    sa.Column('min_scope_type', postgresql.DOMAIN('scope_type_t', TEXT()), autoincrement=False, nullable=True),
    sa.Column('can_approve', sa.BOOLEAN(), server_default=sa.text('false'), autoincrement=False, nullable=False),
    sa.Column('is_read_only', sa.BOOLEAN(), server_default=sa.text('false'), autoincrement=False, nullable=False),
    sa.CheckConstraint("app IS NULL OR (app = ANY (ARRAY['agentcore'::text, 'helix'::text]))", name='platform_roles_app_check'),
    sa.PrimaryKeyConstraint('id', name='platform_roles_pkey'),
    sa.UniqueConstraint('app', 'key', name='platform_roles_app_key_key', postgresql_include=[], postgresql_nulls_not_distinct=False),
    comment='Two vocabularies, side by side, keyed UNIQUE (app, key). agentcore.super_admin and helix.super_admin are different rows with different action sets and neither pretends to be the other. There is deliberately no domain_admin or lake_admin role in Helix: "Domain Admin" is workspace_admin bound at domain scope -- presentation, not a role (Doc 01 3.2). AgentCore keeps department_admin as a real stored role, and keeps its display label too (decision 010).'
    )
    op.create_table('platform_operator_actions',
    sa.Column('id', sa.BIGINT(), server_default=sa.text("nextval('platform_operator_actions_id_seq'::regclass)"), autoincrement=True, nullable=False),
    sa.Column('operator_id', sa.UUID(), autoincrement=False, nullable=False),
    sa.Column('second_operator_id', sa.UUID(), autoincrement=False, nullable=True),
    sa.Column('action', sa.TEXT(), autoincrement=False, nullable=False),
    sa.Column('target_org_id', sa.UUID(), autoincrement=False, nullable=True),
    sa.Column('detail', postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'{}'::jsonb"), autoincrement=False, nullable=False),
    sa.Column('reason', sa.TEXT(), autoincrement=False, nullable=False),
    sa.Column('occurred_at', postgresql.TIMESTAMP(timezone=True), server_default=sa.text('now()'), autoincrement=False, nullable=False),
    sa.ForeignKeyConstraint(['operator_id'], ['platform_operators.id'], name='platform_operator_actions_operator_id_fkey'),
    sa.ForeignKeyConstraint(['second_operator_id'], ['platform_operators.id'], name='platform_operator_actions_second_operator_id_fkey'),
    sa.ForeignKeyConstraint(['target_org_id'], ['platform_organizations.id'], name='platform_operator_actions_target_org_id_fkey'),
    sa.PrimaryKeyConstraint('id', name='platform_operator_actions_pkey'),
    comment="Immutable platform-plane audit, separate from every tenant Ledger. NOTE: binding an org's first Super Admin ALSO writes into that org's own ledger_entries -- a vendor must never be able to insert an administrator into a customer tenant invisibly (Doc 01 section 3.1.1)."
    )
    op.create_table('platform_org_kms_keys',
    sa.Column('id', sa.UUID(), server_default=sa.text('gen_random_uuid()'), autoincrement=False, nullable=False),
    sa.Column('org_id', sa.UUID(), autoincrement=False, nullable=False),
    sa.Column('key_ref', sa.TEXT(), autoincrement=False, nullable=False),
    sa.Column('purpose', sa.TEXT(), autoincrement=False, nullable=False),
    sa.Column('version', sa.INTEGER(), autoincrement=False, nullable=False),
    sa.Column('created_at', postgresql.TIMESTAMP(timezone=True), server_default=sa.text('now()'), autoincrement=False, nullable=False),
    sa.Column('rotated_at', postgresql.TIMESTAMP(timezone=True), autoincrement=False, nullable=True),
    sa.Column('destroyed_at', postgresql.TIMESTAMP(timezone=True), autoincrement=False, nullable=True),
    sa.CheckConstraint("purpose = ANY (ARRAY['platform_secrets'::text, 'content'::text, 'signing'::text])", name='platform_org_kms_keys_purpose_check'),
    sa.ForeignKeyConstraint(['org_id'], ['platform_organizations.id'], name='platform_org_kms_keys_org_id_fkey'),
    sa.PrimaryKeyConstraint('id', name='platform_org_kms_keys_pkey'),
    sa.UniqueConstraint('org_id', 'purpose', 'version', name='platform_org_kms_keys_org_id_purpose_version_key', postgresql_include=[], postgresql_nulls_not_distinct=False),
    comment='Destroying the KEK is the cryptographic-erasure path. The destruction record must outlive the data it made unreadable.'
    )
    op.create_table('platform_org_quotas',
    sa.Column('org_id', sa.UUID(), autoincrement=False, nullable=False),
    sa.Column('compile_concurrency', sa.INTEGER(), server_default=sa.text('10'), autoincrement=False, nullable=False),
    sa.Column('pulse_events_per_min', sa.INTEGER(), server_default=sa.text('5000'), autoincrement=False, nullable=False),
    sa.Column('gateway_qps', sa.INTEGER(), server_default=sa.text('50'), autoincrement=False, nullable=False),
    sa.Column('storage_gb', sa.INTEGER(), server_default=sa.text('100'), autoincrement=False, nullable=False),
    sa.Column('llm_daily_tokens', sa.BIGINT(), server_default=sa.text('10000000'), autoincrement=False, nullable=False),
    sa.Column('authoring_block_pct', sa.NUMERIC(), server_default=sa.text('0.80'), autoincrement=False, nullable=False),
    sa.Column('consumption_block_pct', sa.NUMERIC(), server_default=sa.text('1.00'), autoincrement=False, nullable=False),
    sa.Column('fair_share_weight', sa.NUMERIC(), server_default=sa.text('1.0'), autoincrement=False, nullable=False),
    sa.Column('data_class', postgresql.DOMAIN('data_class_t', TEXT()), server_default=sa.text("'operational_metadata'::text"), autoincrement=False, nullable=False),
    sa.ForeignKeyConstraint(['org_id'], ['platform_organizations.id'], name='platform_org_quotas_org_id_fkey'),
    sa.PrimaryKeyConstraint('org_id', name='platform_org_quotas_pkey')
    )
    op.create_table('platform_principals',
    sa.Column('id', sa.UUID(), server_default=sa.text('gen_random_uuid()'), autoincrement=False, nullable=False),
    sa.Column('org_id', sa.UUID(), server_default=sa.text('app_current_org()'), autoincrement=False, nullable=False),
    sa.Column('type', sa.TEXT(), server_default=sa.text("'human'::text"), autoincrement=False, nullable=False),
    sa.Column('display_name', sa.TEXT(), autoincrement=False, nullable=True),
    sa.Column('status', sa.TEXT(), server_default=sa.text("'active'::text"), autoincrement=False, nullable=False),
    sa.Column('data_class', postgresql.DOMAIN('data_class_t', TEXT()), server_default=sa.text("'operational_metadata'::text"), autoincrement=False, nullable=False),
    sa.Column('identity_provider_id', sa.UUID(), autoincrement=False, nullable=True),
    sa.Column('external_idp_subject', sa.TEXT(), autoincrement=False, nullable=True),
    sa.Column('email', postgresql.CITEXT(), autoincrement=False, nullable=True),
    sa.Column('scim_external_id', sa.TEXT(), autoincrement=False, nullable=True),
    sa.Column('last_auth_time', postgresql.TIMESTAMP(timezone=True), autoincrement=False, nullable=True),
    sa.Column('mfa_enrolled', sa.BOOLEAN(), server_default=sa.text('false'), autoincrement=False, nullable=False),
    sa.Column('capabilities_epoch', sa.BIGINT(), server_default=sa.text('1'), autoincrement=False, nullable=False),
    sa.Column('deprovisioned_at', postgresql.TIMESTAMP(timezone=True), autoincrement=False, nullable=True),
    sa.Column('name', sa.TEXT(), autoincrement=False, nullable=True),
    sa.Column('client_id', sa.TEXT(), autoincrement=False, nullable=True),
    sa.Column('client_secret_hash', sa.TEXT(), autoincrement=False, nullable=True),
    sa.Column('owner_principal_id', sa.UUID(), autoincrement=False, nullable=True),
    sa.Column('workspace_id', sa.UUID(), autoincrement=False, nullable=True),
    sa.Column('is_synthetic', sa.BOOLEAN(), server_default=sa.text('false'), autoincrement=False, nullable=False),
    sa.Column('derived_from_cross_org_grant_id', sa.UUID(), autoincrement=False, nullable=True),
    sa.Column('loginable', sa.BOOLEAN(), server_default=sa.text('false'), autoincrement=False, nullable=False),
    sa.Column('scope_path', LTREE(), autoincrement=False, nullable=True),
    sa.Column('secret_rotated_at', postgresql.TIMESTAMP(timezone=True), autoincrement=False, nullable=True),
    sa.Column('last_used_at', postgresql.TIMESTAMP(timezone=True), autoincrement=False, nullable=True),
    sa.Column('created_at', postgresql.TIMESTAMP(timezone=True), server_default=sa.text('now()'), autoincrement=False, nullable=False),
    sa.Column('updated_at', postgresql.TIMESTAMP(timezone=True), autoincrement=False, nullable=True),
    sa.Column('person_id', sa.UUID(), autoincrement=False, nullable=True, comment='The human behind this per-org identity. NULL for service_account and autopilot principals, which have no person; enforced by principals_machine_has_no_person.'),
    sa.CheckConstraint("(type <> ALL (ARRAY['human'::text, 'break_glass'::text])) OR email IS NOT NULL", name='principals_human_has_email'),
    sa.CheckConstraint("(type <> ALL (ARRAY['service_account'::text, 'autopilot'::text])) OR client_id IS NOT NULL AND owner_principal_id IS NOT NULL", name='principals_machine_has_client'),
    sa.CheckConstraint("(type <> ALL (ARRAY['service_account'::text, 'autopilot'::text])) OR person_id IS NULL", name='principals_machine_has_no_person'),
    sa.CheckConstraint("(type = ANY (ARRAY['human'::text, 'break_glass'::text])) AND status <> 'revoked'::text OR (type = ANY (ARRAY['service_account'::text, 'autopilot'::text])) AND status <> 'deprovisioned'::text", name='principals_status_matches_type'),
    sa.CheckConstraint("status = ANY (ARRAY['active'::text, 'suspended'::text, 'deprovisioned'::text, 'revoked'::text])", name='platform_principals_status_check'),
    sa.CheckConstraint("type = ANY (ARRAY['human'::text, 'break_glass'::text, 'service_account'::text, 'autopilot'::text])", name='platform_principals_type_check'),
    sa.CheckConstraint('NOT is_synthetic OR NOT loginable AND derived_from_cross_org_grant_id IS NOT NULL', name='principals_synthetic_is_not_loginable'),
    sa.ForeignKeyConstraint(['org_id', 'identity_provider_id'], ['platform_identity_providers.org_id', 'platform_identity_providers.id'], name='platform_principals_org_id_identity_provider_id_fkey'),
    sa.ForeignKeyConstraint(['org_id', 'owner_principal_id'], ['platform_principals.org_id', 'platform_principals.id'], name='platform_principals_org_id_owner_principal_id_fkey'),
    sa.ForeignKeyConstraint(['org_id', 'workspace_id'], ['platform_org_units.org_id', 'platform_org_units.id'], name='platform_principals_org_id_workspace_id_fkey'),
    sa.ForeignKeyConstraint(['person_id'], ['platform_persons.id'], name='platform_principals_person_id_fkey'),
    sa.PrimaryKeyConstraint('id', name='platform_principals_pkey'),
    sa.UniqueConstraint('org_id', 'client_id', name='platform_principals_org_id_client_id_key', postgresql_include=[], postgresql_nulls_not_distinct=False),
    sa.UniqueConstraint('org_id', 'email', name='platform_principals_org_id_email_key', postgresql_include=[], postgresql_nulls_not_distinct=False),
    sa.UniqueConstraint('org_id', 'external_idp_subject', name='platform_principals_org_id_external_idp_subject_key', postgresql_include=[], postgresql_nulls_not_distinct=False),
    sa.UniqueConstraint('org_id', 'id', 'type', name='platform_principals_org_id_id_type_key', postgresql_include=[], postgresql_nulls_not_distinct=False),
    sa.UniqueConstraint('org_id', 'id', name='platform_principals_org_id_id_key', postgresql_include=[], postgresql_nulls_not_distinct=False),
    sa.UniqueConstraint('org_id', 'type', 'name', name='platform_principals_org_id_type_name_key', postgresql_include=[], postgresql_nulls_not_distinct=False)
    )
    op.create_table('platform_publishers',
    sa.Column('id', sa.UUID(), server_default=sa.text('gen_random_uuid()'), autoincrement=False, nullable=False),
    sa.Column('org_id', sa.UUID(), autoincrement=False, nullable=False),
    sa.Column('verified', sa.BOOLEAN(), server_default=sa.text('false'), autoincrement=False, nullable=False),
    sa.Column('verification_evidence', postgresql.JSONB(astext_type=sa.Text()), autoincrement=False, nullable=True),
    sa.Column('signing_key_ref', sa.TEXT(), autoincrement=False, nullable=True),
    sa.Column('tier', sa.TEXT(), autoincrement=False, nullable=True),
    sa.Column('suspended_at', postgresql.TIMESTAMP(timezone=True), autoincrement=False, nullable=True),
    sa.ForeignKeyConstraint(['org_id'], ['platform_organizations.id'], name='platform_publishers_org_id_fkey'),
    sa.PrimaryKeyConstraint('id', name='platform_publishers_pkey'),
    sa.UniqueConstraint('org_id', name='platform_publishers_org_id_key', postgresql_include=[], postgresql_nulls_not_distinct=False)
    )
    op.create_table('platform_role_actions',
    sa.Column('role_id', sa.UUID(), autoincrement=False, nullable=False),
    sa.Column('action_key', sa.TEXT(), autoincrement=False, nullable=False),
    sa.Column('conditions', postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'{}'::jsonb"), autoincrement=False, nullable=False),
    sa.ForeignKeyConstraint(['action_key'], ['platform_action_catalogue.key'], name='platform_role_actions_action_key_fkey'),
    sa.ForeignKeyConstraint(['role_id'], ['platform_roles.id'], name='platform_role_actions_role_id_fkey', ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('role_id', 'action_key', name='platform_role_actions_pkey'),
    comment='Purely additive. There are no deny rows anywhere in this model: decide() is the union of allows across applicable bindings, and a narrower binding never overrides a broader one.'
    )
    op.create_table('platform_role_bindings',
    sa.Column('id', sa.UUID(), server_default=sa.text('gen_random_uuid()'), autoincrement=False, nullable=False),
    sa.Column('org_id', sa.UUID(), server_default=sa.text('app_current_org()'), autoincrement=False, nullable=False),
    sa.Column('kind', sa.TEXT(), server_default=sa.text("'binding'::text"), autoincrement=False, nullable=False),
    sa.Column('subject_type', sa.TEXT(), server_default=sa.text("'user'::text"), autoincrement=False, nullable=False),
    sa.Column('subject_id', sa.UUID(), autoincrement=False, nullable=False),
    sa.Column('counterparty_id', sa.UUID(), autoincrement=False, nullable=True),
    sa.Column('role_id', sa.UUID(), autoincrement=False, nullable=True),
    sa.Column('scope_type', postgresql.DOMAIN('scope_type_t', TEXT()), autoincrement=False, nullable=True),
    sa.Column('scope_id', sa.UUID(), autoincrement=False, nullable=True),
    sa.Column('scope_path', LTREE(), autoincrement=False, nullable=True),
    sa.Column('valid_from', postgresql.TIMESTAMP(timezone=True), server_default=sa.text('now()'), autoincrement=False, nullable=False),
    sa.Column('valid_to', postgresql.TIMESTAMP(timezone=True), autoincrement=False, nullable=True),
    sa.Column('granted_by', sa.UUID(), autoincrement=False, nullable=True),
    sa.Column('grant_reason', sa.TEXT(), autoincrement=False, nullable=True),
    sa.Column('source', sa.TEXT(), server_default=sa.text("'manual'::text"), autoincrement=False, nullable=False),
    sa.Column('approval_request_id', sa.UUID(), autoincrement=False, nullable=True),
    sa.Column('revoked_at', postgresql.TIMESTAMP(timezone=True), autoincrement=False, nullable=True),
    sa.Column('revoked_by', sa.UUID(), autoincrement=False, nullable=True),
    sa.Column('attested_at', postgresql.TIMESTAMP(timezone=True), autoincrement=False, nullable=True),
    sa.Column('elevation_kind', sa.TEXT(), autoincrement=False, nullable=True, comment='Elevation records (kind=\'elevation\'). NOTE Doc 01 Â§3.3: the \'administration <> visibility\' floor was REMOVED -- Super Admin now has standing, ledgered content read, so self_grant is no longer required for reads. break_glass remains for gate bypass. These two kinds are the ONLY paths from "admin" to "reads business content". Super Admin bypasses the self_grant ceremony unless the org runs in regulated_mode. Break-glass is never held by a delegate or temporary stand-in.'),
    sa.Column('action_key', sa.TEXT(), autoincrement=False, nullable=True),
    sa.Column('resource_type', sa.TEXT(), autoincrement=False, nullable=True),
    sa.Column('resource_id', sa.UUID(), autoincrement=False, nullable=True),
    sa.Column('justification', sa.TEXT(), autoincrement=False, nullable=True),
    sa.Column('closed_at', postgresql.TIMESTAMP(timezone=True), autoincrement=False, nullable=True),
    sa.Column('post_hoc_review_id', sa.UUID(), autoincrement=False, nullable=True),
    sa.Column('ledger_entry_id', sa.UUID(), autoincrement=False, nullable=True),
    sa.Column('sys_period', postgresql.TSTZRANGE(), server_default=sa.text('tstzrange(now(), NULL::timestamp with time zone)'), autoincrement=False, nullable=False),
    sa.Column('data_class', postgresql.DOMAIN('data_class_t', TEXT()), server_default=sa.text("'operational_metadata'::text"), autoincrement=False, nullable=False),
    sa.Column('created_at', postgresql.TIMESTAMP(timezone=True), server_default=sa.text('now()'), autoincrement=False, nullable=False),
    sa.Column('updated_at', postgresql.TIMESTAMP(timezone=True), autoincrement=False, nullable=True),
    sa.CheckConstraint("elevation_kind = ANY (ARRAY['self_grant'::text, 'break_glass'::text])", name='platform_role_bindings_elevation_kind_check'),
    sa.CheckConstraint("kind <> 'binding'::text OR role_id IS NOT NULL AND granted_by IS NOT NULL", name='rb_binding_has_role_and_grantor'),
    sa.CheckConstraint("kind <> 'elevation'::text OR elevation_kind <> 'break_glass'::text OR action_key IS NOT NULL AND post_hoc_review_id IS NOT NULL", name='rb_break_glass_is_reviewed'),
    sa.CheckConstraint("kind <> 'elevation'::text OR elevation_kind IS NOT NULL AND justification IS NOT NULL AND ledger_entry_id IS NOT NULL", name='rb_elevation_is_justified_and_ledgered'),
    sa.CheckConstraint("kind = 'binding'::text OR counterparty_id IS NOT NULL", name='rb_non_binding_has_counterparty'),
    sa.CheckConstraint("kind = 'binding'::text OR role_id IS NULL", name='rb_non_binding_has_no_role'),
    sa.CheckConstraint("kind = 'binding'::text OR valid_to IS NOT NULL", name='rb_non_binding_expires'),
    sa.CheckConstraint("kind = 'elevation'::text OR elevation_kind IS NULL AND action_key IS NULL AND justification IS NULL AND ledger_entry_id IS NULL AND closed_at IS NULL AND post_hoc_review_id IS NULL", name='rb_non_elevation_is_clean'),
    sa.CheckConstraint("kind = 'elevation'::text OR scope_type IS NOT NULL AND scope_path IS NOT NULL", name='rb_scoped_kinds_have_a_path'),
    sa.CheckConstraint("kind = 'elevation'::text OR scope_type::text = 'org'::text OR scope_id IS NOT NULL", name='rb_scoped_kinds_name_a_scope'),
    sa.CheckConstraint("kind = ANY (ARRAY['binding'::text, 'delegation'::text, 'elevation'::text])", name='platform_role_bindings_kind_check'),
    sa.CheckConstraint("source = ANY (ARRAY['manual'::text, 'scim'::text, 'temporary'::text, 'recert'::text, 'break_glass'::text])", name='platform_role_bindings_source_check'),
    sa.CheckConstraint("subject_type = ANY (ARRAY['user'::text, 'service_account'::text])", name='platform_role_bindings_subject_type_check'),
    sa.CheckConstraint('counterparty_id IS NULL OR counterparty_id <> subject_id', name='rb_counterparty_is_not_subject'),
    sa.CheckConstraint('valid_to IS NULL OR valid_to > valid_from', name='platform_role_bindings_check'),
    sa.ForeignKeyConstraint(['action_key'], ['platform_action_catalogue.key'], name='platform_role_bindings_action_key_fkey'),
    sa.ForeignKeyConstraint(['role_id'], ['platform_roles.id'], name='platform_role_bindings_role_id_fkey'),
    sa.PrimaryKeyConstraint('id', name='platform_role_bindings_pkey'),
    sa.UniqueConstraint('org_id', 'id', 'kind', name='platform_role_bindings_org_id_id_kind_key', postgresql_include=[], postgresql_nulls_not_distinct=False),
    sa.UniqueConstraint('org_id', 'id', name='platform_role_bindings_org_id_id_key', postgresql_include=[], postgresql_nulls_not_distinct=False),
    comment='Purely additive -- no deny bindings. Self-elevation is structurally impossible: granted_by must hold the grant capability at a PARENT scope (trigger). Last-admin removal is blocked by trigger. Revocation is immediate with session invalidation.'
    )
    op.create_table('platform_versions',
    sa.Column('id', sa.UUID(), server_default=sa.text('gen_random_uuid()'), autoincrement=False, nullable=False),
    sa.Column('version', sa.TEXT(), autoincrement=False, nullable=False),
    sa.Column('major', sa.INTEGER(), autoincrement=False, nullable=False),
    sa.Column('minor', sa.INTEGER(), autoincrement=False, nullable=False),
    sa.Column('patch', sa.INTEGER(), autoincrement=False, nullable=False),
    sa.Column('release_notes', sa.TEXT(), autoincrement=False, nullable=True),
    sa.Column('artifact_digest', sa.TEXT(), autoincrement=False, nullable=False),
    sa.Column('published_at', postgresql.TIMESTAMP(timezone=True), server_default=sa.text('now()'), autoincrement=False, nullable=False),
    sa.Column('published_by', sa.UUID(), autoincrement=False, nullable=False),
    sa.Column('approved_by', sa.UUID(), autoincrement=False, nullable=False),
    sa.Column('superseded_at', postgresql.TIMESTAMP(timezone=True), autoincrement=False, nullable=True),
    sa.Column('migrations', postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'[]'::jsonb"), autoincrement=False, nullable=False, comment='Absorbed schema_migrations (decision 009). A checksum mismatch against the shipped migration set is a HARD STARTUP FAILURE, never a warning: a deployment running a migration someone edited in place is not a deployment anyone can reason about.'),
    sa.CheckConstraint('published_by <> approved_by', name='platform_versions_check'),
    sa.ForeignKeyConstraint(['approved_by'], ['platform_operators.id'], name='platform_versions_approved_by_fkey'),
    sa.ForeignKeyConstraint(['published_by'], ['platform_operators.id'], name='platform_versions_published_by_fkey'),
    sa.PrimaryKeyConstraint('id', name='platform_versions_pkey'),
    sa.UniqueConstraint('major', 'minor', 'patch', name='platform_versions_major_minor_patch_key', postgresql_include=[], postgresql_nulls_not_distinct=False),
    sa.UniqueConstraint('version', name='platform_versions_version_key', postgresql_include=[], postgresql_nulls_not_distinct=False),
    comment='One active release at a time; publishing closes its predecessor, so "what was running on 12 March" is a query. The version string is readable by everyone -- support starts with it. History and the publish action are Root-only.'
    )
    op.create_table('platform_notifications',
    sa.Column('id', sa.BIGINT(), server_default=sa.text("nextval('platform_notifications_id_seq'::regclass)"), autoincrement=True, nullable=False),
    sa.Column('org_id', sa.UUID(), server_default=sa.text('app_current_org()'), autoincrement=False, nullable=False),
    sa.Column('recipient_id', sa.UUID(), autoincrement=False, nullable=False),
    sa.Column('kind', sa.TEXT(), autoincrement=False, nullable=False),
    sa.Column('subject', sa.TEXT(), autoincrement=False, nullable=False),
    sa.Column('body', sa.TEXT(), autoincrement=False, nullable=True),
    sa.Column('target_type', sa.TEXT(), autoincrement=False, nullable=True),
    sa.Column('target_id', sa.UUID(), autoincrement=False, nullable=True),
    sa.Column('read_at', postgresql.TIMESTAMP(timezone=True), autoincrement=False, nullable=True),
    sa.Column('expires_at', postgresql.TIMESTAMP(timezone=True), server_default=sa.text("(now() + '90 days'::interval)"), autoincrement=False, nullable=False),
    sa.Column('data_class', postgresql.DOMAIN('data_class_t', TEXT()), server_default=sa.text("'operational_metadata'::text"), autoincrement=False, nullable=False),
    sa.Column('created_at', postgresql.TIMESTAMP(timezone=True), server_default=sa.text('now()'), autoincrement=False, nullable=False),
    sa.CheckConstraint("kind = ANY (ARRAY['approval_requested'::text, 'approval_resolved'::text, 'approval_escalated'::text, 'binding_granted'::text, 'binding_revoked'::text, 'secret_rotated'::text, 'recertification_due'::text, 'entitlement_changed'::text, 'job_failed'::text])", name='platform_notifications_kind_check'),
    sa.ForeignKeyConstraint(['org_id', 'recipient_id'], ['platform_principals.org_id', 'platform_principals.id'], name='platform_notifications_org_id_recipient_id_fkey'),
    sa.PrimaryKeyConstraint('id', name='platform_notifications_pkey'),
    sa.UniqueConstraint('org_id', 'id', name='platform_notifications_org_id_id_key', postgresql_include=[], postgresql_nulls_not_distinct=False),
    comment='Per-recipient inbox with read state and its own retention. target_type/target_id are deliberately not a foreign key: the target may be any of a dozen tables and may be deleted while the notification is still inside its retention window.'
    )
    op.create_table('platform_sessions',
    sa.Column('id', sa.UUID(), server_default=sa.text('gen_random_uuid()'), autoincrement=False, nullable=False),
    sa.Column('org_id', sa.UUID(), server_default=sa.text('app_current_org()'), autoincrement=False, nullable=False),
    sa.Column('user_id', sa.UUID(), autoincrement=False, nullable=False),
    sa.Column('audience', sa.TEXT(), autoincrement=False, nullable=True),
    sa.Column('issued_at', postgresql.TIMESTAMP(timezone=True), server_default=sa.text('now()'), autoincrement=False, nullable=False),
    sa.Column('expires_at', postgresql.TIMESTAMP(timezone=True), autoincrement=False, nullable=False),
    sa.Column('auth_time', postgresql.TIMESTAMP(timezone=True), autoincrement=False, nullable=False),
    sa.Column('amr', postgresql.ARRAY(sa.TEXT()), autoincrement=False, nullable=True),
    sa.Column('acr', sa.TEXT(), autoincrement=False, nullable=True),
    sa.Column('ip', postgresql.INET(), autoincrement=False, nullable=True),
    sa.Column('user_agent', sa.TEXT(), autoincrement=False, nullable=True),
    sa.Column('refresh_token_hash', sa.TEXT(), autoincrement=False, nullable=True),
    sa.Column('revoked_at', postgresql.TIMESTAMP(timezone=True), autoincrement=False, nullable=True),
    sa.Column('revoke_reason', sa.TEXT(), autoincrement=False, nullable=True),
    sa.Column('data_class', postgresql.DOMAIN('data_class_t', TEXT()), server_default=sa.text("'operational_metadata'::text"), autoincrement=False, nullable=False),
    sa.Column('created_at', postgresql.TIMESTAMP(timezone=True), server_default=sa.text('now()'), autoincrement=False, nullable=False),
    sa.ForeignKeyConstraint(['org_id', 'user_id'], ['platform_principals.org_id', 'platform_principals.id'], name='platform_sessions_org_id_user_id_fkey'),
    sa.PrimaryKeyConstraint('id', name='platform_sessions_pkey'),
    sa.UniqueConstraint('org_id', 'id', name='platform_sessions_org_id_id_key', postgresql_include=[], postgresql_nulls_not_distinct=False),
    comment='Redis mirrors hot state but Postgres is authoritative, because revocation must be immediate rather than effective-at-next-login.'
    )

    # ---- decision 009 R1 · THE FIVE OVERRIDE TABLES -----------------
    #
    # These are declared in SQL pack files 03 and 06 -- Helix's files --
    # and prefix_transform.py's file rule would have called them helix_*.
    # 009 R1 overrode that for the NAME: 'the file rule is a structural
    # approximation and is wrong for the catalogues... Ownership is not a
    # function of file layout.'
    #
    # The Alembic split did not apply the same override to the LINEAGE,
    # so three landed in the helix baseline and two in no baseline at
    # all. That left platform_connections unreachable by its own
    # consumer: the helix baseline's precondition 2 requires it, and
    # only the helix baseline created it -- it waited for itself.
    # platform_model_registry is what the control plane's catalogue
    # endpoint reads, so CATALOGUE_SOURCE=cp and Gate G5 were blocked on
    # the same mistake.
    #
    # Moved here 2026-08-07, which finishes applying 009 R1.
    op.create_table('platform_mcp_servers',
    sa.Column('id', sa.UUID(), server_default=sa.text('gen_random_uuid()'), autoincrement=False, nullable=False),
    sa.Column('org_id', sa.UUID(), server_default=sa.text('app_current_org()'), autoincrement=False, nullable=False),
    sa.Column('name', sa.TEXT(), autoincrement=False, nullable=False),
    sa.Column('url', sa.TEXT(), autoincrement=False, nullable=False),
    sa.Column('auth_kind', sa.TEXT(), autoincrement=False, nullable=True),
    sa.Column('auth_secret_id', sa.UUID(), autoincrement=False, nullable=True),
    sa.Column('tool_manifest', postgresql.JSONB(astext_type=sa.Text()), autoincrement=False, nullable=False),
    sa.Column('manifest_hash', sa.TEXT(), autoincrement=False, nullable=False),
    sa.Column('tool_count', sa.INTEGER(), autoincrement=False, nullable=True),
    sa.Column('classification', sa.TEXT(), autoincrement=False, nullable=True),
    sa.Column('status', sa.TEXT(), server_default=sa.text("'proposed'::text"), autoincrement=False, nullable=False),
    sa.Column('last_capability_review_at', postgresql.TIMESTAMP(timezone=True), autoincrement=False, nullable=True),
    sa.Column('approval_request_id', sa.UUID(), autoincrement=False, nullable=True),
    sa.Column('source_listing_install_id', sa.UUID(), autoincrement=False, nullable=True),
    sa.Column('data_class', postgresql.DOMAIN('data_class_t', TEXT()), server_default=sa.text("'operational_metadata'::text"), autoincrement=False, nullable=False),
    sa.Column('created_at', postgresql.TIMESTAMP(timezone=True), server_default=sa.text('now()'), autoincrement=False, nullable=False),
    sa.Column('updated_at', postgresql.TIMESTAMP(timezone=True), autoincrement=False, nullable=True),
    sa.CheckConstraint("classification = ANY (ARRAY['read_only'::text, 'read_write'::text])", name='platform_mcp_servers_classification_check'),
    sa.CheckConstraint("status = ANY (ARRAY['proposed'::text, 'approved'::text, 'active'::text, 'needs_reapproval'::text, 'disabled'::text])", name='platform_mcp_servers_status_check'),
    sa.PrimaryKeyConstraint('id', name='platform_mcp_servers_pkey'),
    sa.UniqueConstraint('org_id', 'id', name='platform_mcp_servers_org_id_id_key', postgresql_include=[], postgresql_nulls_not_distinct=False),
    sa.UniqueConstraint('org_id', 'name', name='platform_mcp_servers_org_id_name_key', postgresql_include=[], postgresql_nulls_not_distinct=False),
    sa.UniqueConstraint('org_id', 'url', name='platform_mcp_servers_org_id_url_key', postgresql_include=[], postgresql_nulls_not_distinct=False),
    comment="MANIFEST PINNING is the supply-chain control: if the server's tools change, manifest_hash no longer matches and the row drops to needs_reapproval AUTOMATICALLY.",
    postgresql_ignore_search_path=False
    )
    op.create_table('platform_model_registry',
    sa.Column('id', sa.UUID(), server_default=sa.text('gen_random_uuid()'), autoincrement=False, nullable=False),
    sa.Column('org_id', sa.UUID(), server_default=sa.text('app_current_org()'), autoincrement=False, nullable=False),
    sa.Column('provider', sa.TEXT(), autoincrement=False, nullable=False),
    sa.Column('display_name', sa.TEXT(), autoincrement=False, nullable=True),
    sa.Column('endpoint_url', sa.TEXT(), autoincrement=False, nullable=True),
    sa.Column('deployment_name', sa.TEXT(), autoincrement=False, nullable=True),
    sa.Column('model_family', sa.TEXT(), autoincrement=False, nullable=False),
    sa.Column('model_id', sa.TEXT(), autoincrement=False, nullable=False),
    sa.Column('provider_snapshot_id', sa.TEXT(), autoincrement=False, nullable=False),
    sa.Column('credential_secret_id', sa.UUID(), autoincrement=False, nullable=True),
    sa.Column('credential_mode', sa.TEXT(), autoincrement=False, nullable=True),
    sa.Column('region', sa.TEXT(), autoincrement=False, nullable=False),
    sa.Column('data_retention_class', sa.TEXT(), autoincrement=False, nullable=False),
    sa.Column('retention_terms', postgresql.JSONB(astext_type=sa.Text()), autoincrement=False, nullable=True),
    sa.Column('capabilities', postgresql.JSONB(astext_type=sa.Text()), autoincrement=False, nullable=False),
    sa.Column('workspace_allowlist', postgresql.ARRAY(sa.UUID()), autoincrement=False, nullable=True),
    sa.Column('rpm_limit', sa.INTEGER(), autoincrement=False, nullable=True),
    sa.Column('tpm_limit', sa.INTEGER(), autoincrement=False, nullable=True),
    sa.Column('gateway_agent_id', sa.UUID(), autoincrement=False, nullable=True),
    sa.Column('status', sa.TEXT(), server_default=sa.text("'proposed'::text"), autoincrement=False, nullable=False),
    sa.Column('approval_request_id', sa.UUID(), autoincrement=False, nullable=True),
    sa.Column('decommission_blocked_until', postgresql.TIMESTAMP(timezone=True), autoincrement=False, nullable=True),
    sa.Column('data_class', postgresql.DOMAIN('data_class_t', TEXT()), server_default=sa.text("'operational_metadata'::text"), autoincrement=False, nullable=False),
    sa.Column('created_at', postgresql.TIMESTAMP(timezone=True), server_default=sa.text('now()'), autoincrement=False, nullable=False),
    sa.Column('updated_at', postgresql.TIMESTAMP(timezone=True), autoincrement=False, nullable=True),
    sa.CheckConstraint("credential_mode = ANY (ARRAY['byo'::text, 'platform_pooled'::text])", name='platform_model_registry_credential_mode_check'),
    sa.CheckConstraint("data_retention_class = ANY (ARRAY['zero_retention'::text, 'no_training'::text, 'standard'::text])", name='platform_model_registry_data_retention_class_check'),
    sa.CheckConstraint("provider = ANY (ARRAY['openai'::text, 'azure_openai'::text, 'anthropic'::text, 'vertex'::text, 'bedrock'::text, 'mistral'::text, 'self_hosted'::text])", name='platform_model_registry_provider_check'),
    sa.CheckConstraint("status <> 'active'::text OR data_retention_class <> 'standard'::text OR (capabilities ->> 'content_prohibited'::text) = 'true'::text", name='platform_model_registry_check'),
    sa.CheckConstraint("status = ANY (ARRAY['proposed'::text, 'approved'::text, 'active'::text, 'deprecated'::text, 'decommissioned'::text])", name='platform_model_registry_status_check'),
    sa.PrimaryKeyConstraint('id', name='platform_model_registry_pkey'),
    sa.UniqueConstraint('org_id', 'id', name='platform_model_registry_org_id_id_key', postgresql_include=[], postgresql_nulls_not_distinct=False),
    sa.UniqueConstraint('org_id', 'provider', 'model_id', 'provider_snapshot_id', 'region', name='platform_model_registry_org_id_provider_model_id_provider_s_key', postgresql_include=[], postgresql_nulls_not_distinct=False),
    comment='Only registry-approved models may touch tenant data. The router HARD-FAILS an out-of-region call -- there is no silent fallback. Activation is approval-gated, giving risk teams a veto point; registering a new provider is a Super-Admin vendor & data-exposure decision, while adding another SKU under an already-cleared provider is lightweight. Decommission is REFUSED while any instance_version inside its sunset window still references the entry, otherwise rollback fails at the moment it is most needed.',
    postgresql_ignore_search_path=False
    )
    


# --- functions the triggers below call ---
# Reflection carries a trigger DEFINITION but not the FUNCTION it executes, so
# a generated migration creates triggers that reference nothing. Extracted with
# pg_get_functiondef and applied BEFORE the triggers.
FUNCTIONS = [
    'CREATE OR REPLACE FUNCTION public.app_canonical_json(j jsonb)\n RETURNS text\n LANGUAGE sql\n IMMUTABLE PARALLEL SAFE\nAS $function$\r\n  SELECT jsonb_pretty(j)  -- jsonb already stores keys sorted & deduped\r\n$function$\n',
    "CREATE OR REPLACE FUNCTION public.app_digest_json(j jsonb)\n RETURNS bytea\n LANGUAGE sql\n IMMUTABLE PARALLEL SAFE\nAS $function$\r\n  SELECT digest(app_canonical_json(j), 'sha256')\r\n$function$\n",
    "CREATE OR REPLACE FUNCTION public.app_is_product_relname(p_relname text)\n RETURNS boolean\n LANGUAGE sql\n IMMUTABLE PARALLEL SAFE\nAS $function$\r\n  SELECT p_relname LIKE 'platform\\_%' OR p_relname LIKE 'helix\\_%'\r\n$function$\n",
    "CREATE OR REPLACE FUNCTION public.platform_upsert_person(p_subject text, p_display_name text DEFAULT NULL::text, p_contact_email citext DEFAULT NULL::citext)\n RETURNS uuid\n LANGUAGE plpgsql\n SECURITY DEFINER\n SET search_path TO 'pg_catalog', 'public'\nAS $function$\r\nDECLARE v_id uuid;\r\nBEGIN\r\n  IF p_subject IS NULL OR length(trim(p_subject)) = 0 THEN\r\n    RAISE EXCEPTION 'primary_idp_subject is required'\r\n      USING ERRCODE = '22023';\r\n  END IF;\r\n\r\n  SELECT id INTO v_id FROM platform_persons WHERE primary_idp_subject = p_subject;\r\n  IF v_id IS NOT NULL THEN\r\n    UPDATE platform_persons\r\n       SET display_name  = COALESCE(p_display_name, display_name),\r\n           contact_email = COALESCE(p_contact_email, contact_email),\r\n           updated_at    = now()\r\n     WHERE id = v_id;\r\n    RETURN v_id;\r\n  END IF;\r\n\r\n  INSERT INTO platform_persons (primary_idp_subject, display_name, contact_email)\r\n  VALUES (p_subject, p_display_name, p_contact_email)\r\n  RETURNING id INTO v_id;\r\n  RETURN v_id;\r\nEND $function$\n",
    "CREATE OR REPLACE FUNCTION public.trg_role_binding_history()\n RETURNS trigger\n LANGUAGE plpgsql\nAS $function$\r\nBEGIN\r\n  -- EVERY operation appends. Nothing is ever rewritten, including the row a\r\n  -- classical bitemporal shadow would close out -- see the sys_to comment on\r\n  -- the table. A DELETE therefore records a row of its own rather than\r\n  -- closing the previous one; the earlier version inserted nothing on DELETE\r\n  -- and relied entirely on the close, so a deleted binding would have left NO\r\n  -- trace at all once the close became impossible.\r\n  IF TG_OP = 'DELETE' THEN\r\n    INSERT INTO platform_role_binding_history (org_id, binding_id, op, row_snapshot, sys_from, actor_id)\r\n      VALUES (OLD.org_id, OLD.id, 'delete', to_jsonb(OLD), now(), app_current_actor());\r\n    RETURN OLD;\r\n  END IF;\r\n  INSERT INTO platform_role_binding_history (org_id, binding_id, op, row_snapshot, sys_from, actor_id)\r\n    VALUES (NEW.org_id, NEW.id, lower(TG_OP), to_jsonb(NEW), now(), app_current_actor());\r\n  RETURN NEW;\r\nEND $function$\n",
]


# --- seed rows ---
# REFLECTION CAPTURES STRUCTURE, NOT DATA, and that gap is not cosmetic
# here. platform_global_control_plane_allowlist names the tables that are
# GLOBAL BY DESIGN -- the job queue, the deletion certificates, the KMS
# destruction record. The tenancy check reads it to tell 'deliberately
# cross-org' from 'missing its policy'.
#
# Without these rows every one of those 11 tables reads as a tenancy
# failure. The assertion at the end of upgrade() caught exactly that: it
# reported 9 unprotected tables that were in fact allowlisted, because the
# allowlist was empty.
# The allowlist rows live in 00_conventions.sql, NOT 02c_seed.sql. Missing
# them left the allowlist empty, and the tenancy assertion then reported the
# 9 deliberately-global tables as unprotected -- the guard was right, the
# data was absent.
ALLOWLIST_SQL = "INSERT INTO platform_global_control_plane_allowlist VALUES\n  ('platform_publishers',            'marketplace identity is cross-org by nature'),\n  ('platform_org_quotas',            'the weighted fair scheduler must compare orgs'),\n  ('platform_org_kms_keys',          'the destruction record must survive the tenant data');"

SEED_SQL = '-- =====================================================================\n-- FILE 02c · THE SEED BUNDLE  —  GENERATED, DO NOT EDIT BY HAND\n--\n--   regenerate:  python scripts/gen_seed.py\n--   check drift: python scripts/gen_seed.py --check\n--\n-- new_clarifications.md §6.8, verified: the entire 5,383-line pack\n-- contains exactly ONE `INSERT INTO`. roles, action_catalogue,\n-- role_actions and platform_policy_floors were all empty --\n--\n--   "platform_policy_floors -- the table this ruling relies on to\n--    enforce maker != checker after removing the closed CHECK -- is\n--    empty, so the floors it is supposed to guarantee are currently\n--    guaranteed by nothing."\n--\n-- Decision 010 removed that closed CHECK. This file is the other half\n-- of the bargain.\n-- =====================================================================\n-- search_path removed by Phase 7.4: prefixed tables live in public.\n-- ---------------------------------------------------------------------\n-- 2c.1 · The action catalogue, namespaced per §6.6.1 row 22.\n--\n-- AgentCore\'s 41 keys are TRANSCRIBED from\n--   alembic/versions/n2o3p4q5r6s7_seed_default_role_permissions_from_excel_matrix.py\n-- and are not a design decision. Helix\'s are the actions its own schema\n-- already names -- the approval_policies floor trigger references five of\n-- them by literal.\n-- ---------------------------------------------------------------------\nINSERT INTO platform_action_catalogue (key, plane, description, risk_class, requires_mfa_freshness) VALUES\n  (\'agentcore.add_connector\', \'agentcore\', \'add connector\', \'low\', false),\n  (\'agentcore.add_guardrails\', \'agentcore\', \'add guardrails\', \'low\', false),\n  (\'agentcore.add_new_knowledge\', \'agentcore\', \'add new knowledge\', \'low\', false),\n  (\'agentcore.add_new_mcp\', \'agentcore\', \'add new mcp\', \'low\', false),\n  (\'agentcore.add_new_model\', \'agentcore\', \'add new model\', \'low\', false),\n  (\'agentcore.connectore_page\', \'agentcore\', \'connectore page\', \'low\', false),\n  (\'agentcore.copy_agents\', \'agentcore\', \'copy agents\', \'low\', false),\n  (\'agentcore.delete_model_registry\', \'agentcore\', \'delete model registry\', \'low\', false),\n  (\'agentcore.edit_model_registry\', \'agentcore\', \'edit model registry\', \'low\', false),\n  (\'agentcore.edit_platform_configs\', \'agentcore\', \'edit platform configs\', \'low\', false),\n  (\'agentcore.enable_disable_agent\', \'agentcore\', \'enable disable agent\', \'low\', false),\n  (\'agentcore.interact_agents\', \'agentcore\', \'interact agents\', \'low\', false),\n  (\'agentcore.prod_publish_approval_not_required\', \'agentcore\', \'prod publish approval not required\', \'low\', false),\n  (\'agentcore.prod_publish_approval_required\', \'agentcore\', \'prod publish approval required\', \'low\', false),\n  (\'agentcore.request_new_mcp\', \'agentcore\', \'request new mcp\', \'low\', false),\n  (\'agentcore.request_new_model\', \'agentcore\', \'request new model\', \'low\', false),\n  (\'agentcore.retire_guardrails\', \'agentcore\', \'retire guardrails\', \'low\', false),\n  (\'agentcore.retire_mcp\', \'agentcore\', \'retire mcp\', \'low\', false),\n  (\'agentcore.retire_model\', \'agentcore\', \'retire model\', \'low\', false),\n  (\'agentcore.share_agent\', \'agentcore\', \'share agent\', \'low\', false),\n  (\'agentcore.start_stop_agent\', \'agentcore\', \'start stop agent\', \'low\', false),\n  (\'agentcore.view_access_control_page\', \'agentcore\', \'view access control page\', \'low\', false),\n  (\'agentcore.view_admin_page\', \'agentcore\', \'view admin page\', \'low\', false),\n  (\'agentcore.view_agent\', \'agentcore\', \'view agent\', \'low\', false),\n  (\'agentcore.view_approval_page\', \'agentcore\', \'view approval page\', \'low\', false),\n  (\'agentcore.view_control_panel\', \'agentcore\', \'view control panel\', \'low\', false),\n  (\'agentcore.view_dashboard\', \'agentcore\', \'view dashboard\', \'low\', false),\n  (\'agentcore.view_evaluation_page\', \'agentcore\', \'view evaluation page\', \'low\', false),\n  (\'agentcore.view_guardrail_page\', \'agentcore\', \'view guardrail page\', \'low\', false),\n  (\'agentcore.view_knowledge_base\', \'agentcore\', \'view knowledge base\', \'low\', false),\n  (\'agentcore.view_mcp\', \'agentcore\', \'view mcp\', \'low\', false),\n  (\'agentcore.view_mcp_page\', \'agentcore\', \'view mcp page\', \'low\', false),\n  (\'agentcore.view_model\', \'agentcore\', \'view model\', \'low\', false),\n  (\'agentcore.view_models\', \'agentcore\', \'view models\', \'low\', false),\n  (\'agentcore.view_observability_page\', \'agentcore\', \'view observability page\', \'low\', false),\n  (\'agentcore.view_only_agent\', \'agentcore\', \'view only agent\', \'low\', false),\n  (\'agentcore.view_orchastration_page\', \'agentcore\', \'view orchastration page\', \'low\', false),\n  (\'agentcore.view_platform_configs\', \'agentcore\', \'view platform configs\', \'low\', false),\n  (\'agentcore.view_projects_page\', \'agentcore\', \'view projects page\', \'low\', false),\n  (\'agentcore.view_published_agents\', \'agentcore\', \'view published agents\', \'low\', false),\n  (\'agentcore.view_vectordb_page\', \'agentcore\', \'view vectordb page\', \'low\', false),\n  (\'helix.product.promote.test\', \'helix\', \'Promote a context product to Test\', \'high\', true),\n  (\'helix.product.promote.prod\', \'helix\', \'Promote a context product to Prod\', \'dual_control\', true),\n  (\'helix.product.publish\', \'helix\', \'Publish a context product\', \'dual_control\', true),\n  (\'helix.product.share\', \'helix\', \'Share a product inside the org\', \'medium\', false),\n  (\'helix.product.share.external\', \'helix\', \'Share a product across orgs\', \'dual_control\', true),\n  (\'helix.connection.create\', \'helix\', \'Register a data-source connection\', \'high\', true),\n  (\'helix.role.grant\', \'helix\', \'Grant a role binding\', \'high\', true),\n  (\'helix.secret.reveal\', \'helix\', \'Reveal secret material\', \'dual_control\', true),\n  (\'helix.breakglass.invoke\', \'helix\', \'Invoke break-glass access\', \'dual_control\', true),\n  (\'helix.access.recertify\', \'helix\', \'Open a recertification campaign\', \'medium\', false),\n  (\'helix.ledger.read\', \'helix\', \'Read the decision ledger\', \'medium\', false)\nON CONFLICT (key) DO NOTHING;\n\n-- ---------------------------------------------------------------------\n-- 2c.2 · Roles — two vocabularies, UNIQUE (app, key). Decision 010.\n--\n-- AgentCore\'s six keep their keys AND their display labels. A user who\n-- has read "Department Admin" for the life of the product still reads it.\n-- ---------------------------------------------------------------------\nINSERT INTO platform_roles (app, key, display_name, min_scope_type, can_approve, is_read_only) VALUES\n  (\'agentcore\', \'root\', \'Root\', NULL, true, false),\n  (\'agentcore\', \'super_admin\', \'Super Admin\', NULL, true, false),\n  (\'agentcore\', \'department_admin\', \'Department Admin\', NULL, true, false),\n  (\'agentcore\', \'developer\', \'Developer\', NULL, false, false),\n  (\'agentcore\', \'business_user\', \'Business User\', NULL, false, false),\n  (\'agentcore\', \'consumer\', \'Consumer\', NULL, false, true),\n  (\'helix\', \'super_admin\', \'Super Admin\', \'org\', true, false),\n  (\'helix\', \'workspace_admin\', \'Department Admin\', \'workspace\', true, false),\n  (\'helix\', \'creator\', \'Developer\', \'workspace\', false, false),\n  (\'helix\', \'reviewer\', \'Reviewer\', \'workspace\', true, false),\n  (\'helix\', \'consumer\', \'Consumer\', \'product\', false, true)\nON CONFLICT (app, key) DO NOTHING;\n\n-- ---------------------------------------------------------------------\n-- 2c.3 · The (role, action) matrix — 186 pairs.\n--\n-- AgentCore: root=41, super_admin=35, department_admin=35, developer=22, business_user=22, consumer=6\n--   verified: developer and business_user are BYTE-IDENTICAL, which is\n--   why 07 §7.3 blocks renaming them to two Helix roles with different\n--   authority — it would ship a distinction the backend does not enforce.\n--\n-- Helix: PROVISIONAL, pending D21. Deliberately conservative — a role\n--   gets an action only where the SDD\'s own job description says so.\n--   Under-granting is a support ticket; over-granting is an incident.\n-- ---------------------------------------------------------------------\nINSERT INTO platform_role_actions (role_id, action_key)\nSELECT r.id, v.action_key FROM (VALUES\n  (\'agentcore\', \'root\', \'agentcore.view_dashboard\'),\n  (\'agentcore\', \'root\', \'agentcore.view_projects_page\'),\n  (\'agentcore\', \'root\', \'agentcore.prod_publish_approval_required\'),\n  (\'agentcore\', \'root\', \'agentcore.prod_publish_approval_not_required\'),\n  (\'agentcore\', \'root\', \'agentcore.view_approval_page\'),\n  (\'agentcore\', \'root\', \'agentcore.view_agent\'),\n  (\'agentcore\', \'root\', \'agentcore.view_model\'),\n  (\'agentcore\', \'root\', \'agentcore.view_mcp\'),\n  (\'agentcore\', \'root\', \'agentcore.view_published_agents\'),\n  (\'agentcore\', \'root\', \'agentcore.copy_agents\'),\n  (\'agentcore\', \'root\', \'agentcore.view_only_agent\'),\n  (\'agentcore\', \'root\', \'agentcore.view_models\'),\n  (\'agentcore\', \'root\', \'agentcore.add_new_model\'),\n  (\'agentcore\', \'root\', \'agentcore.request_new_model\'),\n  (\'agentcore\', \'root\', \'agentcore.retire_model\'),\n  (\'agentcore\', \'root\', \'agentcore.edit_model_registry\'),\n  (\'agentcore\', \'root\', \'agentcore.delete_model_registry\'),\n  (\'agentcore\', \'root\', \'agentcore.view_control_panel\'),\n  (\'agentcore\', \'root\', \'agentcore.share_agent\'),\n  (\'agentcore\', \'root\', \'agentcore.start_stop_agent\'),\n  (\'agentcore\', \'root\', \'agentcore.enable_disable_agent\'),\n  (\'agentcore\', \'root\', \'agentcore.view_orchastration_page\'),\n  (\'agentcore\', \'root\', \'agentcore.interact_agents\'),\n  (\'agentcore\', \'root\', \'agentcore.view_observability_page\'),\n  (\'agentcore\', \'root\', \'agentcore.view_evaluation_page\'),\n  (\'agentcore\', \'root\', \'agentcore.view_guardrail_page\'),\n  (\'agentcore\', \'root\', \'agentcore.add_guardrails\'),\n  (\'agentcore\', \'root\', \'agentcore.retire_guardrails\'),\n  (\'agentcore\', \'root\', \'agentcore.view_vectordb_page\'),\n  (\'agentcore\', \'root\', \'agentcore.view_mcp_page\'),\n  (\'agentcore\', \'root\', \'agentcore.add_new_mcp\'),\n  (\'agentcore\', \'root\', \'agentcore.retire_mcp\'),\n  (\'agentcore\', \'root\', \'agentcore.request_new_mcp\'),\n  (\'agentcore\', \'root\', \'agentcore.view_knowledge_base\'),\n  (\'agentcore\', \'root\', \'agentcore.add_new_knowledge\'),\n  (\'agentcore\', \'root\', \'agentcore.view_platform_configs\'),\n  (\'agentcore\', \'root\', \'agentcore.edit_platform_configs\'),\n  (\'agentcore\', \'root\', \'agentcore.view_admin_page\'),\n  (\'agentcore\', \'root\', \'agentcore.view_access_control_page\'),\n  (\'agentcore\', \'root\', \'agentcore.connectore_page\'),\n  (\'agentcore\', \'root\', \'agentcore.add_connector\'),\n  (\'agentcore\', \'super_admin\', \'agentcore.view_dashboard\'),\n  (\'agentcore\', \'super_admin\', \'agentcore.view_projects_page\'),\n  (\'agentcore\', \'super_admin\', \'agentcore.prod_publish_approval_not_required\'),\n  (\'agentcore\', \'super_admin\', \'agentcore.view_approval_page\'),\n  (\'agentcore\', \'super_admin\', \'agentcore.view_agent\'),\n  (\'agentcore\', \'super_admin\', \'agentcore.view_model\'),\n  (\'agentcore\', \'super_admin\', \'agentcore.view_mcp\'),\n  (\'agentcore\', \'super_admin\', \'agentcore.view_published_agents\'),\n  (\'agentcore\', \'super_admin\', \'agentcore.copy_agents\'),\n  (\'agentcore\', \'super_admin\', \'agentcore.view_only_agent\'),\n  (\'agentcore\', \'super_admin\', \'agentcore.view_models\'),\n  (\'agentcore\', \'super_admin\', \'agentcore.add_new_model\'),\n  (\'agentcore\', \'super_admin\', \'agentcore.retire_model\'),\n  (\'agentcore\', \'super_admin\', \'agentcore.edit_model_registry\'),\n  (\'agentcore\', \'super_admin\', \'agentcore.delete_model_registry\'),\n  (\'agentcore\', \'super_admin\', \'agentcore.view_control_panel\'),\n  (\'agentcore\', \'super_admin\', \'agentcore.share_agent\'),\n  (\'agentcore\', \'super_admin\', \'agentcore.start_stop_agent\'),\n  (\'agentcore\', \'super_admin\', \'agentcore.enable_disable_agent\'),\n  (\'agentcore\', \'super_admin\', \'agentcore.view_orchastration_page\'),\n  (\'agentcore\', \'super_admin\', \'agentcore.interact_agents\'),\n  (\'agentcore\', \'super_admin\', \'agentcore.view_observability_page\'),\n  (\'agentcore\', \'super_admin\', \'agentcore.view_evaluation_page\'),\n  (\'agentcore\', \'super_admin\', \'agentcore.view_guardrail_page\'),\n  (\'agentcore\', \'super_admin\', \'agentcore.add_guardrails\'),\n  (\'agentcore\', \'super_admin\', \'agentcore.retire_guardrails\'),\n  (\'agentcore\', \'super_admin\', \'agentcore.view_vectordb_page\'),\n  (\'agentcore\', \'super_admin\', \'agentcore.view_mcp_page\'),\n  (\'agentcore\', \'super_admin\', \'agentcore.add_new_mcp\'),\n  (\'agentcore\', \'super_admin\', \'agentcore.retire_mcp\'),\n  (\'agentcore\', \'super_admin\', \'agentcore.view_knowledge_base\'),\n  (\'agentcore\', \'super_admin\', \'agentcore.add_new_knowledge\'),\n  (\'agentcore\', \'super_admin\', \'agentcore.view_admin_page\'),\n  (\'agentcore\', \'super_admin\', \'agentcore.connectore_page\'),\n  (\'agentcore\', \'super_admin\', \'agentcore.add_connector\'),\n  (\'agentcore\', \'department_admin\', \'agentcore.view_dashboard\'),\n  (\'agentcore\', \'department_admin\', \'agentcore.view_projects_page\'),\n  (\'agentcore\', \'department_admin\', \'agentcore.prod_publish_approval_not_required\'),\n  (\'agentcore\', \'department_admin\', \'agentcore.view_approval_page\'),\n  (\'agentcore\', \'department_admin\', \'agentcore.view_agent\'),\n  (\'agentcore\', \'department_admin\', \'agentcore.view_model\'),\n  (\'agentcore\', \'department_admin\', \'agentcore.view_mcp\'),\n  (\'agentcore\', \'department_admin\', \'agentcore.view_published_agents\'),\n  (\'agentcore\', \'department_admin\', \'agentcore.copy_agents\'),\n  (\'agentcore\', \'department_admin\', \'agentcore.view_only_agent\'),\n  (\'agentcore\', \'department_admin\', \'agentcore.view_models\'),\n  (\'agentcore\', \'department_admin\', \'agentcore.add_new_model\'),\n  (\'agentcore\', \'department_admin\', \'agentcore.retire_model\'),\n  (\'agentcore\', \'department_admin\', \'agentcore.edit_model_registry\'),\n  (\'agentcore\', \'department_admin\', \'agentcore.delete_model_registry\'),\n  (\'agentcore\', \'department_admin\', \'agentcore.view_control_panel\'),\n  (\'agentcore\', \'department_admin\', \'agentcore.share_agent\'),\n  (\'agentcore\', \'department_admin\', \'agentcore.start_stop_agent\'),\n  (\'agentcore\', \'department_admin\', \'agentcore.enable_disable_agent\'),\n  (\'agentcore\', \'department_admin\', \'agentcore.view_orchastration_page\'),\n  (\'agentcore\', \'department_admin\', \'agentcore.interact_agents\'),\n  (\'agentcore\', \'department_admin\', \'agentcore.view_observability_page\'),\n  (\'agentcore\', \'department_admin\', \'agentcore.view_evaluation_page\'),\n  (\'agentcore\', \'department_admin\', \'agentcore.view_guardrail_page\'),\n  (\'agentcore\', \'department_admin\', \'agentcore.add_guardrails\'),\n  (\'agentcore\', \'department_admin\', \'agentcore.retire_guardrails\'),\n  (\'agentcore\', \'department_admin\', \'agentcore.view_vectordb_page\'),\n  (\'agentcore\', \'department_admin\', \'agentcore.view_mcp_page\'),\n  (\'agentcore\', \'department_admin\', \'agentcore.add_new_mcp\'),\n  (\'agentcore\', \'department_admin\', \'agentcore.retire_mcp\'),\n  (\'agentcore\', \'department_admin\', \'agentcore.view_knowledge_base\'),\n  (\'agentcore\', \'department_admin\', \'agentcore.add_new_knowledge\'),\n  (\'agentcore\', \'department_admin\', \'agentcore.view_admin_page\'),\n  (\'agentcore\', \'department_admin\', \'agentcore.connectore_page\'),\n  (\'agentcore\', \'department_admin\', \'agentcore.add_connector\'),\n  (\'agentcore\', \'developer\', \'agentcore.view_dashboard\'),\n  (\'agentcore\', \'developer\', \'agentcore.view_projects_page\'),\n  (\'agentcore\', \'developer\', \'agentcore.prod_publish_approval_required\'),\n  (\'agentcore\', \'developer\', \'agentcore.view_published_agents\'),\n  (\'agentcore\', \'developer\', \'agentcore.copy_agents\'),\n  (\'agentcore\', \'developer\', \'agentcore.view_only_agent\'),\n  (\'agentcore\', \'developer\', \'agentcore.view_models\'),\n  (\'agentcore\', \'developer\', \'agentcore.request_new_model\'),\n  (\'agentcore\', \'developer\', \'agentcore.view_control_panel\'),\n  (\'agentcore\', \'developer\', \'agentcore.start_stop_agent\'),\n  (\'agentcore\', \'developer\', \'agentcore.view_orchastration_page\'),\n  (\'agentcore\', \'developer\', \'agentcore.interact_agents\'),\n  (\'agentcore\', \'developer\', \'agentcore.view_observability_page\'),\n  (\'agentcore\', \'developer\', \'agentcore.view_evaluation_page\'),\n  (\'agentcore\', \'developer\', \'agentcore.view_guardrail_page\'),\n  (\'agentcore\', \'developer\', \'agentcore.view_vectordb_page\'),\n  (\'agentcore\', \'developer\', \'agentcore.view_mcp_page\'),\n  (\'agentcore\', \'developer\', \'agentcore.request_new_mcp\'),\n  (\'agentcore\', \'developer\', \'agentcore.view_knowledge_base\'),\n  (\'agentcore\', \'developer\', \'agentcore.add_new_knowledge\'),\n  (\'agentcore\', \'developer\', \'agentcore.connectore_page\'),\n  (\'agentcore\', \'developer\', \'agentcore.add_connector\'),\n  (\'agentcore\', \'business_user\', \'agentcore.view_dashboard\'),\n  (\'agentcore\', \'business_user\', \'agentcore.view_projects_page\'),\n  (\'agentcore\', \'business_user\', \'agentcore.prod_publish_approval_required\'),\n  (\'agentcore\', \'business_user\', \'agentcore.view_published_agents\'),\n  (\'agentcore\', \'business_user\', \'agentcore.copy_agents\'),\n  (\'agentcore\', \'business_user\', \'agentcore.view_only_agent\'),\n  (\'agentcore\', \'business_user\', \'agentcore.view_models\'),\n  (\'agentcore\', \'business_user\', \'agentcore.request_new_model\'),\n  (\'agentcore\', \'business_user\', \'agentcore.view_control_panel\'),\n  (\'agentcore\', \'business_user\', \'agentcore.start_stop_agent\'),\n  (\'agentcore\', \'business_user\', \'agentcore.view_orchastration_page\'),\n  (\'agentcore\', \'business_user\', \'agentcore.interact_agents\'),\n  (\'agentcore\', \'business_user\', \'agentcore.view_observability_page\'),\n  (\'agentcore\', \'business_user\', \'agentcore.view_evaluation_page\'),\n  (\'agentcore\', \'business_user\', \'agentcore.view_guardrail_page\'),\n  (\'agentcore\', \'business_user\', \'agentcore.view_vectordb_page\'),\n  (\'agentcore\', \'business_user\', \'agentcore.view_mcp_page\'),\n  (\'agentcore\', \'business_user\', \'agentcore.request_new_mcp\'),\n  (\'agentcore\', \'business_user\', \'agentcore.view_knowledge_base\'),\n  (\'agentcore\', \'business_user\', \'agentcore.add_new_knowledge\'),\n  (\'agentcore\', \'business_user\', \'agentcore.connectore_page\'),\n  (\'agentcore\', \'business_user\', \'agentcore.add_connector\'),\n  (\'agentcore\', \'consumer\', \'agentcore.view_published_agents\'),\n  (\'agentcore\', \'consumer\', \'agentcore.view_only_agent\'),\n  (\'agentcore\', \'consumer\', \'agentcore.view_orchastration_page\'),\n  (\'agentcore\', \'consumer\', \'agentcore.interact_agents\'),\n  (\'agentcore\', \'consumer\', \'agentcore.view_knowledge_base\'),\n  (\'agentcore\', \'consumer\', \'agentcore.add_new_knowledge\'),\n  (\'helix\', \'super_admin\', \'helix.product.promote.test\'),\n  (\'helix\', \'super_admin\', \'helix.product.promote.prod\'),\n  (\'helix\', \'super_admin\', \'helix.product.publish\'),\n  (\'helix\', \'super_admin\', \'helix.product.share\'),\n  (\'helix\', \'super_admin\', \'helix.product.share.external\'),\n  (\'helix\', \'super_admin\', \'helix.connection.create\'),\n  (\'helix\', \'super_admin\', \'helix.role.grant\'),\n  (\'helix\', \'super_admin\', \'helix.secret.reveal\'),\n  (\'helix\', \'super_admin\', \'helix.breakglass.invoke\'),\n  (\'helix\', \'super_admin\', \'helix.access.recertify\'),\n  (\'helix\', \'super_admin\', \'helix.ledger.read\'),\n  (\'helix\', \'workspace_admin\', \'helix.product.promote.test\'),\n  (\'helix\', \'workspace_admin\', \'helix.product.share\'),\n  (\'helix\', \'workspace_admin\', \'helix.connection.create\'),\n  (\'helix\', \'workspace_admin\', \'helix.role.grant\'),\n  (\'helix\', \'workspace_admin\', \'helix.access.recertify\'),\n  (\'helix\', \'workspace_admin\', \'helix.ledger.read\'),\n  (\'helix\', \'creator\', \'helix.product.promote.test\'),\n  (\'helix\', \'creator\', \'helix.connection.create\'),\n  (\'helix\', \'reviewer\', \'helix.product.promote.test\'),\n  (\'helix\', \'reviewer\', \'helix.product.promote.prod\'),\n  (\'helix\', \'reviewer\', \'helix.product.publish\'),\n  (\'helix\', \'reviewer\', \'helix.product.share\'),\n  (\'helix\', \'reviewer\', \'helix.ledger.read\'),\n  (\'helix\', \'consumer\', \'helix.ledger.read\')\n) AS v(app, role_key, action_key)\nJOIN platform_roles r ON r.app = v.app AND r.key = v.role_key\nON CONFLICT (role_id, action_key) DO NOTHING;\n\n\n-- ---------------------------------------------------------------------\n-- 2c.4 · THE FOUR FLOORS — the reason this file exists.\n--\n-- maker_ne_checker      the requester may never be the approver\n-- ledger_immutable      a resolved decision is never rewritten\n-- one_binding_per_user  one live binding per (subject, role, scope)\n-- raisable_only         a workspace may RAISE a floor, never lower it\n--\n-- Seeded for every gated Helix action. The trigger at approval_policies\n-- reads this table on every INSERT and UPDATE; with it empty, that\n-- trigger found no row and enforced nothing.\n-- ---------------------------------------------------------------------\n\n-- ---------------------------------------------------------------------\n-- 2c.5 · The assertions §6.8 requires. These run AT LOAD, not in CI,\n-- because a seed that half-applied is worse than one that did not.\n-- ---------------------------------------------------------------------\nDO $$\nDECLARE n int;\nBEGIN\n  SELECT count(*) INTO n FROM platform_roles r\n   WHERE NOT EXISTS (SELECT 1 FROM platform_role_actions a WHERE a.role_id = r.id);\n  IF n > 0 THEN\n    RAISE EXCEPTION \'% role(s) grant no action at all. A binding to an empty role looks like access without being it.\', n;\n  END IF;\n\n  SELECT count(*) INTO n FROM platform_role_actions a\n   WHERE NOT EXISTS (SELECT 1 FROM platform_action_catalogue c WHERE c.key = a.action_key);\n  IF n > 0 THEN\n    RAISE EXCEPTION \'% role_action(s) name an action outside the catalogue\', n;\n  END IF;\nEND $$;\n'


# --- DDL that op.create_table() cannot express ---
EXTRA_DDL = [
    # ---- the domains, WITH the CHECKs reflection dropped ----------------
    #
    # A FIFTH thing reflection silently drops, alongside the four in
    # HANDOVER.md §6. 00_conventions.sql declares these domains with a CHECK;
    # reflection renders `postgresql.DOMAIN('data_class_t', TEXT())` and
    # SQLAlchemy creates the domain from that -- bare. Proven on a database
    # built by this very migration, 2026-08-07:
    #
    #   CREATE TEMP TABLE p (a data_class_t, b scope_type_t);
    #   INSERT INTO p VALUES ('not-a-valid-data-class','not-a-valid-scope');
    #   -> 1 row inserted.
    #
    # So every domain in the platform namespace accepted arbitrary text, and
    # scope_type_t -- which is supposed to restrict to the five scope kinds
    # the capability query walks -- restricted nothing.
    #
    # Create-or-constrain, because the two SQLAlchemy already made exist by
    # now and the two only raw SQL below uses do not. helix_stage_t and
    # helix_sensitivity_t carry a helix_ name but come from the SHARED
    # conventions file, not from Helix's own DDL -- checked. They are not
    # shipped by app/sql/db-conventions/, which is why this block creates
    # them rather than assuming them.
    """
    DO $$
    BEGIN
      IF NOT EXISTS (SELECT 1 FROM pg_type WHERE typname = 'data_class_t') THEN
        CREATE DOMAIN data_class_t AS text
          CHECK (VALUE IN ('content','operational_metadata'));
      ELSIF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'data_class_t_check') THEN
        ALTER DOMAIN data_class_t ADD CONSTRAINT data_class_t_check
          CHECK (VALUE IN ('content','operational_metadata'));
      END IF;

      IF NOT EXISTS (SELECT 1 FROM pg_type WHERE typname = 'scope_type_t') THEN
        CREATE DOMAIN scope_type_t AS text
          CHECK (VALUE IN ('org','domain','workspace','lake','product'));
      ELSIF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'scope_type_t_check') THEN
        ALTER DOMAIN scope_type_t ADD CONSTRAINT scope_type_t_check
          CHECK (VALUE IN ('org','domain','workspace','lake','product'));
      END IF;

      IF NOT EXISTS (SELECT 1 FROM pg_type WHERE typname = 'helix_stage_t') THEN
        CREATE DOMAIN helix_stage_t AS text
          CHECK (VALUE IN ('dev','test','prod'));
      END IF;

      IF NOT EXISTS (SELECT 1 FROM pg_type WHERE typname = 'helix_sensitivity_t') THEN
        CREATE DOMAIN helix_sensitivity_t AS text
          CHECK (VALUE IN ('public','internal','confidential','pii'));
      END IF;

      IF NOT EXISTS (SELECT 1 FROM pg_type WHERE typname = 'semver_t') THEN
        CREATE DOMAIN semver_t AS text
          CHECK (VALUE ~ '^[0-9]+\\.[0-9]+\\.[0-9]+(-[0-9A-Za-z.-]+)?$');
      ELSIF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'semver_t_check') THEN
        ALTER DOMAIN semver_t ADD CONSTRAINT semver_t_check
          CHECK (VALUE ~ '^[0-9]+\\.[0-9]+\\.[0-9]+(-[0-9A-Za-z.-]+)?$');
      END IF;
    END $$;
    """,

    # ---- decision 009 R1 · the five override tables -------------------
    #
    # platform_model_invocations is RAW SQL and the other four are not, for
    # one reason: it is PARTITION BY RANGE (at), which op.create_table()
    # cannot express at all. The helix baseline has the same situation and
    # solves it the same way (PARTITIONS_AND_HNSW), so this follows the
    # pattern already in the codebase rather than inventing one.
    """
    CREATE TABLE IF NOT EXISTS platform_model_invocations (
      id                      uuid NOT NULL DEFAULT gen_random_uuid(),
      org_id                  uuid NOT NULL DEFAULT app_current_org(),
      model_registry_id       uuid NOT NULL,
      slot_key                text,
      workspace_id            uuid,
      lake_id                 uuid,
      stage                   helix_stage_t,
      consumption_grant_id    uuid NULL,
      actor_type              text,
      actor_id                uuid,
      tokens_in               int,
      tokens_out              int,
      cost_usd                numeric,
      latency_ms              int,
      region_served           text,
      input_sensitivity_class helix_sensitivity_t,
      outcome                 text,
      trace_id                text,
      at                      timestamptz NOT NULL DEFAULT now(),
      data_class              data_class_t NOT NULL DEFAULT 'operational_metadata',
      created_at              timestamptz NOT NULL DEFAULT now(),
      PRIMARY KEY (id, at), UNIQUE (org_id, id, at)
    ) PARTITION BY RANGE (at);
    """,
    "CREATE INDEX IF NOT EXISTS platform_model_invocations_org_model_at_idx "
    "ON platform_model_invocations (org_id, model_registry_id, at DESC);",

    # A partitioned parent with no partitions accepts no rows at all, which
    # would look like a working table until the first insert.
    #
    # EACH PARTITION CARRIES ITS OWN RLS. Row security on the parent governs
    # queries that go THROUGH the parent; a query naming a partition directly
    # is not covered, and every partition here has its own org_id. The
    # assertion at the end of upgrade() found this -- it named
    # platform_model_invocations_2026 and _2027 and refused the migration,
    # which is the whole reason that assertion exists.
    """
    DO $$
    DECLARE y int := EXTRACT(year FROM now())::int;
            part text;
    BEGIN
      FOR i IN 0..1 LOOP
        part := format('platform_model_invocations_%s', y + i);
        EXECUTE format(
          'CREATE TABLE IF NOT EXISTS %I PARTITION OF platform_model_invocations '
          'FOR VALUES FROM (%L) TO (%L)',
          part, make_date(y + i, 1, 1), make_date(y + i + 1, 1, 1));
        EXECUTE format('ALTER TABLE %I ENABLE ROW LEVEL SECURITY', part);
        EXECUTE format('ALTER TABLE %I FORCE ROW LEVEL SECURITY', part);
        EXECUTE format(
          'CREATE POLICY tenant_isolation ON %I FOR ALL '
          'TO platform_app_ro, platform_app_rw, platform_app_secrets '
          'USING ((org_id = app_current_org())) '
          'WITH CHECK ((org_id = app_current_org()))', part);
      END LOOP;
    END $$;
    """,

    # Tenancy for all five. The assertion at the end of upgrade() checks
    # every platform_ table carrying org_id, so omitting one fails the
    # migration rather than shipping an unprotected table.
    "ALTER TABLE platform_mcp_servers ENABLE ROW LEVEL SECURITY;",
    "ALTER TABLE platform_mcp_servers FORCE ROW LEVEL SECURITY;",
    "CREATE POLICY tenant_isolation ON platform_mcp_servers FOR ALL TO platform_app_ro, platform_app_rw, platform_app_secrets USING ((org_id = app_current_org())) WITH CHECK ((org_id = app_current_org()));",
    "ALTER TABLE platform_model_registry ENABLE ROW LEVEL SECURITY;",
    "ALTER TABLE platform_model_registry FORCE ROW LEVEL SECURITY;",
    "CREATE POLICY tenant_isolation ON platform_model_registry FOR ALL TO platform_app_ro, platform_app_rw, platform_app_secrets USING ((org_id = app_current_org())) WITH CHECK ((org_id = app_current_org()));",
    "ALTER TABLE platform_model_invocations ENABLE ROW LEVEL SECURITY;",
    "ALTER TABLE platform_model_invocations FORCE ROW LEVEL SECURITY;",
    "CREATE POLICY tenant_isolation ON platform_model_invocations FOR ALL TO platform_app_ro, platform_app_rw, platform_app_secrets USING ((org_id = app_current_org())) WITH CHECK ((org_id = app_current_org()));",



    'ALTER TABLE platform_identity_providers ENABLE ROW LEVEL SECURITY;',
    'ALTER TABLE platform_identity_providers FORCE ROW LEVEL SECURITY;',
    'ALTER TABLE platform_identity_reconciliation_exceptions ENABLE ROW LEVEL SECURITY;',
    'ALTER TABLE platform_identity_reconciliation_exceptions FORCE ROW LEVEL SECURITY;',
    'ALTER TABLE platform_notifications ENABLE ROW LEVEL SECURITY;',
    'ALTER TABLE platform_notifications FORCE ROW LEVEL SECURITY;',
    'ALTER TABLE platform_oidc_login_transactions ENABLE ROW LEVEL SECURITY;',
    'ALTER TABLE platform_oidc_login_transactions FORCE ROW LEVEL SECURITY;',
    'ALTER TABLE platform_org_session_policy ENABLE ROW LEVEL SECURITY;',
    'ALTER TABLE platform_org_session_policy FORCE ROW LEVEL SECURITY;',
    'ALTER TABLE platform_org_units ENABLE ROW LEVEL SECURITY;',
    'ALTER TABLE platform_org_units FORCE ROW LEVEL SECURITY;',
    'ALTER TABLE platform_persons ENABLE ROW LEVEL SECURITY;',
    'ALTER TABLE platform_persons FORCE ROW LEVEL SECURITY;',
    'ALTER TABLE platform_post_hoc_reviews ENABLE ROW LEVEL SECURITY;',
    'ALTER TABLE platform_post_hoc_reviews FORCE ROW LEVEL SECURITY;',
    'ALTER TABLE platform_principals ENABLE ROW LEVEL SECURITY;',
    'ALTER TABLE platform_principals FORCE ROW LEVEL SECURITY;',
    'ALTER TABLE platform_role_binding_history ENABLE ROW LEVEL SECURITY;',
    'ALTER TABLE platform_role_binding_history FORCE ROW LEVEL SECURITY;',
    'ALTER TABLE platform_role_bindings ENABLE ROW LEVEL SECURITY;',
    'ALTER TABLE platform_role_bindings FORCE ROW LEVEL SECURITY;',
    'ALTER TABLE platform_sessions ENABLE ROW LEVEL SECURITY;',
    'ALTER TABLE platform_sessions FORCE ROW LEVEL SECURITY;',
    'CREATE POLICY tenant_isolation ON platform_identity_providers FOR ALL TO platform_app_ro, platform_app_rw, platform_app_secrets USING ((org_id = app_current_org())) WITH CHECK ((org_id = app_current_org()));',
    'CREATE POLICY tenant_isolation ON platform_identity_reconciliation_exceptions FOR ALL TO platform_app_ro, platform_app_rw, platform_app_secrets USING ((org_id = app_current_org())) WITH CHECK ((org_id = app_current_org()));',
    'CREATE POLICY tenant_isolation ON platform_notifications FOR ALL TO platform_app_ro, platform_app_rw, platform_app_secrets USING ((org_id = app_current_org())) WITH CHECK ((org_id = app_current_org()));',
    'CREATE POLICY tenant_isolation ON platform_oidc_login_transactions FOR ALL TO platform_app_ro, platform_app_rw, platform_app_secrets USING ((org_id = app_current_org())) WITH CHECK ((org_id = app_current_org()));',
    'CREATE POLICY tenant_isolation ON platform_org_session_policy FOR ALL TO platform_app_ro, platform_app_rw, platform_app_secrets USING ((org_id = app_current_org())) WITH CHECK ((org_id = app_current_org()));',
    'CREATE POLICY tenant_isolation ON platform_org_units FOR ALL TO platform_app_ro, platform_app_rw, platform_app_secrets USING ((org_id = app_current_org())) WITH CHECK ((org_id = app_current_org()));',
    'CREATE POLICY person_created_by_control_plane ON platform_persons FOR INSERT TO platform_app_rw WITH CHECK (true);',
    'CREATE POLICY person_definer_resolves ON platform_persons FOR ALL TO platform_owner USING (true) WITH CHECK (true);',
    'CREATE POLICY person_readable_through_membership ON platform_persons FOR SELECT TO platform_app_ro, platform_app_rw, platform_app_secrets USING ((id IN ( SELECT p.person_id\n   FROM platform_principals p\n  WHERE ((p.org_id = app_current_org()) AND (p.person_id IS NOT NULL)))));',
    'CREATE POLICY person_updatable_through_membership ON platform_persons FOR UPDATE TO platform_app_rw USING ((id IN ( SELECT p.person_id\n   FROM platform_principals p\n  WHERE ((p.org_id = app_current_org()) AND (p.person_id IS NOT NULL))))) WITH CHECK (true);',
    'CREATE POLICY tenant_isolation ON platform_post_hoc_reviews FOR ALL TO platform_app_ro, platform_app_rw, platform_app_secrets USING ((org_id = app_current_org())) WITH CHECK ((org_id = app_current_org()));',
    'CREATE POLICY tenant_isolation ON platform_principals FOR ALL TO platform_app_ro, platform_app_rw, platform_app_secrets USING ((org_id = app_current_org())) WITH CHECK ((org_id = app_current_org()));',
    'CREATE POLICY tenant_isolation ON platform_role_binding_history FOR ALL TO platform_app_ro, platform_app_rw, platform_app_secrets USING ((org_id = app_current_org())) WITH CHECK ((org_id = app_current_org()));',
    'CREATE POLICY tenant_isolation ON platform_role_bindings FOR ALL TO platform_app_ro, platform_app_rw, platform_app_secrets USING ((org_id = app_current_org())) WITH CHECK ((org_id = app_current_org()));',
    'CREATE POLICY tenant_isolation ON platform_sessions FOR ALL TO platform_app_ro, platform_app_rw, platform_app_secrets USING ((org_id = app_current_org())) WITH CHECK ((org_id = app_current_org()));',
    'CREATE TRIGGER trg_immutable_platform_role_binding_history BEFORE DELETE OR UPDATE OR TRUNCATE ON public.platform_role_binding_history FOR EACH STATEMENT EXECUTE FUNCTION app_refuse_mutation();',
    'CREATE TRIGGER role_bindings_history AFTER INSERT OR DELETE OR UPDATE ON public.platform_role_bindings FOR EACH ROW EXECUTE FUNCTION trg_role_binding_history();',
]

def upgrade() -> None:
    # The roles, revokes, reconcilers, namespace guard and tenancy helpers are
    # NOT created here. They are cluster- and database-level objects shared by
    # all three lineages, provisioned once by app/sql/db-conventions/ before
    # any lineage runs. A migration that created roles would have to be
    # idempotent against a cluster it does not own, and would race the other
    # two lineages doing the same.
    _create_tables()

    for fn in FUNCTIONS:
        op.execute(fn)

    # Everything reflection drops. Applied AFTER the tables exist, because a
    # policy cannot reference a table that is not there yet.
    for stmt in EXTRA_DDL:
        op.execute(stmt)

    op.execute(ALLOWLIST_SQL)
    op.execute(SEED_SQL)

    # PROGRAMME RULE: every migration ends by reconciling its own grants.
    # Grants are part of the migration, never a runbook step. The reconciler
    # skips any table carrying a column-level ACL, so the secret-material split
    # on platform_secret_versions survives this call.
    op.execute("SELECT platform_reconcile_grants();")

    # ...AND THE VERSION TABLE, which the reconciler cannot see.
    #
    # app_reconcile_namespace() selects tables by PREFIX -- 'platform' -- and
    # alembic's bookkeeping table is `alembic_version_platform`, which starts
    # with `alembic`. So it was granted to nobody, and `platform_app_rw` could
    # not read it:
    #
    #   SELECT has_table_privilege('platform_app_rw',
    #                              'alembic_version_platform','SELECT')  -> f
    #
    # /readyz does exactly that SELECT, so it answered
    #   503 {"ready": false, "reason": "version_table_unreadable"}
    # on a perfectly migrated database, whenever the service ran as the role it
    # is SUPPOSED to run as. It only ever looked healthy because every test so
    # far connected as postgres. Found by starting the control plane as
    # platform_app_rw, 2026-08-07.
    #
    # SELECT only: the app reads its own revision, it does not write it.
    for role in ("platform_app_rw", "platform_app_ro", "platform_app_secrets"):
        op.execute(
            f'GRANT SELECT ON {VERSION_TABLE_NAME} TO "{role}"')  # noqa: S608

    # ASSERT, do not assume. If a future edit drops an RLS statement from
    # EXTRA_DDL the tables still create cleanly and the tenancy is simply gone
    # -- silently. This turns that into a failed migration.
    missing = op.get_bind().execute(sa.text(r"""
        SELECT string_agg(c.relname, ', ' ORDER BY c.relname) FROM pg_class c
          JOIN pg_namespace n ON n.oid = c.relnamespace AND n.nspname = 'public'
         WHERE c.relkind IN ('r','p') AND c.relname LIKE 'platform\_%'
           AND EXISTS (SELECT 1 FROM information_schema.columns
                        WHERE table_name = c.relname AND column_name = 'org_id')
           AND NOT (c.relrowsecurity AND c.relforcerowsecurity)
           AND c.relname NOT IN (SELECT relname
                                   FROM platform_global_control_plane_allowlist)
    """)).scalar()
    if missing:
        msg = (f"tenant tables without FORCE ROW LEVEL SECURITY: {missing}")
        raise RuntimeError(msg)


def downgrade() -> None:
    # Deliberately not implemented. This baseline creates 58 tables, their
    # policies and their triggers; a downgrade that dropped them would also
    # drop every helix_ foreign key pointing at the unified catalogues
    # (decision 009 R1 - eleven ON DELETE CASCADE onto platform_connections
    # alone).
    #
    # The revert path for a baseline is to drop the database, which is what
    # scripts/load_schema.sh does on every run.
    msg = ("0001 is a baseline; revert by recreating the database. "
           "See scripts/load_schema.sh.")
    raise NotImplementedError(msg)
