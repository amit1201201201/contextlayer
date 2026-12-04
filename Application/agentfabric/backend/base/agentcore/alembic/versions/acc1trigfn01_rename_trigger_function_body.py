"""DECO-ACCEPT - the rename moved the trigger and left its function behind.

Revision ID: acc1trigfn01
Revises: e2f3a4b5c6d7
Create Date: 2026-08-07

CREATING AN AGENT RAISED UndefinedTable.

    POST /api/agents/  ->  500
    (psycopg.errors.UndefinedTable) relation "project" does not exist
    QUERY: UPDATE project SET updated_at = CURRENT_TIMESTAMP WHERE id = ...

`touch_project_updated_at_from_agent()` is fired AFTER INSERT OR UPDATE OR
DELETE on the agent table (p0q1r2s3t4u5). The Phase 6 rename moved every table
to agentcore_*, and the TRIGGER moved with its table -- pg_trigger records it
against agentcore_agent, so anything looking for triggers found it exactly
where it should be. The FUNCTION BODY is an opaque string to Postgres and to
every reflection tool, and it still said `UPDATE project`.

That is the same trap HANDOVER.md §6 records from the other direction: "a
trigger definition reflects, its function does not". There it cost a migration
that would not build; here it cost every agent write on a project.

Nothing static could see it. The model layer does not parse plpgsql, the
schema snapshot compares tables and columns, and check_table_refs.py skips
alembic/versions/ -- correctly, since historical migrations must keep naming
what existed when they ran. This one is different only because its text
outlives it inside the database. Found by creating an agent.

CREATE OR REPLACE, so it is safe on a database where the function already
exists and safe on one built from empty; the trigger itself is untouched
because it is already attached to the right table.
"""

from alembic import op

revision = "acc1trigfn01"
down_revision = "e2f3a4b5c6d7"
branch_labels = None
depends_on = None


def _body(project_table: str) -> str:
    return f"""
CREATE OR REPLACE FUNCTION touch_project_updated_at_from_agent()
RETURNS TRIGGER AS $$
BEGIN
    IF TG_OP = 'INSERT' THEN
        IF NEW.project_id IS NOT NULL THEN
            UPDATE {project_table} SET updated_at = CURRENT_TIMESTAMP WHERE id = NEW.project_id;
        END IF;
        RETURN NEW;
    ELSIF TG_OP = 'DELETE' THEN
        IF OLD.project_id IS NOT NULL THEN
            UPDATE {project_table} SET updated_at = CURRENT_TIMESTAMP WHERE id = OLD.project_id;
        END IF;
        RETURN OLD;
    ELSIF TG_OP = 'UPDATE' THEN
        IF NEW.project_id IS DISTINCT FROM OLD.project_id THEN
            IF OLD.project_id IS NOT NULL THEN
                UPDATE {project_table} SET updated_at = CURRENT_TIMESTAMP WHERE id = OLD.project_id;
            END IF;
            IF NEW.project_id IS NOT NULL THEN
                UPDATE {project_table} SET updated_at = CURRENT_TIMESTAMP WHERE id = NEW.project_id;
            END IF;
        ELSIF NEW.project_id IS NOT NULL THEN
            UPDATE {project_table} SET updated_at = CURRENT_TIMESTAMP WHERE id = NEW.project_id;
        END IF;
        RETURN NEW;
    END IF;

    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
"""


# Every function whose body still names a pre-rename table. Asserted rather
# than trusted: this migration fixes the one that was found, and then refuses
# to report success while another is still in there. A second one would fail
# the same way, on some other write path, for however long it took someone to
# hit it.
_STALE_BODIES = """
SELECT p.proname
FROM pg_proc p
JOIN pg_namespace n ON n.oid = p.pronamespace
WHERE n.nspname = 'public'
  AND p.prolang = (SELECT oid FROM pg_language WHERE lanname = 'plpgsql')
  AND pg_get_functiondef(p.oid) ~*
      '(FROM|JOIN|INTO|UPDATE|DELETE FROM)[[:space:]]+(agent|project|user|organization|department|conversation|transaction|vertex_build|model_registry|role|permission|file|folder|message)[^_a-zA-Z0-9]'
"""


def upgrade() -> None:
    op.execute(_body("agentcore_project"))

    stale = [r[0] for r in op.get_bind().exec_driver_sql(_STALE_BODIES).fetchall()]
    if stale:
        msg = ("plpgsql function bodies still name pre-rename tables, so the "
               "write paths that fire them will raise UndefinedTable: "
               f"{sorted(stale)}")
        raise RuntimeError(msg)


def downgrade() -> None:
    # The pre-rename name, which is what this revision existed to correct.
    # Restoring it re-breaks agent writes; that is what downgrading to before
    # the fix means.
    op.execute(_body("project"))
