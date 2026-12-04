"""The token endpoint's "which org is this?" lookups work as the production role (G9).

Before a consumer is authenticated nobody knows its org, so the two lookups that find it -- the org of a client id
(token minting) and the org of a bearer token (every consumer call) -- cannot run under a tenant context. They read
through `get_migration_engine()`, the owner connection that "must never serve a request". Locally that is the
superuser, so they worked; as `helix_app_rw` (or as `helix_owner` under FORCE RLS) the tenant policy raises
"tenant context not set", so production could neither mint nor accept a token. It also built a new engine, and a new
pool, on every call.

These two functions answer exactly that question and nothing else: one column, one row, by a unique key. They run as
`helix_owner`, which may read those two tables through a SELECT-only policy, and only `helix_app_rw` may call them.
"""
from __future__ import annotations

from alembic import op

revision = "0086_token_lookups_as_app_role"
down_revision = "0085_a_lake_can_be_deleted"
branch_labels = None
depends_on = None

TABLES = ("helix_service_accounts", "helix_access_tokens")


def upgrade() -> None:
    for table in TABLES:
        op.execute(f"GRANT SELECT ON {table} TO helix_owner")
        op.execute(f"DROP POLICY IF EXISTS definer_resolves_org ON {table}")
        op.execute(f"CREATE POLICY definer_resolves_org ON {table} FOR SELECT TO helix_owner USING (true)")
    op.execute("""
CREATE OR REPLACE FUNCTION helix_org_for_client(p_client_id text) RETURNS uuid
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public AS $$
  SELECT org_id FROM helix_service_accounts WHERE client_id = p_client_id
$$;
CREATE OR REPLACE FUNCTION helix_org_for_token(p_token_hash text) RETURNS uuid
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public AS $$
  SELECT org_id FROM helix_access_tokens
   WHERE token_hash = p_token_hash AND revoked_at IS NULL AND expires_at > now()
$$;
""")
    for fn in ("helix_org_for_client(text)", "helix_org_for_token(text)"):
        op.execute(f"ALTER FUNCTION {fn} OWNER TO helix_owner")
        op.execute(f"REVOKE ALL ON FUNCTION {fn} FROM PUBLIC")
        op.execute(f"GRANT EXECUTE ON FUNCTION {fn} TO helix_app_rw")


def downgrade() -> None:
    op.execute("DROP FUNCTION IF EXISTS helix_org_for_client(text)")
    op.execute("DROP FUNCTION IF EXISTS helix_org_for_token(text)")
    for table in TABLES:  # the SELECT grant stays: in production helix_owner owns these tables
        op.execute(f"DROP POLICY IF EXISTS definer_resolves_org ON {table}")
