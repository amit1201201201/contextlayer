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
