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

-- helix_reconcile_grants() IS DELIBERATELY NOT DEFINED HERE.
--
-- It used to be the same one-line delegation to app_reconcile_namespace() that
-- its platform_ and agentcore_ siblings above still are. That was correct when
-- Helix had no conventions of its own. It does now: Context Helix ships a
-- RETENTION-AWARE plpgsql implementation -- it consults
-- `helix_retained_relations` and, for a table listed there, grants
-- SELECT/INSERT/UPDATE and then explicitly REVOKEs DELETE -- as migration
-- `contextlayer/core/alembic/versions/20260805_0000_helix_conventions.py`.
--
-- TWO DEFINITIONS OF ONE FUNCTION IS NOT A CONFLICT, IT IS A RACE. Both are
-- `CREATE OR REPLACE`, PostgreSQL raises nothing, and whichever is applied
-- LAST wins. These two are now applied by different processes at different
-- times -- this file by the control plane's app/bootstrap.py at its boot, the
-- other by `alembic upgrade head` in contextlayer/core -- so which one a given
-- database ends up with depends on deployment order.
--
-- The wrong outcome is silent and unsafe: the generic version grants DELETE on
-- `helix_concepts` and `helix_edges` to the application role, which is exactly
-- the property migration 0001_graph_foundation revokes DELETE to establish.
-- Retention stops being a privilege and goes back to being a convention.
--
-- `tests/test_db_conditions.py::test_no_conventions_function_is_defined_twice`
-- scans BOTH locations and fails if this stub returns.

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
