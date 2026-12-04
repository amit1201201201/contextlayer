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
