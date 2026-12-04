"""The shared database contract - roles, tenancy functions, reconcilers.

Revision ID: 0000_shared_conventions
Revises: 
Create Date: 2026-08-13

The shared database contract: the nine roles, the revokes, the three grant
reconcilers, the namespace event trigger and the `app_*` tenancy functions.

IT LIVES IN THE PLATFORM LINEAGE BECAUSE THE PLATFORM IS THE SHARED SPINE.
`0001_platform_baseline` calls `app_current_org()` forty-six times and never
defined it; the function came from a SQL pack somebody had to remember to
`psql -f` first, and forgetting produced a database that built cleanly and
then failed every policy at runtime. A prerequisite that is a documented
manual step is a prerequisite that gets skipped.

IT NEEDS A PRIVILEGED CONNECTION. `CREATE ROLE` is cluster-level, and
`platform_app_rw` -- the DSN `env.py` took unconditionally -- owns nothing
and cannot create a role. `env.py` now prefers `PLATFORM_ADMIN_DSN`, exactly
as `app/main.py` already did when it self-migrates, so the lineage is
applied with one credential however it is invoked. That inconsistency was
itself a latent defect: the same revisions, two ways, two roles.

WHY IT ALSO CREATES HELIX'S AND AGENTCORE'S ROLES. `010_roles.sql` declares
all nine in one loop, and it has to: `020_revokes.sql` immediately revokes
across all three namespaces, and a REVOKE naming a role that does not exist
is an error rather than a no-op. Splitting the nine three ways would put an
ordering constraint between three lineages that are deliberately
independent. Creating a role grants nobody anything -- grants are per
namespace, made by the reconcilers, and each product's lineage owns its
own.

**THE SQL BELOW IS VERBATIM.** It was `shared/db-conventions/sql/{010,020,030,040,050}` until
this revision and the bytes are unchanged, so a diff against the old path still
means something. It is embedded as a raw string rather than read from disk at
runtime for the same reason both other baselines are self-contained: a
migration that loads a file cannot be applied from a checkout that does not
have that file, and that is exactly how the previous generation of this lineage
became unrunnable.
"""
from __future__ import annotations

from alembic import op

revision = "0000_shared_conventions"
down_revision = None
branch_labels = None
depends_on = None


SQL_010_ROLES = r"""
-- ===========================================================================
-- 010 · The nine roles.  FND-03.4.
--
-- Runs FIRST, before any product schema. The Helix pack's app_apply_tenancy()
-- issues CREATE POLICY ... TO helix_app_rw, and PostgreSQL resolves role names
-- at policy-creation time -- so a missing role is not a degradation, it is an
-- immediate ERROR on the first of 164 tenant-scoped tables.
--
-- WHY NINE AND NOT ONE
-- --------------------
-- PostgreSQL offers exactly two ways to walk through row-level security:
--
--   1. own the table   -- the owner is exempt from its own policies by default
--   2. rolsuper / rolbypassrls -- unconditional, and FORCE does not close it
--
-- app_apply_tenancy() closes (1) with FORCE ROW LEVEL SECURITY. Nothing closes
-- (2), which is why every role below is NOBYPASSRLS NOSUPERUSER and why the
-- owners are NOLOGIN. The split exists so that no single connection ever holds
-- two powers at once: the role that can change structure cannot log in, and
-- the role that logs in can neither change structure nor bypass the rules.
--
-- WHY THIS FILE REPLACES THE PACK'S OWN ROLE BLOCK
-- ------------------------------------------------
-- 00_conventions.sql used to open with `IF NOT EXISTS ... CREATE ROLE app_rw`.
-- That guard ADOPTS a pre-existing role rather than failing. `app_rw`,
-- `app_secrets` and `app_ro` are cluster-level names and generic enough that
-- something else may already hold them -- and if the adopted role carries
-- BYPASSRLS, all 164 policies are void while the load reports success.
--
-- Two changes fix it: product-prefixed names (collision becomes unlikely) and
-- the guard below (collision becomes loud).
-- ===========================================================================

DO $$
DECLARE
  r         record;
  existing  pg_roles%ROWTYPE;
BEGIN
  FOR r IN
    SELECT * FROM (VALUES
      -- role                     can_login   why it exists
      ('platform_owner',          false),  -- owns platform_*; deploys only
      ('platform_app_rw',         true ),  -- every control-plane request
      ('platform_app_secrets',    true ),  -- the only reader of secret material
      ('platform_app_ro',         true ),  -- dashboards / BI
      ('helix_owner',             false),  -- owns helix_*; deploys only
      ('helix_app_rw',            true ),  -- every Helix request
      ('helix_app_secrets',       true ),  -- connector credential decrypt
      ('helix_app_ro',            true ),  -- dashboards / BI
      ('agentcore_app',           true )   -- see the note at the foot of this file
    ) AS t(rolname, can_login)
  LOOP
    SELECT * INTO existing FROM pg_roles WHERE rolname = r.rolname;

    IF NOT FOUND THEN
      EXECUTE format(
        'CREATE ROLE %I %s NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE',
        r.rolname,
        CASE WHEN r.can_login THEN 'LOGIN' ELSE 'NOLOGIN' END);
      RAISE NOTICE 'created role %', r.rolname;
      CONTINUE;
    END IF;

    -- The role already exists. Adopt it ONLY after proving it is not a
    -- hostile squatter. Every branch below aborts the transaction: a name
    -- collision on a security principal is not something to paper over.

    IF existing.rolsuper THEN
      RAISE EXCEPTION
        'role % already exists and is SUPERUSER. Adopting it would void every '
        'RLS policy in this database while every check still reads as correct. '
        'Rename the pre-existing role or drop it; do not grant it to the app.',
        r.rolname USING ERRCODE = '42501';
    END IF;

    IF existing.rolbypassrls THEN
      RAISE EXCEPTION
        'role % already exists with BYPASSRLS. Same consequence as SUPERUSER: '
        'tenant isolation becomes decorative. Refusing to adopt.',
        r.rolname USING ERRCODE = '42501';
    END IF;

    -- A NOLOGIN owner that has acquired LOGIN is the specific hole this design
    -- exists to close -- it puts an owner's table-dropping rights behind a
    -- password. Loud, not repaired: something granted it, and that wants finding.
    IF existing.rolcanlogin <> r.can_login THEN
      RAISE EXCEPTION
        'role % has rolcanlogin=%, expected %. An owner that can log in defeats '
        'the owner/app split. Investigate what granted it before proceeding.',
        r.rolname, existing.rolcanlogin, r.can_login USING ERRCODE = '42501';
    END IF;

    RAISE NOTICE 'role % already present and safe to adopt', r.rolname;
  END LOOP;
END $$;

-- ---------------------------------------------------------------------------
-- The owners must be reachable by whoever runs migrations, via SET ROLE.
-- Membership, not login: the owner still has no password and no login path.
-- CURRENT_USER here is the deploying role -- in dev the bootstrap superuser,
-- in production the migration principal.
-- ---------------------------------------------------------------------------
DO $$
BEGIN
  EXECUTE format('GRANT platform_owner TO %I', CURRENT_USER);
  EXECUTE format('GRANT helix_owner    TO %I', CURRENT_USER);
EXCEPTION WHEN insufficient_privilege THEN
  -- ROLES ARE CLUSTER-LEVEL, so they outlive any database and may already
  -- exist -- created by a different principal, on a different day, for a
  -- different database on the same server. Granting a role requires ADMIN
  -- OPTION on it, which the creator gets and nobody else does. So a second
  -- deployment by a second admin lands here:
  --
  --   ERROR: permission denied to grant role "platform_owner"
  --
  -- That is NOT a reason to abandon the load. The membership only matters for
  -- `SET ROLE platform_owner` during a deploy; every other statement in this
  -- pack, and every migration, runs as the deploying role itself. Failing the
  -- whole file here means a fresh database gets no conventions at all because
  -- of a grant it did not need -- which is a far worse outcome, and was
  -- observed: a NOSUPERUSER CREATEROLE principal could create every role and
  -- still could not finish this file.
  RAISE NOTICE 'could not grant the owner roles to % (they exist and belong to '
               'someone else). Continuing: this only affects SET ROLE during a '
               'deploy. Grant them from the role that created them if a deploy '
               'needs to own objects as platform_owner.', CURRENT_USER;
END $$;

-- ---------------------------------------------------------------------------
-- agentcore_app is deliberately the exception, and it is safe.
--
-- AgentCore runs its migrations from inside the application process at boot
-- (services/database/utils.py:16-35 -- create_db_and_tables, then
-- check_schema_health, then run_migrations), so its connection genuinely needs
-- DDL rights on agentcore_*. It will own its own tables. There is no separate
-- agentcore_owner because there is no separate deploy step to be one.
--
-- That costs nothing, because the owner/app split exists to protect RLS and
-- AgentCore has no RLS policies. Only two properties matter for this role:
--
--   * NOSUPERUSER NOBYPASSRLS -- so it cannot read Helix's tenant rows
--   * no grants at all on helix_* or platform_*  (020_revokes.sql)
--
-- Owning its own tables is irrelevant to both.
--
-- OPEN: decision 001 has not been answered. The only checked-in evidence says
-- AgentCore connects as `postgres`, the cluster superuser. If production
-- matches, creating this role is not enough -- the connection string must
-- actually be changed to use it. Creating the role is the prerequisite, not
-- the remediation.
-- ---------------------------------------------------------------------------

"""

SQL_020_REVOKES = r"""
-- ===========================================================================
-- 020 · Take away what PostgreSQL grants by default.  FND-03.4.
--
-- Everything here is a REVOKE or a narrow GRANT. Nothing creates an object.
--
-- The theme: PostgreSQL's defaults are permissive because they predate
-- multi-tenant databases. Left alone, the PUBLIC pseudo-role -- which every
-- role is a member of, including all nine of ours -- can create objects in
-- `public` and connect to the database. In a single database holding three
-- products that is the difference between a namespace boundary and a naming
-- convention.
-- ===========================================================================

-- ---------------------------------------------------------------------------
-- 1 · Nobody creates in `public` except the three roles that should.
--
-- PostgreSQL 15+ already revokes this by default, so on a virgin PG16 this is
-- a no-op. It is written anyway because dev databases get restored from older
-- dumps, and because "it is the default" is not a control -- the moment
-- someone runs GRANT CREATE ON SCHEMA public TO PUBLIC to unblock themselves,
-- re-running this file puts it back. A default you never assert is a default
-- you find out about later.
-- ---------------------------------------------------------------------------
REVOKE CREATE ON SCHEMA public FROM PUBLIC;

GRANT USAGE  ON SCHEMA public TO platform_owner, platform_app_rw,
                                 platform_app_secrets, platform_app_ro,
                                 helix_owner, helix_app_rw,
                                 helix_app_secrets, helix_app_ro,
                                 agentcore_app;

-- CREATE goes only to the roles that run migrations. agentcore_app is here
-- because AgentCore migrates from inside the app process at boot -- see the
-- note at the foot of 010_roles.sql.
GRANT CREATE ON SCHEMA public TO platform_owner, helix_owner, agentcore_app;

-- ---------------------------------------------------------------------------
-- 2 · Connecting is a privilege, not a default.
--
-- The two NOLOGIN owners are deliberately absent: they cannot connect anyway,
-- and granting CONNECT to a role that cannot log in reads as an oversight to
-- the next person to audit this.
-- ---------------------------------------------------------------------------
DO $$
BEGIN
  EXECUTE format('REVOKE CONNECT ON DATABASE %I FROM PUBLIC', current_database());
  EXECUTE format(
    'GRANT CONNECT ON DATABASE %I TO platform_app_rw, platform_app_secrets, '
    'platform_app_ro, helix_app_rw, helix_app_secrets, helix_app_ro, agentcore_app',
    current_database());
END $$;

-- ---------------------------------------------------------------------------
-- 3 · Sequences follow their tables.
--
-- A role with INSERT on a table and no USAGE on its sequence gets
-- `permission denied for sequence` on the first insert -- a failure that looks
-- like a bug in the application. Sequences have no exceptions, so a default
-- privilege is the right tool here.
--
-- DELIBERATELY NOT DONE FOR TABLES. A blanket
--   ALTER DEFAULT PRIVILEGES ... GRANT SELECT ON TABLES TO helix_app_rw
-- would be silent and unconditional, and the table grants have exceptions --
-- secret_versions revokes ALL from app_rw and grants back a column list. A
-- default privilege cannot express an exception, so a future secret-bearing
-- table would silently receive full grants and nobody would see it happen.
-- Table grants go through 030_reconcilers.sql, which can skip.
-- ---------------------------------------------------------------------------
ALTER DEFAULT PRIVILEGES FOR ROLE platform_owner IN SCHEMA public
  GRANT USAGE, SELECT ON SEQUENCES TO platform_app_rw, platform_app_secrets;
ALTER DEFAULT PRIVILEGES FOR ROLE platform_owner IN SCHEMA public
  GRANT SELECT ON SEQUENCES TO platform_app_ro;

ALTER DEFAULT PRIVILEGES FOR ROLE helix_owner IN SCHEMA public
  GRANT USAGE, SELECT ON SEQUENCES TO helix_app_rw, helix_app_secrets;
ALTER DEFAULT PRIVILEGES FOR ROLE helix_owner IN SCHEMA public
  GRANT SELECT ON SEQUENCES TO helix_app_ro;

-- ---------------------------------------------------------------------------
-- 4 · The cross-product denial, asserted rather than assumed.
--
-- There is no REVOKE to write here: PostgreSQL grants no table privileges by
-- default, so helix_app_rw starts with nothing on platform_* and vice versa.
-- The risk is not the default, it is drift -- a convenience GRANT during an
-- incident that nobody removes afterwards.
--
-- So this asserts instead. It is also the exact query the condition tests run,
-- kept here so a manual `psql -f` catches the same thing CI does.
-- ---------------------------------------------------------------------------
DO $$
DECLARE leak record; n int := 0;
BEGIN
  FOR leak IN
    SELECT grantee, table_name, privilege_type
      FROM information_schema.role_table_grants
     WHERE table_schema = 'public'
       AND grantee <> 'PUBLIC'
       AND (
         -- a helix role holding anything on platform_* or agentcore_*
         (grantee LIKE 'helix\_%'     AND (table_name LIKE 'platform\_%'  OR
                                           table_name LIKE 'agentcore\_%'))
         -- a platform role holding anything on helix_* or agentcore_*
      OR (grantee LIKE 'platform\_%'  AND (table_name LIKE 'helix\_%'     OR
                                           table_name LIKE 'agentcore\_%'))
         -- agentcore holding anything outside its own namespace
      OR (grantee = 'agentcore_app'   AND (table_name LIKE 'helix\_%'     OR
                                           table_name LIKE 'platform\_%'))
       )
  LOOP
    RAISE WARNING 'cross-product grant: % holds % on %',
      leak.grantee, leak.privilege_type, leak.table_name;
    n := n + 1;
  END LOOP;

  IF n > 0 THEN
    RAISE EXCEPTION
      '% cross-product grant(s) found. One database with three prefixes only '
      'holds while these stay at zero.', n USING ERRCODE = '42501';
  END IF;
END $$;

"""

SQL_030_RECONCILERS = r"""
-- ===========================================================================
-- 030 · Grant reconcilers.  FND-03.4.
--
-- Three functions, one per namespace. Each walks its own prefix and makes
-- ownership and grants match the rule -- so a migration that adds a table and
-- forgets the GRANT cannot silently ship a table the application cannot read.
--
-- Run at the END of every migration, after the DDL. They are idempotent and
-- cheap, so running them when nothing changed costs a catalogue scan.
--
-- WHY A FUNCTION AND NOT A CHECKED-IN TABLE LIST
-- ----------------------------------------------
-- FND-03.4 as written needs shared/db-conventions/agentcore_tables.txt -- a
-- hand-maintained file of 69 names -- because AgentCore's tables were to stay
-- unprefixed, and "every unprefixed table in public" would sweep in whatever
-- an operator left behind.
--
-- Decision 008 renamed them, so the prefix IS the list. `LIKE 'agentcore\_%'`
-- is exact and cannot drift. The file is not created. This is the clearest
-- place the rename pays for itself; see docs/decisions/008.
--
-- WHAT THEY DELIBERATELY DO NOT TOUCH
-- -----------------------------------
-- Any table carrying a column-level ACL is skipped entirely. platform_
-- secret_versions revokes ALL from app_rw and grants back a list of eleven
-- metadata columns -- deliberately excluding ciphertext, wrapped_dek and
-- nonce. A blanket `GRANT SELECT ON <table>` would silently widen that back to
-- every column and undo the one control that makes "the application cannot
-- read secret material" a database fact.
--
-- The skip is detected from the catalogue (pg_attribute.attacl IS NOT NULL),
-- not from a list of table names, so it covers secret-bearing tables that do
-- not exist yet.
-- ===========================================================================

CREATE OR REPLACE FUNCTION app_reconcile_namespace(
  p_prefix text,
  p_owner  text,
  p_rw     text,
  p_ro     text,
  p_secrets text DEFAULT NULL
) RETURNS int
LANGUAGE plpgsql AS $$
DECLARE
  t         record;
  seq       text;
  n         int := 0;
  has_colacl boolean;
  is_immutable boolean;
  writes    text;
BEGIN
  FOR t IN
    SELECT c.oid, c.relname
      FROM pg_class c
      JOIN pg_namespace ns ON ns.oid = c.relnamespace
     WHERE ns.nspname = 'public'
       AND c.relkind IN ('r','p')                  -- tables and partitioned tables
       AND c.relname LIKE p_prefix || '\_%'
     ORDER BY c.relname
  LOOP
    -- Ownership first: the grants below are only issuable by the owner.
    EXECUTE format('ALTER TABLE public.%I OWNER TO %I', t.relname, p_owner);

    SELECT EXISTS (
      SELECT 1 FROM pg_attribute a
       WHERE a.attrelid = t.oid AND a.attnum > 0
         AND NOT a.attisdropped AND a.attacl IS NOT NULL
    ) INTO has_colacl;

    IF has_colacl THEN
      -- Deliberately narrowed by hand. Leave it exactly as it is.
      RAISE NOTICE 'reconcile: skipping % (column-level ACL present)', t.relname;
      CONTINUE;
    END IF;

    -- AND NOT UPDATE/DELETE ON AN IMMUTABLE TABLE. app_make_immutable() does
    -- two things: REVOKE UPDATE, DELETE, TRUNCATE from the rw role, and
    -- install a BEFORE UPDATE OR DELETE trigger that raises. A blanket
    -- `GRANT ... UPDATE, DELETE` here runs AFTER that revoke -- the schema
    -- files call app_make_immutable(), then load_schema.sh reconciles -- and
    -- hands both privileges straight back.
    --
    -- The trigger still refuses the statement, so the guarantee held. But it
    -- held on ONE mechanism where the design specifies two, and the loss was
    -- invisible: nothing failed, and no ci_* view looks at privileges. That is
    -- exactly the shape of 6.3.7's "immutability losses" -- a control that
    -- still reads as present while half of it has been undone.
    --
    -- Detected from the catalogue via the trigger's function, not from a list
    -- of table names, so it covers immutable tables that do not exist yet.
    -- A PARTITION INHERITS ITS PARENT'S VERDICT. app_make_immutable() attaches
    -- the refusing trigger to the PARENT, and a partition created afterwards
    -- carries neither that trigger nor the parent's REVOKE -- it starts with an
    -- empty ACL. So without the pg_inherits arm this loop is the first thing
    -- ever to grant UPDATE and DELETE on a partition of an immutable table,
    -- including every partition of the ledger.
    --
    -- Latent today: nothing in the repo calls app_ensure_partitions() yet. It
    -- arms itself the moment partitions are provisioned, which has to happen
    -- before any of those tables can accept a single row.
    SELECT EXISTS (
      SELECT 1 FROM pg_trigger tg
        JOIN pg_proc p ON p.oid = tg.tgfoid
       WHERE tg.tgrelid IN (t.oid,
               (SELECT i.inhparent FROM pg_inherits i WHERE i.inhrelid = t.oid))
         AND NOT tg.tgisinternal
         AND p.proname = 'app_refuse_mutation'
    ) INTO is_immutable;

    -- The loop only ever GRANTs, so a database already reconciled with
    -- partitions present would not converge on its own.
    IF is_immutable THEN
      EXECUTE format('REVOKE UPDATE, DELETE, TRUNCATE ON public.%I FROM %I',
                     t.relname, p_rw);
    END IF;

    writes := CASE WHEN is_immutable THEN 'SELECT, INSERT'
                   ELSE 'SELECT, INSERT, UPDATE, DELETE' END;
    EXECUTE format('GRANT %s ON public.%I TO %I', writes, t.relname, p_rw);

    -- AND ITS SEQUENCES. A role with INSERT on a bigserial table and no USAGE
    -- on its sequence gets `permission denied for sequence` on the first
    -- insert -- a failure that reads like an application bug.
    --
    -- 020_revokes.sql sets ALTER DEFAULT PRIVILEGES for sequences, but default
    -- privileges only apply to objects created BY THE NAMED ROLE afterwards.
    -- Anything created by a bootstrap superuser, or before the default was
    -- set, is missed. That is the entire reason this reconciler exists, and
    -- sequences were the half of it that was not covered.
    --
    -- Found by the approval engine failing on platform_jobs, whose id is a
    -- bigserial. Every other bigserial table in the namespace had the same
    -- latent problem and no test had reached one.
    FOR seq IN
      SELECT s.relname
        FROM pg_class s
        JOIN pg_depend d  ON d.objid = s.oid AND d.deptype = 'a'
        JOIN pg_class tb  ON tb.oid = d.refobjid
       WHERE s.relkind = 'S' AND tb.oid = t.oid
    LOOP
      EXECUTE format('GRANT USAGE, SELECT ON SEQUENCE public.%I TO %I', seq, p_rw);
      IF p_ro IS NOT NULL THEN
        EXECUTE format('GRANT SELECT ON SEQUENCE public.%I TO %I', seq, p_ro);
      END IF;
      IF p_secrets IS NOT NULL THEN
        EXECUTE format('GRANT USAGE, SELECT ON SEQUENCE public.%I TO %I', seq, p_secrets);
      END IF;
    END LOOP;
    IF p_ro IS NOT NULL THEN
      EXECUTE format('GRANT SELECT ON public.%I TO %I', t.relname, p_ro);
    END IF;
    IF p_secrets IS NOT NULL THEN
      EXECUTE format('GRANT SELECT ON public.%I TO %I', t.relname, p_secrets);
    END IF;

    n := n + 1;
  END LOOP;

  RETURN n;
END $$;

COMMENT ON FUNCTION app_reconcile_namespace(text,text,text,text,text) IS
  'Shared body of the three reconcilers. Skips any table carrying a column-level ACL.';


CREATE OR REPLACE FUNCTION platform_reconcile_grants() RETURNS int
LANGUAGE sql AS $$
  SELECT app_reconcile_namespace('platform', 'platform_owner',
                                 'platform_app_rw', 'platform_app_ro',
                                 'platform_app_secrets');
$$;

-- helix_reconcile_grants() IS DELIBERATELY NOT DEFINED HERE ANY MORE.
--
-- It used to be the same one-line delegation to app_reconcile_namespace() that
-- its platform_ and agentcore_ siblings above still are. That was correct when
-- Helix had no conventions of its own. It does now: `00_conventions.sql` ships
-- a plpgsql implementation that is RETENTION-AWARE — it consults
-- `helix_retained_relations` and, for a table listed there, grants
-- SELECT/INSERT/UPDATE and then explicitly REVOKEs DELETE.
--
-- THE FILES LOAD 00 → 010 → … → 050, SO THIS ONE RAN SECOND AND WON. Both
-- definitions load without error, the later CREATE OR REPLACE silently
-- replaced the specific implementation with the generic one, and the result
-- was a database where `helix_concepts` and `helix_edges` are DELETE-able by
-- the application role — the exact property migration 0001_graph_foundation
-- revokes DELETE to establish. Nothing would have raised: the grant is simply
-- wider than intended, and retention becomes a convention again instead of a
-- privilege.
--
-- Deleting the stub rather than reordering the files is the smaller fix, and
-- it puts the definition in the one place that also owns the table it reads.
-- `tests/test_db_conditions.py::test_no_conventions_function_is_defined_twice`
-- fails if any function in this pack acquires a second definition.

-- AgentCore has no owner/app split and no read-only role: it migrates from
-- inside the application process, so the one role both owns and uses the
-- tables. Safe, because the split protects RLS and AgentCore has none.
-- The GRANTs are a no-op for an owner; issued anyway so that the day AgentCore
-- does gain a separate owner, this function already does the right thing.
CREATE OR REPLACE FUNCTION agentcore_reconcile_grants() RETURNS int
LANGUAGE sql AS $$
  SELECT app_reconcile_namespace('agentcore', 'agentcore_app',
                                 'agentcore_app', NULL, NULL);
$$;

"""

SQL_040_NAMESPACE_GUARD = r"""
-- ===========================================================================
-- 040 · Namespace ownership guard.  FND-03.4.
--
-- An event trigger that refuses a CREATE TABLE whose name does not match the
-- namespace of the role creating it. helix_owner cannot create a platform_
-- table; platform_owner cannot create a helix_ one; neither can create an
-- unprefixed table at all.
--
-- WHY A TRIGGER RATHER THAN A CI CHECK
-- ------------------------------------
-- scripts/check_table_names.py (guard 7.7.5) catches an unprefixed table on
-- the next CI run. This catches it in the migration that creates it, inside
-- the transaction, so the migration rolls back and the table never exists.
-- The two are complementary: CI covers what reaches the repository, the
-- trigger covers what reaches a database -- including a psql session that no
-- CI job will ever see.
--
-- Under FND-03 as written this trigger could not guard AgentCore at all: it
-- matches on prefix, and AgentCore was to keep unprefixed names. Decision 008
-- is what makes all three namespaces guardable by the same mechanism.
--
-- THE ESCAPE HATCH, AND WHY IT IS DELIBERATE
-- ------------------------------------------
-- Enforcement applies only when the creating role is one of the three known
-- owners. A superuser doing maintenance, an extension creating its own
-- catalogue tables, a restore -- none are blocked. Fail-closed here would
-- brick admin access to the database, which is a worse failure than the one
-- being prevented. The deploy path is what needs guarding, and the deploy path
-- always runs as one of the three.
-- ===========================================================================

CREATE OR REPLACE FUNCTION guard_namespace_ownership() RETURNS event_trigger
LANGUAGE plpgsql AS $$
DECLARE
  obj      record;
  expected text;
  relname  text;
BEGIN
  expected := CASE current_user
                WHEN 'platform_owner' THEN 'platform_'
                WHEN 'helix_owner'    THEN 'helix_'
                WHEN 'agentcore_app'  THEN 'agentcore_'
                ELSE NULL
              END;

  IF expected IS NULL THEN
    RETURN;                    -- not a namespace owner; see the escape hatch note
  END IF;

  FOR obj IN
    SELECT * FROM pg_event_trigger_ddl_commands()
     WHERE object_type IN ('table', 'table partition')
       AND schema_name = 'public'
  LOOP
    -- object_identity is 'public.some_table'; take the part after the dot.
    relname := split_part(obj.object_identity, '.', 2);

    IF relname NOT LIKE expected || '%' THEN
      RAISE EXCEPTION
        'role % may only create tables named %*, but created %',
        current_user, expected, relname
        USING ERRCODE = '42501',
              HINT = 'Every table in public carries agentcore_, platform_ or '
                     'helix_. There is no unprefixed namespace. See '
                     'docs/decisions/008 and CONTRIBUTING.md LOAD-BEARING 1.';
    END IF;
  END LOOP;
END $$;

COMMENT ON FUNCTION guard_namespace_ownership() IS
  'Event trigger body: a namespace owner may only create tables under its own prefix.';

-- CREATE EVENT TRIGGER has no OR REPLACE, so drop first for idempotence.
DROP EVENT TRIGGER IF EXISTS guard_namespace_ownership_trg;
CREATE EVENT TRIGGER guard_namespace_ownership_trg
  ON ddl_command_end
  WHEN TAG IN ('CREATE TABLE', 'CREATE TABLE AS', 'ALTER TABLE')
  EXECUTE FUNCTION guard_namespace_ownership();

-- ALTER TABLE is in the tag list on purpose: without it, `CREATE TABLE
-- helix_x` followed by `ALTER TABLE helix_x RENAME TO platform_x` walks
-- straight around the guard. pg_event_trigger_ddl_commands() reports the
-- post-rename identity, so the second statement is what gets rejected.

"""

SQL_050_TENANCY = r"""
-- ===========================================================================
-- 050 · Tenancy accessors and the apply/immutability helpers.  FND-03.4.
--
-- These moved out of helix/core/sql_source/00_conventions.sql. They had to:
-- files 01 and 02 of the pack now carry the platform_ prefix, so the helper
-- that grants to "app_rw" is serving two products and can no longer name one
-- role. It derives the role set from the table's prefix instead.
--
-- Load order: after 010_roles (the roles must exist to be granted to),
-- before any product pack (the packs call these).
-- ===========================================================================

-- ---------------------------------------------------------------------------
-- 1 · Tenant context.  FAIL-CLOSED, and that is the entire point.
--
-- Set per transaction by the application:
--     SELECT set_config('app.org_id', $1, true);
--
-- Session-level SET is prohibited -- transaction pooling is the reference
-- deployment, and a session variable outlives the checkout, so request N+1
-- inherits request N's tenant. Literal SET LOCAL is prohibited too: it forces
-- string interpolation on the one statement that defines the tenancy boundary.
--
-- Returning NULL when unset would be the dangerous choice. Every policy reads
-- `org_id = app_current_org()`, and `org_id = NULL` is NULL, not false -- so a
-- missing tenant context would return zero rows on SELECT and look like an
-- empty account rather than a bug, while a WITH CHECK would reject writes with
-- an error nobody can trace back to its cause. Raising names the fault at the
-- point it happens.
-- ---------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION app_current_org() RETURNS uuid
LANGUAGE plpgsql STABLE PARALLEL SAFE AS $$
DECLARE v text := current_setting('app.org_id', true);
BEGIN
  IF v IS NULL OR v = '' THEN
    RAISE EXCEPTION 'tenant context not set'
      USING ERRCODE = '28000',
            HINT = 'The connection must issue '
                   'SELECT set_config(''app.org_id'', <uuid>, true) '
                   'inside the transaction before touching a tenant table.';
  END IF;
  RETURN v::uuid;
END $$;

-- Actor context, used by history and ledger triggers.
-- NULL is legal here and deliberately so: the system acts without an actor.
CREATE OR REPLACE FUNCTION app_current_actor() RETURNS uuid
LANGUAGE sql STABLE PARALLEL SAFE AS $$
  SELECT NULLIF(current_setting('app.actor_id', true), '')::uuid
$$;

-- ---------------------------------------------------------------------------
-- 2 · Which roles own a table, derived from its prefix.
--
-- The prefix->role mapping lives here and nowhere else. Everything below calls
-- this rather than naming a role, so adding a fourth product is one branch.
--
-- agentcore_ is rejected rather than mapped. AgentCore has no RLS policies and
-- no org_id column; calling app_apply_tenancy on one of its tables would mean
-- somebody has misunderstood something, and a silent no-op would let them keep
-- believing it.
-- ---------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION app_roles_for(
  p_table regclass,
  OUT rw text, OUT secrets text, OUT ro text
) LANGUAGE plpgsql STABLE AS $$
DECLARE rel text;
BEGIN
  SELECT c.relname INTO rel FROM pg_class c WHERE c.oid = p_table;

  IF rel LIKE 'platform\_%' THEN
    rw := 'platform_app_rw'; secrets := 'platform_app_secrets'; ro := 'platform_app_ro';
  ELSIF rel LIKE 'helix\_%' THEN
    rw := 'helix_app_rw';    secrets := 'helix_app_secrets';    ro := 'helix_app_ro';
  ELSIF rel LIKE 'agentcore\_%' THEN
    RAISE EXCEPTION
      'app_roles_for(%): AgentCore tables carry no tenancy. They have no '
      'org_id and no policies -- this call is a mistake, not a no-op.', rel
      USING ERRCODE = '42P16';
  ELSE
    RAISE EXCEPTION
      'app_roles_for(%): table has no product prefix. Every table in public '
      'carries agentcore_, platform_ or helix_.', rel
      USING ERRCODE = '42P16';
  END IF;
END $$;

-- ---------------------------------------------------------------------------
-- 3 · Apply tenancy to one table.
-- ---------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION app_apply_tenancy(p_table regclass) RETURNS void
LANGUAGE plpgsql AS $$
DECLARE r record;
BEGIN
  SELECT * INTO r FROM app_roles_for(p_table);

  EXECUTE format('ALTER TABLE %s ENABLE ROW LEVEL SECURITY', p_table);

  -- FORCE is mandatory. Without it PostgreSQL exempts the table OWNER from its
  -- own policies, so anything connecting as owner has no isolation at all
  -- while appearing fully configured. FORCE closes that hole; nothing closes
  -- rolsuper or rolbypassrls, which is why 010_roles refuses to adopt a role
  -- carrying either.
  EXECUTE format('ALTER TABLE %s FORCE ROW LEVEL SECURITY', p_table);

  -- Dropped first so the function is re-runnable. CREATE POLICY has no
  -- OR REPLACE, and a reconciler that fails on its second run is a reconciler
  -- nobody runs.
  EXECUTE format('DROP POLICY IF EXISTS tenant_isolation ON %s', p_table);
  EXECUTE format($f$
    CREATE POLICY tenant_isolation ON %s TO %I, %I, %I
      USING      (org_id = app_current_org())
      WITH CHECK (org_id = app_current_org())
  $f$, p_table, r.rw, r.secrets, r.ro);

  -- NOT WHERE A COLUMN-LEVEL ACL WAS HAND-NARROWED.
  --
  -- secret_versions REVOKEs ALL from app_rw and grants back eleven metadata
  -- columns, deliberately excluding ciphertext, wrapped_dek and nonce. That
  -- split is the control that makes "the application cannot read secret
  -- material" a database fact. These two lines used to run AFTER it -- the
  -- split is at file 02's secrets section, the app_apply_tenancy() call is in
  -- the block at the end of the same file -- and a table-level GRANT makes the
  -- column list unreachable: PostgreSQL satisfies the privilege check from the
  -- table grant first and never consults pg_attribute.attacl.
  --
  -- The column ACLs are not erased, which is precisely why nothing noticed.
  -- They stay in the catalogue, so 030_reconcilers.sql still reports
  -- "skipping (column-level ACL present)" and the control reads as fully
  -- present while granting app_rw SELECT, INSERT, UPDATE and DELETE on the
  -- ciphertext -- and app_ro, a role the REVOKE never even named, SELECT.
  --
  -- Every guard written for this defended the RECONCILER path. Nothing
  -- defended this one, which widens the grant first, inside the schema file.
  -- Same rule, same catalogue test as 030_reconcilers.sql, so it also covers
  -- secret-bearing tables that do not exist yet.
  --
  -- RLS, FORCE and the policy above still apply. Only the grants are skipped.
  IF EXISTS (SELECT 1 FROM pg_attribute a
              WHERE a.attrelid = p_table AND a.attnum > 0
                AND NOT a.attisdropped AND a.attacl IS NOT NULL) THEN
    RAISE NOTICE 'apply_tenancy: % keeps its hand-narrowed column grants', p_table;
  ELSE
    EXECUTE format('GRANT SELECT, INSERT, UPDATE, DELETE ON %s TO %I', p_table, r.rw);
    EXECUTE format('GRANT SELECT ON %s TO %I', p_table, r.ro);
  END IF;
END $$;

-- ---------------------------------------------------------------------------
-- 4 · Immutability.  Doc 09 §3.4.
--
-- Two independent mechanisms, because a revoked privilege can be re-granted by
-- an operator and a trigger can be disabled by one -- but doing both leaves a
-- trail in two places.
-- ---------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION app_refuse_mutation() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
  RAISE EXCEPTION 'relation % is append-only and immutable', TG_TABLE_NAME
    USING ERRCODE = '42501';
END $$;

CREATE OR REPLACE FUNCTION app_make_immutable(p_table regclass) RETURNS void
LANGUAGE plpgsql AS $$
DECLARE
  r              record;
  is_partitioned boolean;
  trg            text := 'trg_immutable_' || replace(p_table::text, '.', '_');
BEGIN
  SELECT * INTO r FROM app_roles_for(p_table);
  SELECT relkind = 'p' INTO is_partitioned FROM pg_class WHERE oid = p_table;

  EXECUTE format('REVOKE UPDATE, DELETE, TRUNCATE ON %s FROM %I', p_table, r.rw);

  EXECUTE format('DROP TRIGGER IF EXISTS %I ON %s', trg, p_table);

  -- TRUNCATE triggers are not supported on partitioned tables, so the trigger
  -- is narrowed there. TRUNCATE is still blocked by the REVOKE above and by
  -- the fact that the app role does not own the relation.
  IF is_partitioned THEN
    EXECUTE format($f$
      CREATE TRIGGER %I BEFORE UPDATE OR DELETE ON %s
        FOR EACH STATEMENT EXECUTE FUNCTION app_refuse_mutation()
    $f$, trg, p_table);
  ELSE
    EXECUTE format($f$
      CREATE TRIGGER %I BEFORE UPDATE OR DELETE OR TRUNCATE ON %s
        FOR EACH STATEMENT EXECUTE FUNCTION app_refuse_mutation()
    $f$, trg, p_table);
  END IF;
END $$;

-- updated_at maintenance
CREATE OR REPLACE FUNCTION app_touch_updated_at() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN NEW.updated_at := now(); RETURN NEW; END $$;

"""


def upgrade() -> None:
    """Apply the five in their load order. The order is load-bearing.

    `020_revokes.sql` revokes from roles `010_roles.sql` creates, and
    `050_tenancy.sql` calls functions `030_reconcilers.sql` defines. This is
    the same order the `for f in shared/db-conventions/sql/*.sql` loop produced,
    which is why the constants keep their numeric names.
    """
    # THE EXTENSIONS COME FIRST, AND THEY BELONG HERE RATHER THAN IN HELIX.
    #
    # They were created only by Helix's `0000_helix_conventions` -- but this
    # lineage runs BEFORE Helix on a fresh database, and `0001_platform_
    # baseline` already needs `citext`. So a dropped-and-recreated database
    # (extensions are per-database; DROP DATABASE takes them with it) failed
    # here with `type "citext" does not exist`, the platform lineage never
    # landed, and AgentCore then refused to migrate because
    # `platform_organizations` was absent -- an error three services away from
    # its cause. Creating them in the first migration of the first lineage is
    # what makes "drop the database and start the services" work again with no
    # manual step in front of it.
    #
    # `IF NOT EXISTS` throughout, so this is a no-op on every database that
    # already has them -- which is every existing one. Helix's own copy stays
    # where it is: it is idempotent too, and Helix must still be installable
    # against a database this lineage has not touched.
    for _ext in ("citext", "pgcrypto", "ltree", "pg_trgm", "btree_gin", "vector"):
        op.execute(f"CREATE EXTENSION IF NOT EXISTS {_ext}")

    op.execute(SQL_010_ROLES)
    op.execute(SQL_020_REVOKES)
    op.execute(SQL_030_RECONCILERS)
    op.execute(SQL_040_NAMESPACE_GUARD)
    op.execute(SQL_050_TENANCY)


def downgrade() -> None:
    """Drop what this created, EXCEPT the roles.

    A role is cluster-level and may own objects in databases this migration
    knows nothing about. `DROP ROLE` on one that owns anything fails, and
    dropping one another database is using is a far bigger blast radius than a
    schema downgrade should ever have. So the functions and the event trigger
    go and the roles stay -- stated here rather than left as a silent
    asymmetry, because a downgrade that quietly does less than its upgrade is
    how a rollback rehearsal reports success it has not earned.
    """
    op.execute("DROP EVENT TRIGGER IF EXISTS guard_namespace_ownership_trg")
    for fn, args in (
        ('guard_namespace_ownership', '()'),
        ('app_reconcile_namespace', '(text, text, text, text, text)'),
        ('platform_reconcile_grants', '()'),
        ('agentcore_reconcile_grants', '()'),
        ('app_apply_tenancy', '(regclass)'),
        ('app_roles_for', '(text)'),
        ('app_current_org', '()'),
        ('app_current_actor', '()'),
        ('app_touch_updated_at', '()'),
        ('app_make_immutable', '(regclass, text[])'),
        ('app_refuse_mutation', '()'),
    ):
        op.execute("DROP FUNCTION IF EXISTS " + fn + args + " CASCADE")
