"""platform_count_scoped() — dashboard totals from RLS-protected tables

THE PROBLEM THIS SOLVES. `platform_org_units`, `platform_role_bindings`,
`platform_role_bindings` and `platform_sessions` all carry `org_id` and are
FORCE ROW LEVEL SECURITY, so their policies resolve through app_current_org().
The console's overview runs in `operator_tx`, which sets no tenant context at
all — by design; it is what keeps a cross-org query from silently reading one
tenant's rows.

Counting them there does not error. It returns ZERO, and only in production:
a development DSN is usually a superuser, and a superuser bypasses RLS whether
or not it is FORCED. So the dashboard would show 68 departments on a developer's
machine and 0 for the customer, with nothing anywhere reporting a fault. That
class of bug is why app/api/users.py deliberately avoids these tables.

WHY A SECURITY DEFINER FUNCTION IS SAFE HERE, when it usually deserves
suspicion:

  * It returns COUNTS, never rows. There is no argument, no filter and no way
    to ask it about one organisation, so it cannot be used to read another
    tenant's data — the most it can reveal is how much of it exists.
  * `SET search_path = public` is not decoration. Without it, a caller who can
    create a schema earlier in their search_path can shadow a table name and
    have the definer's privileges execute their object instead.
  * EXECUTE is granted to the application roles only, not to PUBLIC, and the
    only route to it is an operator-guarded endpoint.

The same pattern the identity path already uses: `platform_upsert_person` is
SECURITY DEFINER for the same reason — a legitimate cross-tenant question that
RLS cannot express.

Revision ID: 0011_scoped_counts
Revises: 0010_org_active
"""

from __future__ import annotations

from alembic import op

revision = "0011_scoped_counts"
down_revision = "0010_org_active"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # No open_approvals column: 0015 deleted the approval engine AND the
    # baseline no longer creates it, so a fresh build reaches this revision
    # with no platform_approval_requests to count. A LANGUAGE sql function
    # resolves its table names at CREATE time, so naming a missing table
    # here fails the build outright. 0015 still replaces the function --
    # redundant on a fresh database, load-bearing on one built before it.
    op.execute("""
        CREATE OR REPLACE FUNCTION platform_count_scoped()
        RETURNS TABLE (
            scope_units      bigint,
            scope_agentcore  bigint,
            scope_helix      bigint,
            role_bindings    bigint,
            active_sessions  bigint
        )
        LANGUAGE sql
        STABLE
        SECURITY DEFINER
        SET search_path = public
        AS $$
            SELECT
              -- Archived units are excluded: a department somebody retired is
              -- not part of the scope tree an operator is looking at.
              (SELECT COUNT(*) FROM platform_org_units WHERE archived_at IS NULL),
              (SELECT COUNT(*) FROM platform_org_units u
                 JOIN platform_organizations o ON o.id = u.org_id
                WHERE u.archived_at IS NULL AND 'agentcore' = ANY(o.products)),
              (SELECT COUNT(*) FROM platform_org_units u
                 JOIN platform_organizations o ON o.id = u.org_id
                WHERE u.archived_at IS NULL AND 'helix' = ANY(o.products)),
              -- LIVE bindings only. A revoked or expired binding grants
              -- nothing, and counting it would overstate who can act.
              (SELECT COUNT(*) FROM platform_role_bindings
                WHERE revoked_at IS NULL
                  AND (valid_to IS NULL OR valid_to > now())),
              (SELECT COUNT(*) FROM platform_sessions
                WHERE revoked_at IS NULL AND expires_at > now())
        $$
    """)

    # NOT to PUBLIC. The function bypasses RLS by construction, so execution is
    # limited to the roles the services actually run as.
    op.execute("REVOKE ALL ON FUNCTION platform_count_scoped() FROM PUBLIC")
    for role in ("platform_app_rw", "platform_app_ro", "platform_app_secrets"):
        op.execute(f'GRANT EXECUTE ON FUNCTION platform_count_scoped() TO "{role}"')

    op.execute("COMMENT ON FUNCTION platform_count_scoped() IS "
               "'Dashboard totals for org-scoped tables. SECURITY DEFINER "
               "because operator_tx sets no tenant context; returns aggregate "
               "counts only and takes no arguments, so it cannot read rows.'")


def downgrade() -> None:
    op.execute("DROP FUNCTION IF EXISTS platform_count_scoped()")
