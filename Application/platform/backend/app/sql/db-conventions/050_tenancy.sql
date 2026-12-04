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
