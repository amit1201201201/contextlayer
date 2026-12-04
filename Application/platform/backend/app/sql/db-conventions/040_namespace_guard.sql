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
