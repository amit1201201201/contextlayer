"""A type key is immutable, because a frozen version renders it live.

**F8.** `helix_node_type_registry` and `helix_edge_type_registry` are the two
inputs to a served bundle that no pinning mechanism reaches. They have no
temporal columns and no per-revision ids, so neither the timestamp nor the
membership tables can freeze them — and the exporter reads them LIVE::

    SELECT ..., nt.key AS node_type
      FROM helix_concepts c
      JOIN helix_node_type_registry nt ON nt.id = c.node_type_id

so the `type:` in every frozen bundle is whatever the registry says *today*.
Rename `Entity` to `BusinessEntity` and every version ever frozen quietly
starts rendering the new word — including ones somebody approved and promoted.
The same holds for `helix_edge_type_registry.key`, which is the relationship
verb a bundle asserts.

**Two ways to fix that, and the cheap one is right here.**

Making both tables bitemporal would work and costs two more supersede-on-write
paths, two more member tables and a rule for reading them. It buys the ability
to rename a type *and* have old versions keep the old word — which nobody has
asked for, and which would make two bundles disagree about what an `Entity` is.

Forbidding the rename costs one trigger and makes the question moot. A key
that never changes cannot change what a frozen version renders.

**Only `key` is frozen.** `label`, `description`, `template`,
`allowed_relationships` and the rest stay editable, because none of them reach
the bundle — the exporter selects `key` and nothing else from either registry.
That is the distinction that makes this liveable: renaming *for display* is
the change people actually want, and it is still allowed.

**Why a trigger rather than application code.** The rule has to hold for every
writer — a migration, a script, psql, a future service — not only for the one
API that happens to have the check today. A CHECK constraint cannot express it
because it cannot see the old value.

**The escape hatch is deliberate.** A future migration may genuinely need to
correct a key (a typo in a builtin shipped to nobody). It sets
``helix.allow_type_rename`` for its own transaction, which is explicit, local
and visible in the migration that did it — as opposed to dropping the trigger,
which is what a developer does when the only alternative is dropping the
trigger.

Revision ID: 0065_type_key_is_immutable
Revises: 0064_version_records_contents
"""
from alembic import op

revision = "0065_type_key_is_immutable"
down_revision = "0064_version_records_contents"
branch_labels = None
depends_on = None

_FN = """
CREATE OR REPLACE FUNCTION helix_assert_type_key_immutable()
RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF NEW.key IS DISTINCT FROM OLD.key THEN
    -- The deliberate exit, for a migration correcting a key on purpose.
    -- `true` on current_setting() makes a missing setting NULL rather than an
    -- error, so the ordinary path does not depend on anything being set.
    IF coalesce(current_setting('helix.allow_type_rename', true), 'off') = 'on' THEN
      RETURN NEW;
    END IF;
    RAISE EXCEPTION
      'the key of a % is immutable: % -> %. A served bundle renders this key '
      'live, so renaming it would change what every frozen version already '
      'shipped. Add a new type and move concepts to it, or set '
      'helix.allow_type_rename in a migration that means to do this.',
      TG_TABLE_NAME, OLD.key, NEW.key
      USING ERRCODE = 'check_violation';
  END IF;
  RETURN NEW;
END;
$$;
"""


def upgrade() -> None:
    op.execute(_FN)
    for table in ("helix_node_type_registry", "helix_edge_type_registry"):
        op.execute(f"DROP TRIGGER IF EXISTS {table}_key_immutable ON {table}")
        op.execute(
            f"""
            CREATE TRIGGER {table}_key_immutable
              BEFORE UPDATE OF key ON {table}
              FOR EACH ROW EXECUTE FUNCTION helix_assert_type_key_immutable()
            """
        )
    # No `helix_reconcile_grants()`: no table or column is created here, and a
    # trigger inherits the privileges of the table it guards.


def downgrade() -> None:
    for table in ("helix_node_type_registry", "helix_edge_type_registry"):
        op.execute(f"DROP TRIGGER IF EXISTS {table}_key_immutable ON {table}")
    op.execute("DROP FUNCTION IF EXISTS helix_assert_type_key_immutable()")
