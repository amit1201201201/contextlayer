"""Helix's database contract - tenancy, domains, retention, CI views.

Revision ID: 0000_helix_conventions
Revises: 
Create Date: 2026-08-13

Helix's own half of the database contract: `helix_apply_tenancy()`,
`helix_forbid_delete()`, the nine `helix_*` domains, the retention table,
the grant reconciler and the six CI assertion views.

`0001_graph_foundation` calls `helix_apply_tenancy()` for eleven tables and
`helix_forbid_delete()` for three, and nothing in this lineage defined
either -- they arrived with Context Helix as `shared/db-conventions/sql/
00_conventions.sql`, a file the merge into this repository missed on its
first pass because the predecessor's pack had files 010-050 and no 00. The
symptom was `alembic upgrade head` failing on the very first revision with
"function helix_apply_tenancy does not exist", which reads like a broken
migration rather than a missing prerequisite.

THE ROLES. The `CREATE ROLE` block below is guarded by `IF NOT EXISTS`, and
that is all it can be: this lineage runs as `helix_owner`, which is
`NOLOGIN NOBYPASSRLS` with no `CREATEROLE`, so it cannot create a role at
all. The four `helix_*` roles come from either the platform lineage's
`0000_shared_conventions` or from `scripts/bootstrap_db.py`, both of which
run privileged. The precondition below refuses with a message naming both
rather than letting the CREATE fail with a bare permission error.

That precondition is also what makes the blind `IF NOT EXISTS` safe. On its
own that shape ADOPTS a pre-existing role, and an adopted role carrying
`BYPASSRLS` voids every policy in the database while the load reports
success -- so the check below asserts `NOT rolbypassrls` on all four rather
than merely asserting they exist.

**THE SQL BELOW IS VERBATIM.** It was `shared/db-conventions/sql/00_conventions.sql` until
this revision and the bytes are unchanged, so a diff against the old path still
means something. It is embedded as a raw string rather than read from disk at
runtime for the same reason both other baselines are self-contained: a
migration that loads a file cannot be applied from a checkout that does not
have that file, and that is exactly how the previous generation of this lineage
became unrunnable.
"""
from __future__ import annotations

from alembic import op

revision = "0000_helix_conventions"
down_revision = None
branch_labels = None
depends_on = None


SQL_00_CONVENTIONS = r"""
-- =====================================================================
-- Context Helix · tenancy primitives, roles, domains, CI assertions
--
-- This is the `helix_`-prefixed rewrite of helixdocx/schema/00_conventions.sql,
-- required by the single-database ruling (infra_decisions.md §2).
--
-- WHAT CHANGED FROM THE SHIPPED PACK, and why:
--
--  1. `CREATE SCHEMA helix` and `SET search_path = helix, public` are DELETED.
--     One database, three products, name-tags instead of rooms. Rooms are
--     unavailable because AgentCore's 69 tables all sit in the default schema
--     and all 188 of its migrations assume that; moving it IS the 69-table
--     migration by another route.
--
--  2. Roles renamed: app_rw -> helix_app_rw, app_secrets -> helix_app_secrets,
--     app_ro -> helix_app_ro. Generic role names in a shared database are a
--     collision waiting to happen.
--
--  3. Helper functions gain the prefix: app_current_org -> helix_current_org,
--     app_apply_tenancy -> helix_apply_tenancy, and so on.
--
--  4. Domains gain the prefix: stage_t -> helix_stage_t, etc.
--
--  5. DEFECT FIX (#4 of the five): every ci_* view now carries
--     `WITH (security_invoker = true)`. In the shipped pack they do not, so
--     `ci_views_without_security_invoker` returns ITSELF and its four siblings
--     and fails CI on a clean install.
--
--  6. The CI views select on `relname LIKE 'helix\_%'` rather than
--     `nspname = 'helix'`, since the schema is gone and the prefix is the
--     boundary.
--
--  7. helix_reconcile_grants() is added. The shipped pack assumes it (the
--     standing rule is that it runs as the last statement of every migration)
--     but does not define it. It converts "somebody must remember to grant"
--     into "the migration does it, and the build fails if it did not."
--
-- Target: PostgreSQL 16+ (pgvector 0.8+, ltree, pgcrypto, citext, btree_gin).
-- Nothing in this file is tenant data.
-- =====================================================================

CREATE EXTENSION IF NOT EXISTS pgcrypto;      -- gen_random_uuid(), digest()
CREATE EXTENSION IF NOT EXISTS citext;        -- case-insensitive natural keys
CREATE EXTENSION IF NOT EXISTS ltree;         -- scope_path
CREATE EXTENSION IF NOT EXISTS vector;        -- pgvector
CREATE EXTENSION IF NOT EXISTS btree_gin;
CREATE EXTENSION IF NOT EXISTS pg_trgm;


-- ---------------------------------------------------------------------
-- 0.1 · Roles.
--
--   helix_owner        owns every helix_ object; runs migrations ONLY.
--                      Never serves requests.
--   helix_app_rw       the application role. NOBYPASSRLS, NON-OWNING.
--   helix_app_secrets  the Secrets Service. The ONLY role with column
--                      privileges on secret material.
--   helix_app_ro       read replica / analytics. Still RLS-bound.
--
-- A BYPASSRLS or superuser application role silently voids every policy in
-- this schema. That is asserted in the conformance suite, never assumed.
--
-- NEON LANDMINE (TECH_STACK.md §6.1): roles created through the Neon Console,
-- API or CLI are granted `neon_superuser`, which carries BYPASSRLS -- that
-- role reads every tenant's rows while the policies look perfectly
-- configured. These roles MUST be created with plain SQL, as below, and the
-- conformance suite asserts rolbypassrls = false on whatever role we connect
-- as. Creating them here rather than in a console is not a style preference.
-- ---------------------------------------------------------------------
DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'helix_owner') THEN
    CREATE ROLE helix_owner NOLOGIN NOBYPASSRLS;
  END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'helix_app_rw') THEN
    CREATE ROLE helix_app_rw LOGIN NOBYPASSRLS;
  END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'helix_app_secrets') THEN
    CREATE ROLE helix_app_secrets LOGIN NOBYPASSRLS;
  END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'helix_app_ro') THEN
    CREATE ROLE helix_app_ro LOGIN NOBYPASSRLS;
  END IF;
END $$;


-- ---------------------------------------------------------------------
-- 0.2 · The fail-closed tenant accessor.
--
-- A custom GUC that has ever been set retains an EMPTY-STRING reset value, so
-- current_setting() returns '' rather than raising once the transaction ends
-- -- and on a pooled backend that is the STEADY STATE, not the edge case.
-- This function raises instead. A missing tenant context must page someone,
-- not look like "no data".
--
-- Callers MUST set context with the parameterised, transaction-local form:
--     SELECT set_config('app.org_id', $1, true);
-- Session-level SET is prohibited (transaction pooling is the reference
-- deployment, and session state leaks across recycled backends). Literal
-- SET LOCAL is prohibited because it forces string interpolation on the one
-- statement that defines the tenancy boundary.
-- ---------------------------------------------------------------------
CREATE OR REPLACE FUNCTION helix_current_org() RETURNS uuid
LANGUAGE plpgsql STABLE PARALLEL SAFE AS $$
DECLARE v text := current_setting('app.org_id', true);
BEGIN
  IF v IS NULL OR v = '' THEN
    RAISE EXCEPTION 'tenant context not set' USING ERRCODE = '28000';
  END IF;
  RETURN v::uuid;
END $$;

-- Actor context, used by history and ledger triggers. NULL is legal: the
-- system acts on its own behalf during sweeps and derivation.
CREATE OR REPLACE FUNCTION helix_current_actor() RETURNS uuid
LANGUAGE sql STABLE PARALLEL SAFE AS $$
  SELECT NULLIF(current_setting('app.actor_id', true), '')::uuid
$$;


-- ---------------------------------------------------------------------
-- 0.3 · The tenancy contract, applied as a function rather than repeated.
--
-- Every tenant-owned table ends with helix_apply_tenancy('<table>'). That call
-- is what MAKES the table tenant-owned; CI fails the build on any table
-- carrying org_id that does not have a tenant_isolation policy afterwards.
-- ---------------------------------------------------------------------
CREATE OR REPLACE FUNCTION helix_apply_tenancy(p_table regclass) RETURNS void
LANGUAGE plpgsql AS $$
BEGIN
  EXECUTE format('ALTER TABLE %s ENABLE ROW LEVEL SECURITY', p_table);
  -- FORCE is mandatory: without it PostgreSQL exempts the table OWNER from its
  -- own policies, so an application connecting as owner has no isolation at
  -- all while appearing fully configured.
  EXECUTE format('ALTER TABLE %s FORCE  ROW LEVEL SECURITY', p_table);
  EXECUTE format($f$
    CREATE POLICY tenant_isolation ON %s TO helix_app_rw, helix_app_secrets, helix_app_ro
      USING      (org_id = helix_current_org())
      WITH CHECK (org_id = helix_current_org())
  $f$, p_table);
  EXECUTE format('GRANT SELECT, INSERT, UPDATE, DELETE ON %s TO helix_app_rw', p_table);
  EXECUTE format('GRANT SELECT ON %s TO helix_app_ro', p_table);
END $$;


-- ---------------------------------------------------------------------
-- 0.4 · Immutability. Two independent mechanisms, because a revoked privilege
-- can be re-granted by an operator and a trigger can be disabled by one --
-- but doing BOTH leaves a trail.
-- ---------------------------------------------------------------------
CREATE OR REPLACE FUNCTION helix_refuse_mutation() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
  RAISE EXCEPTION 'relation % is append-only and immutable', TG_TABLE_NAME
    USING ERRCODE = '42501';
END $$;

CREATE OR REPLACE FUNCTION helix_make_immutable(p_table regclass) RETURNS void
LANGUAGE plpgsql AS $$
DECLARE is_partitioned boolean;
BEGIN
  SELECT relkind = 'p' INTO is_partitioned FROM pg_class WHERE oid = p_table;
  EXECUTE format('REVOKE UPDATE, DELETE, TRUNCATE ON %s FROM helix_app_rw', p_table);
  -- TRUNCATE triggers are NOT supported on partitioned tables, so the trigger
  -- is narrowed there. TRUNCATE is still blocked by the REVOKE above and by
  -- the fact that helix_app_rw does not own the relation.
  IF is_partitioned THEN
    EXECUTE format($f$
      CREATE TRIGGER %I BEFORE UPDATE OR DELETE ON %s
        FOR EACH STATEMENT EXECUTE FUNCTION helix_refuse_mutation()
    $f$, 'trg_immutable_' || replace(p_table::text, '.', '_'), p_table);
  ELSE
    EXECUTE format($f$
      CREATE TRIGGER %I BEFORE UPDATE OR DELETE OR TRUNCATE ON %s
        FOR EACH STATEMENT EXECUTE FUNCTION helix_refuse_mutation()
    $f$, 'trg_immutable_' || replace(p_table::text, '.', '_'), p_table);
  END IF;
END $$;

-- ---------------------------------------------------------------------
-- Retention by privilege rather than by discipline.
--
-- Concepts and edges are superseded, never deleted; revoking DELETE is what
-- makes that a property of the database instead of a convention.
--
-- The revoke has to be RECORDED, not just performed. helix_reconcile_grants()
-- runs as the last statement of every migration and re-grants the full write
-- set to every tenant table -- so without this registry it would cheerfully
-- hand DELETE straight back, and the safety net would silently undo a
-- deliberate decision. The registry is what makes the revoke survive its own
-- reconciler.
-- ---------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS helix_retained_relations (
  relname   text PRIMARY KEY,
  rationale text NOT NULL
);

-- Adding a defaulted parameter creates an OVERLOAD, not a replacement, and a
-- one-argument call then fails as ambiguous. Drop the earlier signature first
-- so this file stays re-runnable.
DROP FUNCTION IF EXISTS helix_forbid_delete(regclass);

CREATE OR REPLACE FUNCTION helix_forbid_delete(
  p_table regclass,
  p_rationale text DEFAULT 'superseded, never deleted'
) RETURNS void
LANGUAGE plpgsql AS $$
DECLARE nm text := p_table::text;
BEGIN
  INSERT INTO helix_retained_relations (relname, rationale)
  VALUES (nm, p_rationale)
  ON CONFLICT (relname) DO UPDATE SET rationale = EXCLUDED.rationale;
  EXECUTE format('REVOKE DELETE ON %s FROM helix_app_rw', p_table);
END $$;

CREATE OR REPLACE FUNCTION helix_touch_updated_at() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN NEW.updated_at := now(); RETURN NEW; END $$;


-- ---------------------------------------------------------------------
-- 0.5 · Grant reconciliation.
--
-- Runs as the LAST statement of every migration in this lineage. Walks every
-- helix_ table and grants exactly the right privileges, so a table created
-- outside the normal path cannot quietly inherit whatever the defaults give
-- it. Returns the number of relations it touched, so a migration can assert
-- a non-zero result rather than trusting that it ran.
-- ---------------------------------------------------------------------
CREATE OR REPLACE FUNCTION helix_reconcile_grants() RETURNS int
LANGUAGE plpgsql AS $$
DECLARE r record; n int := 0;
BEGIN
  FOR r IN
    SELECT c.oid::regclass AS rel, c.relname, c.relrowsecurity
    FROM pg_class c
    JOIN pg_namespace ns ON ns.oid = c.relnamespace
    WHERE ns.nspname = current_schema()
      AND c.relkind IN ('r', 'p')
      AND c.relname LIKE 'helix\_%'
  LOOP
    EXECUTE format('GRANT SELECT ON %s TO helix_app_ro', r.rel);
    -- A table with RLS enabled is tenant-owned and gets the write set; one
    -- without is reference data and stays read-only to the app.
    IF r.relrowsecurity THEN
      IF EXISTS (SELECT 1 FROM helix_retained_relations x WHERE x.relname = r.relname) THEN
        -- Retention-protected: rows here are superseded, never removed. Grant
        -- everything EXCEPT delete, and revoke it explicitly in case an earlier
        -- reconciliation or an operator handed it out.
        EXECUTE format('GRANT SELECT, INSERT, UPDATE ON %s TO helix_app_rw', r.rel);
        EXECUTE format('REVOKE DELETE ON %s FROM helix_app_rw', r.rel);
      ELSE
        EXECUTE format('GRANT SELECT, INSERT, UPDATE, DELETE ON %s TO helix_app_rw', r.rel);
      END IF;
    ELSE
      EXECUTE format('GRANT SELECT ON %s TO helix_app_rw', r.rel);
    END IF;
    n := n + 1;
  END LOOP;

  -- Sequences backing helix_ tables.
  FOR r IN
    SELECT c.oid::regclass AS rel
    FROM pg_class c
    JOIN pg_namespace ns ON ns.oid = c.relnamespace
    WHERE ns.nspname = current_schema()
      AND c.relkind = 'S'
      AND c.relname LIKE 'helix\_%'
  LOOP
    EXECUTE format('GRANT USAGE, SELECT ON SEQUENCE %s TO helix_app_rw', r.rel);
  END LOOP;

  -- The lineage version table, READ-ONLY and deliberately.
  --
  -- It is not helix_-prefixed (Alembic owns the name), so the loop above skips
  -- it. The application never writes it -- migrations run as the owner -- but
  -- the readiness probe reads it, because "is the schema I expect actually
  -- applied?" is the single most useful thing a probe can answer. The table
  -- holds one revision string and no tenant data.
  IF to_regclass('alembic_version_helix') IS NOT NULL THEN
    EXECUTE 'GRANT SELECT ON alembic_version_helix TO helix_app_rw, helix_app_ro';
  END IF;

  -- Views, including the ci_ assertion views.
  --
  -- These are granted deliberately rather than left to the owner. The
  -- conformance suite connects as the APPLICATION role, because a suite that
  -- checks the isolation boundary from the owner's connection is checking the
  -- one connection for which the boundary does not apply. It therefore has to
  -- be able to read the assertions. They expose catalogue metadata only -- no
  -- tenant rows -- and every one of them is security_invoker, so a view cannot
  -- become a way to read around a policy.
  FOR r IN
    SELECT c.oid::regclass AS rel
    FROM pg_class c
    JOIN pg_namespace ns ON ns.oid = c.relnamespace
    WHERE ns.nspname = current_schema()
      AND c.relkind = 'v'
      AND c.relname LIKE 'helix\_%'
  LOOP
    EXECUTE format('GRANT SELECT ON %s TO helix_app_rw, helix_app_ro', r.rel);
  END LOOP;

  RETURN n;
END $$;


-- ---------------------------------------------------------------------
-- 0.6 · Shared domains.
--
-- Text + CHECK rather than native ENUM throughout: adding a value to a PG enum
-- is fine, but REMOVING or reordering one is a table rewrite, and these
-- vocabularies evolve.
--
-- On stages: a Context Lake has NO environments. It is the project-level
-- container, curated continuously in place. Dev is the Lake's own working
-- compile -- unversioned, continuously rebuilt, and where all authoring
-- happens -- NOT a separate environment. A frozen product VERSION occupies
-- only 'test' or 'prod'. Stages belong to the product version, never to the
-- lake and never to a concept.
-- ---------------------------------------------------------------------
-- EACH DOMAIN IS GUARDED ON ITSELF, NOT ON ITS NEIGHBOUR.
--
-- This block used to be one `IF NOT EXISTS (... 'helix_stage_t')` wrapping all
-- nine CREATE DOMAINs. That is not idempotency, it is a coin flip: the moment
-- `helix_stage_t` exists for ANY reason, the other eight are skipped forever,
-- and the failure surfaces hundreds of statements later as
--
--     type "helix_data_class_t" does not exist
--
-- from a CREATE TABLE that has no visible connection to this block. Observed
-- 2026-08-13 on a database where `helix_stage_t` and `helix_sensitivity_t`
-- existed and the remaining seven did not, which the old guard could never
-- repair however many times it was re-run.
--
-- There is no CREATE DOMAIN IF NOT EXISTS in PostgreSQL, so the guard is
-- per-domain and explicit. Verbose on purpose: the failure mode it replaces
-- was silent, and a reader can now check any single line in isolation.
DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_type WHERE typname = 'helix_stage_t') THEN
    CREATE DOMAIN helix_stage_t         AS text CHECK (VALUE IN ('dev','test','prod'));
  END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_type WHERE typname = 'helix_sensitivity_t') THEN
    CREATE DOMAIN helix_sensitivity_t   AS text CHECK (VALUE IN ('public','internal','confidential','pii'));
  END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_type WHERE typname = 'helix_data_class_t') THEN
    CREATE DOMAIN helix_data_class_t    AS text CHECK (VALUE IN ('content','operational_metadata'));
  END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_type WHERE typname = 'helix_scope_type_t') THEN
    CREATE DOMAIN helix_scope_type_t    AS text CHECK (VALUE IN ('org','domain','workspace','lake','product'));
  END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_type WHERE typname = 'helix_lifecycle_t') THEN
    CREATE DOMAIN helix_lifecycle_t     AS text CHECK (VALUE IN ('draft','active','retired'));
  END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_type WHERE typname = 'helix_certification_t') THEN
    CREATE DOMAIN helix_certification_t AS text CHECK (VALUE IN ('uncertified','steward_verified','certified'));
  END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_type WHERE typname = 'helix_semver_t') THEN
    CREATE DOMAIN helix_semver_t        AS text CHECK (VALUE ~ '^[0-9]+\.[0-9]+\.[0-9]+(-[0-9A-Za-z.-]+)?$');
  END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_type WHERE typname = 'helix_pct_t') THEN
    CREATE DOMAIN helix_pct_t           AS numeric CHECK (VALUE >= 0 AND VALUE <= 1);
  END IF;
  -- The platform embedding contract. pgvector needs a fixed dimension to
  -- build an index, and registered models differ (1536 / 1024 / 3072). Every
  -- registry entry with kind='embedding' declares 1536, using native
  -- Matryoshka truncation where the provider supports it and a projection
  -- matrix where it does not. 3072 exists as a documented escape hatch for a
  -- single high-fidelity model behind the Graph API.
  IF NOT EXISTS (SELECT 1 FROM pg_type WHERE typname = 'helix_embedding_dim_t') THEN
    CREATE DOMAIN helix_embedding_dim_t AS int CHECK (VALUE IN (1536, 3072));
  END IF;
END $$;


-- ---------------------------------------------------------------------
-- 0.7 · Canonical JSON hashing, used by manifests, dossiers and the ledger.
-- jsonb already stores keys sorted and deduped, so the digest is reproducible.
-- ---------------------------------------------------------------------
CREATE OR REPLACE FUNCTION helix_canonical_json(j jsonb) RETURNS text
LANGUAGE sql IMMUTABLE PARALLEL SAFE AS $$
  SELECT jsonb_pretty(j)
$$;

CREATE OR REPLACE FUNCTION helix_digest_json(j jsonb) RETURNS bytea
LANGUAGE sql IMMUTABLE PARALLEL SAFE AS $$
  SELECT digest(helix_canonical_json(j), 'sha256')
$$;


-- ---------------------------------------------------------------------
-- 0.8 · CI structural assertions.
--
-- These views are queried by the build; a NON-EMPTY result fails it.
--
-- Every one of them carries WITH (security_invoker = true). The shipped pack
-- omits it, which is defect #4: without it,
-- helix_ci_views_without_security_invoker returns itself and its siblings and
-- fails CI on a clean install.
-- ---------------------------------------------------------------------

-- The ONLY relations permitted to carry org_id without being tenant-owned.
-- Adding a row here is a deliberate, reviewable act: it is the list of tables
-- that legitimately span or define tenancy. None may carry a content-classed
-- column.
CREATE TABLE IF NOT EXISTS helix_global_control_plane_allowlist (
  relname   text PRIMARY KEY,
  rationale text NOT NULL
);

INSERT INTO helix_global_control_plane_allowlist (relname, rationale) VALUES
  ('helix_isolation_metrics',    'org_id is nullable: an unset-context event has no session to write into'),
  ('helix_org_kms_keys',         'the destruction record must survive the tenant data'),
  ('helix_deletion_certificates','proof of erasure must outlive what it erased'),
  ('helix_job_dispatch',         'cross-org fair scheduling without a tenant session'),
  ('helix_org_quotas',           'the weighted fair scheduler must compare orgs'),
  ('helix_workers',              'pool inventory spans tenants')
ON CONFLICT (relname) DO NOTHING;


-- A tenant-classed table (carries org_id) with no RLS policy, or with RLS
-- enabled but not FORCED. FORCE is the one that matters: without it the owner
-- is exempt from its own policies.
CREATE OR REPLACE VIEW helix_ci_tenant_tables_without_policy
WITH (security_invoker = true) AS
SELECT c.relname
FROM pg_class c
JOIN pg_namespace n ON n.oid = c.relnamespace
JOIN pg_attribute a ON a.attrelid = c.oid AND a.attname = 'org_id' AND NOT a.attisdropped
WHERE n.nspname = current_schema()
  AND c.relkind IN ('r','p')
  AND c.relname LIKE 'helix\_%'
  AND c.relname NOT IN (SELECT relname FROM helix_global_control_plane_allowlist)
  AND (NOT c.relrowsecurity
       OR NOT c.relforcerowsecurity
       OR NOT EXISTS (SELECT 1 FROM pg_policy p WHERE p.polrelid = c.oid));


-- A content-classed column must never appear on an allowlisted relation --
-- those tables are readable outside a tenant session by construction.
CREATE OR REPLACE VIEW helix_ci_content_in_control_plane
WITH (security_invoker = true) AS
SELECT c.relname, a.attname AS offending_column
FROM pg_class c
JOIN pg_namespace n ON n.oid = c.relnamespace
JOIN helix_global_control_plane_allowlist g ON g.relname = c.relname
JOIN pg_attribute a ON a.attrelid = c.oid AND NOT a.attisdropped
WHERE n.nspname = current_schema()
  AND a.attname IN ('question','answer','body_md','content_md','embedding',
                    'ciphertext','payload_ref','extraction_ref','intent_summary');


-- A view over a tenant-owned table without security_invoker.
--
-- RLS on a base table is evaluated against the VIEW OWNER, so a view created
-- by the migration role returns EVERY org's rows to helix_app_rw with every
-- other control satisfied. This is the most likely way this design breaks in
-- practice, which is why it has its own assertion.
CREATE OR REPLACE VIEW helix_ci_views_without_security_invoker
WITH (security_invoker = true) AS
SELECT c.relname
FROM pg_class c
JOIN pg_namespace n ON n.oid = c.relnamespace
WHERE n.nspname = current_schema()
  AND c.relkind = 'v'
  AND c.relname LIKE 'helix\_%'
  AND COALESCE((SELECT option_value FROM pg_options_to_table(c.reloptions)
                WHERE option_name = 'security_invoker'), 'false') <> 'true';


-- Materialized views over tenant data are PROHIBITED outright: RLS is never
-- applied on a matview read, so the refresh bakes one org's rows into a
-- relation every org can read.
CREATE OR REPLACE VIEW helix_ci_matviews_present
WITH (security_invoker = true) AS
SELECT c.relname
FROM pg_class c
JOIN pg_namespace n ON n.oid = c.relnamespace
WHERE n.nspname = current_schema()
  AND c.relkind = 'm'
  AND c.relname LIKE 'helix\_%';


-- A single-column FK into a tenant-owned table.
--
-- Foreign-key checks execute in a context that BYPASSES RLS, so a naive FK
-- leaks existence across tenants through referential errors: insert a child
-- row pointing at another org's parent and the error tells you the parent
-- exists. Every FK between tenant tables must be composite on (org_id, id).
CREATE OR REPLACE VIEW helix_ci_non_composite_tenant_fks
WITH (security_invoker = true) AS
SELECT con.conname, cl.relname AS child, cf.relname AS parent
FROM pg_constraint con
JOIN pg_class cl ON cl.oid = con.conrelid
JOIN pg_class cf ON cf.oid = con.confrelid
JOIN pg_namespace n ON n.oid = cl.relnamespace
WHERE n.nspname = current_schema()
  AND con.contype = 'f'
  AND cl.relname LIKE 'helix\_%'
  AND EXISTS (SELECT 1 FROM pg_attribute a
              WHERE a.attrelid = cf.oid AND a.attname = 'org_id' AND NOT a.attisdropped)
  AND array_length(con.conkey, 1) < 2;


-- A helix_ table the application role can reach but which carries no grant at
-- all -- i.e. helix_reconcile_grants() was not run after it was created.
CREATE OR REPLACE VIEW helix_ci_tables_without_grants
WITH (security_invoker = true) AS
SELECT c.relname
FROM pg_class c
JOIN pg_namespace n ON n.oid = c.relnamespace
WHERE n.nspname = current_schema()
  AND c.relkind IN ('r','p')
  AND c.relname LIKE 'helix\_%'
  AND NOT has_table_privilege('helix_app_rw', c.oid, 'SELECT');

"""

#: The four roles this file's grants and policies name. They are created by a
#: privileged connection, never by this lineage -- see the module docstring.
HELIX_ROLES = ("helix_owner", "helix_app_rw", "helix_app_secrets", "helix_app_ro")


def upgrade() -> None:
    _require_pgvector()
    _require_safe_roles()
    op.execute(SQL_00_CONVENTIONS)


def _require_pgvector() -> None:
    """pgvector must be AVAILABLE, checked before any DDL runs.

    `CREATE EXTENSION IF NOT EXISTS vector` does NOT no-op when the extension
    is unavailable — `IF NOT EXISTS` covers "already installed", not "not on
    this server" — so without this check the revision dies on line 97 of the
    embedded SQL with a raw psycopg `FeatureNotSupported` and a 40-frame
    traceback. Measured: the operator sees a stack trace whose last useful line
    is a HINT about installing extensions, with nothing naming Helix, this
    revision, or what to do next.

    Stated plainly here instead, because this is not a defect in the migration
    and never will be: it is a property of the SERVER, and the only fixes are
    to install pgvector or to point at a database that has it.
    """
    from sqlalchemy import text as sqltext

    conn = op.get_bind()
    available = conn.execute(sqltext(
        "SELECT EXISTS (SELECT 1 FROM pg_available_extensions WHERE name = 'vector')"
    )).scalar()
    if available:
        return
    raise RuntimeError(
        "pgvector is not available on this PostgreSQL server, and the Helix "
        "lineage cannot be applied without it.\n"
        "\n"
        "WHY IT IS REQUIRED: `helix_concept_embeddings.embedding vector(1536)` "
        "is the finding aid the whole retrieval path seeds from. `vector` is a "
        "TYPE from the extension, so the column cannot be created — this is not "
        "a soft dependency that degrades.\n"
        "\n"
        "  · Linux/macOS:  install postgresql-<ver>-pgvector, then "
        "CREATE EXTENSION vector;\n"
        "  · Windows:      there is no official binary for PG18. Use the "
        "compose stack, which runs pgvector/pgvector:pg16 --\n"
        "                  docker compose -f deploy/compose/docker-compose.dev.yml "
        "--profile helix up\n"
        "  · Managed:      most providers ship it; it may need enabling in the "
        "console first.\n"
        "\n"
        "Nothing was applied. The database is unchanged."
    )


def _require_safe_roles() -> None:
    """The four roles must exist, and none may carry BYPASSRLS.

    Checked BEFORE the DDL rather than after, because `helix_apply_tenancy()`
    grants to these roles: a missing one fails the whole revision half-applied,
    and a BYPASSRLS one succeeds while making every policy this lineage is
    about to create decorative. The second is the dangerous case -- it produces
    a database that passes every structural check and isolates nothing.
    """
    from sqlalchemy import text as sqltext

    conn = op.get_bind()
    rows = dict(conn.execute(sqltext(
        "SELECT rolname, rolbypassrls FROM pg_roles WHERE rolname = ANY(:names)"
    ), {"names": list(HELIX_ROLES)}).all())

    missing = [r for r in HELIX_ROLES if r not in rows]
    if missing:
        raise RuntimeError(
            f"These roles do not exist: {missing}. This lineage runs as "
            f"helix_owner and cannot create them -- CREATE ROLE is "
            f"cluster-level and helix_owner has no CREATEROLE. Create them "
            f"with a privileged connection first, either by applying the "
            f"platform lineage (`cd platform/backend && alembic upgrade head`, "
            f"whose 0000_shared_conventions declares all nine) or by running "
            f"`python scripts/bootstrap_db.py <owner-url> --app-password ...`."
        )

    unsafe = sorted(r for r, bypass in rows.items() if bypass)
    if unsafe:
        raise RuntimeError(
            f"{unsafe} carry BYPASSRLS. Every policy this revision is about to "
            f"create would be void for them, and the database would pass every "
            f"structural check while isolating nothing. On Neon this is the "
            f"default for roles created through the Console, API or CLI -- they "
            f"are granted neon_superuser, which carries BYPASSRLS. Recreate "
            f"them with plain SQL and NOBYPASSRLS."
        )


def downgrade() -> None:
    """Drop Helix's contract. The roles stay -- same reasoning as platform's.

    Order matters in reverse: the views read the tables, the reconciler reads
    `helix_retained_relations`, and the domains are used by columns that this
    lineage's later revisions create -- so a downgrade that reaches here has
    already dropped them.
    """
    for view in ("helix_ci_content_in_control_plane", "helix_ci_matviews_present",
                 "helix_ci_non_composite_tenant_fks", "helix_ci_tables_without_grants",
                 "helix_ci_tenant_tables_without_policy",
                 "helix_ci_views_without_security_invoker"):
        op.execute(f"DROP VIEW IF EXISTS {view}")
    for fn, args in [
        ("helix_apply_tenancy", "(regclass)"),
        ("helix_forbid_delete", "(regclass)"),
        ("helix_reconcile_grants", "()"),
        ("helix_current_org", "()"),
        ("helix_current_actor", "()"),
        ("helix_touch_updated_at", "()"),
        # The signature has to match the definition at line 210,
        # `helix_make_immutable(p_table regclass)`. It read
        # `(regclass, text[])` here, which names a function that was never
        # created -- so DROP FUNCTION found nothing to drop and the real one
        # survived a downgrade, leaving a function behind that the next
        # upgrade would then CREATE OR REPLACE over. Silent, because dropping
        # a nonexistent overload with IF EXISTS is not an error.
        ("helix_make_immutable", "(regclass)"),
        ("helix_refuse_mutation", "()"),
        ("helix_canonical_json", "(jsonb)"),
        ("helix_digest_json", "(jsonb)"),
    ]:
        op.execute(f"DROP FUNCTION IF EXISTS {fn}{args} CASCADE")
    op.execute("DROP TABLE IF EXISTS helix_retained_relations")
    op.execute("DROP TABLE IF EXISTS helix_global_control_plane_allowlist")
    for dom in ("helix_certification_t", "helix_data_class_t", "helix_embedding_dim_t",
                "helix_lifecycle_t", "helix_pct_t", "helix_scope_type_t",
                "helix_semver_t", "helix_sensitivity_t", "helix_stage_t"):
        op.execute(f"DROP DOMAIN IF EXISTS {dom}")
