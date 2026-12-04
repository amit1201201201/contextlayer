"""replace the membership tables with views over platform_role_bindings

Revision ID: mb2dropmemb01
Revises: mb1bindings01
Create Date: 2026-08-21

`agentcore_user_organization_membership` and
`agentcore_user_department_membership` stop being tables. The same names
become VIEWS over `platform_role_bindings`, so the control plane holds the
only copy of who belongs where and AgentCore reads it under the vocabulary it
already uses.

WHY A VIEW RATHER THAN EIGHTY REWRITES. Eighty select/join sites across
twenty-seven modules read these tables, and every one of them decides what a
person can SEE -- agents, projects, files, models, dashboards. Rewriting
eighty authorisation queries is eighty chances to widen one by accident. The
view leaves all eighty untouched and moves the source underneath them.

WHY THE VIEW MUST BE OWNED BY A SUPERUSER, which is the uncomfortable part
and is stated here rather than discovered later:

    agentcore_app has NO privilege on platform_role_bindings -- not SELECT,
    not INSERT. That is deliberate and tests/test_db_conditions.py asserts it.
    The table also carries FORCE ROW LEVEL SECURITY, whose policy calls
    app_current_org(); that function RAISES when the tenant context is unset,
    as it always is on an AgentCore connection. FORCE binds the table's owner
    too, so platform_owner cannot read it either. Only a BYPASSRLS role can.

So these views are a deliberate, NARROW privileged window: they expose the
membership projection and nothing else, and `agentcore_app` gets SELECT on the
views without gaining anything on the underlying table. This does not weaken
tenant isolation relative to what it replaces -- the tables being dropped had
no row level security at all, so AgentCore's own WHERE clauses were already
the only boundary. It is not a regression; it is the same boundary, now over
data that cannot go stale.

WHAT THIS FIXES, and it is a live hole rather than a tidy-up. `revoke_binding`
is a soft revoke: it sets `revoked_at` and every control-plane read filters on
it. NOTHING propagated that to the membership tables. So an operator could
revoke somebody in the console, be told it succeeded, and AgentFabric would go
on showing that person every agent, project and dashboard indefinitely. A view
over the bindings cannot drift, because there is nothing to drift from.

INSTEAD OF TRIGGERS, because writes have to keep working. Eleven sites insert,
update and delete these rows, and several run inside a transaction that can
roll back -- a department whose admin cannot be recorded must not be created.
An HTTP call to the control plane could not participate in that rollback, so
the translation happens in the database, in the same transaction, through
SECURITY DEFINER functions that carry the privilege AgentCore does not have.

    INSERT  -> find or create the principal, insert a binding at the scope
    UPDATE  -> status leaving 'active'/'accepted' revokes the binding;
               invited_by/assigned_by going NULL clears granted_by
    DELETE  -> delete the binding

A write that cannot be translated RAISES. That is on purpose: a silent no-op
would leave AgentCore believing somebody has access that the control plane
never recorded, which is the failure this whole change exists to remove.
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "mb2dropmemb01"
down_revision = "mb1bindings01"
branch_labels = None
depends_on = None

_ORG_VIEW = "agentcore_user_organization_membership"
_DEPT_VIEW = "agentcore_user_department_membership"


# The organisation's own ltree path is the first two labels of any unit
# beneath it. Derived rather than rebuilt from the organisation's name: the
# slug rules live in `_ltree_label` and a second copy in SQL would drift.
_ORG_SCOPE_PATH = """
    (SELECT subpath(u.scope_path, 0, 2)
       FROM platform_org_units u
      WHERE u.org_id = $1 AND u.scope_path IS NOT NULL
      ORDER BY nlevel(u.scope_path), u.key
      LIMIT 1)
"""


def upgrade() -> None:
    conn = op.get_bind()

    if conn.execute(sa.text(
            f"SELECT to_regclass('public.{_ORG_VIEW}')")).scalar() is None:
        return

    # ALREADY A VIEW? Then this ran. `to_regclass` answers for both, so the
    # relkind is what distinguishes "table still here" from "done".
    kind = conn.execute(sa.text(
        "SELECT relkind FROM pg_class WHERE relname = :n"), {"n": _ORG_VIEW}).scalar()
    if kind == "v":
        return

    # EVERY ROW MUST ALREADY BE A BINDING. mb1bindings01 projected them; if it
    # did not run, or a membership was created afterwards without its mirror,
    # dropping the table would silently remove somebody's access. Counting is
    # cheap and the alternative is unrecoverable.
    missing = conn.execute(sa.text(f"""
        SELECT count(*) FROM {_ORG_VIEW} m
         WHERE m.status IN ('active', 'accepted')
           AND NOT EXISTS (
               SELECT 1 FROM platform_role_bindings b
                 JOIN platform_principals p ON p.id = b.subject_id
                 JOIN agentcore_user u ON u.platform_person_id = p.person_id
                WHERE u.id = m.user_id AND b.org_id = m.org_id
                  AND b.scope_type = 'org' AND b.revoked_at IS NULL)
    """)).scalar()
    if missing:
        raise RuntimeError(
            f"{missing} active organisation membership(s) have no binding. "
            f"Run mb1bindings01 (it projects them) before replacing the table "
            f"with a view, or those people lose their access silently.")

    # REPAIR WHAT mb1bindings01 WROTE. It created principals and persons with
    # `display_name or email`, so anybody it provisioned is shown in the
    # console's people list as their own address. The trigger below never does
    # this, but the rows it already wrote are still there.
    for table in ("platform_principals", "platform_persons"):
        col = "email" if table == "platform_principals" else "contact_email"
        fixed = conn.execute(sa.text(f"""
            UPDATE {table} SET display_name = NULL
             WHERE display_name IS NOT NULL
               AND lower(display_name) = lower({col}::text)
        """)).rowcount  # noqa: S608 -- identifiers are literals above
        if fixed:
            print(f"  {table}: cleared {fixed} display_name(s) that were the "
                  f"email address")

    op.execute(f"DROP TABLE {_ORG_VIEW}")
    op.execute(f"DROP TABLE {_DEPT_VIEW}")

    # ------------------------------------------------------------------ views
    #
    # `status` is derived, not stored: a binding is live until it is revoked or
    # expires. Callers compare against 'active'/'accepted' and both spellings
    # have to keep meaning what they meant, so live rows report 'active'.
    op.execute(f"""
        CREATE VIEW {_ORG_VIEW} AS
        SELECT b.id                                   AS id,
               u.id                                   AS user_id,
               b.org_id                               AS org_id,
               CASE WHEN b.revoked_at IS NULL
                     AND (b.valid_to IS NULL OR b.valid_to > now())
                    THEN 'active' ELSE 'inactive' END AS status,
               b.role_id                              AS role_id,
               gu.id                                  AS invited_by,
               b.valid_from                           AS accepted_at,
               b.created_at                           AS created_at,
               COALESCE(b.updated_at, b.created_at)   AS updated_at
          FROM platform_role_bindings b
          JOIN platform_roles r      ON r.id = b.role_id AND r.app = 'agentcore'
          JOIN platform_principals p ON p.id = b.subject_id
          JOIN agentcore_user u      ON u.platform_person_id = p.person_id
          LEFT JOIN platform_principals gp ON gp.id = b.granted_by
          LEFT JOIN agentcore_user gu      ON gu.platform_person_id = gp.person_id
         WHERE b.kind = 'binding' AND b.scope_type = 'org'
    """)

    op.execute(f"""
        CREATE VIEW {_DEPT_VIEW} AS
        SELECT b.id                                   AS id,
               u.id                                   AS user_id,
               b.org_id                               AS org_id,
               b.scope_id                             AS department_id,
               CASE WHEN b.revoked_at IS NULL
                     AND (b.valid_to IS NULL OR b.valid_to > now())
                    THEN 'active' ELSE 'inactive' END AS status,
               b.role_id                              AS role_id,
               gu.id                                  AS assigned_by,
               b.valid_from                           AS assigned_at,
               b.created_at                           AS created_at,
               COALESCE(b.updated_at, b.created_at)   AS updated_at
          FROM platform_role_bindings b
          JOIN platform_roles r      ON r.id = b.role_id AND r.app = 'agentcore'
          JOIN platform_principals p ON p.id = b.subject_id
          JOIN agentcore_user u      ON u.platform_person_id = p.person_id
          LEFT JOIN platform_principals gp ON gp.id = b.granted_by
          LEFT JOIN agentcore_user gu      ON gu.platform_person_id = gp.person_id
         WHERE b.kind = 'binding' AND b.scope_type = 'workspace'
           AND b.scope_id IS NOT NULL
    """)

    # ----------------------------------------------------- the write functions
    #
    # SECURITY DEFINER, so they run with the creating role's privilege rather
    # than agentcore_app's -- which is none. That is the whole mechanism: the
    # window is these four functions and the two views, not the table.
    op.execute("""
        CREATE OR REPLACE FUNCTION agentcore_membership_principal(
            p_user_id uuid, p_org_id uuid) RETURNS uuid
        LANGUAGE plpgsql SECURITY DEFINER SET search_path = public AS $fn$
        DECLARE v_person uuid; v_principal uuid; v_email text; v_name text;
        BEGIN
            -- `display_name` MUST NOT FALL BACK TO THE ADDRESS. `username`
            -- holds the email on an AgentCore row, so COALESCE-ing onto it
            -- names every principal after its own address --
            -- tests/test_user_names.py asserts it never is, because that is
            -- what the console then shows an operator in the people list.
            -- NULL is the honest answer when nobody supplied a name; the
            -- control plane's own provisioning path leaves it NULL too.
            SELECT u.platform_person_id, COALESCE(u.email, u.username),
                   COALESCE(u.display_name, pe.display_name)
              INTO v_person, v_email, v_name
              FROM agentcore_user u
              LEFT JOIN platform_persons pe ON pe.id = u.platform_person_id
             WHERE u.id = p_user_id;

            IF v_person IS NULL THEN
                -- A membership for somebody with no platform identity cannot
                -- become a binding. Raising beats inventing one: the caller
                -- learns immediately instead of finding an absent grant later.
                RAISE EXCEPTION
                    'agentcore_user % has no platform_person_id, so no '
                    'principal can be resolved for a membership', p_user_id
                    USING ERRCODE = '23503';
            END IF;

            SELECT id INTO v_principal FROM platform_principals
             WHERE org_id = p_org_id AND person_id = v_person AND type = 'human';

            IF v_principal IS NULL THEN
                INSERT INTO platform_principals
                       (org_id, type, person_id, email, display_name, status)
                VALUES (p_org_id, 'human', v_person, v_email::citext,
                        v_name, 'active')
                RETURNING id INTO v_principal;
            END IF;
            RETURN v_principal;
        END $fn$;
    """)

    op.execute(f"""
        CREATE OR REPLACE FUNCTION {_ORG_VIEW}_ins() RETURNS trigger
        LANGUAGE plpgsql SECURITY DEFINER SET search_path = public AS $fn$
        DECLARE v_principal uuid; v_grantor uuid; v_path ltree;
        BEGIN
            v_principal := agentcore_membership_principal(NEW.user_id, NEW.org_id);

            SELECT subpath(u.scope_path, 0, 2) INTO v_path
              FROM platform_org_units u
             WHERE u.org_id = NEW.org_id AND u.scope_path IS NOT NULL
             ORDER BY nlevel(u.scope_path), u.key LIMIT 1;

            IF v_path IS NULL THEN
                -- A BRAND NEW ORGANISATION HAS NO TREE YET, and a user can be
                -- created in it before its first workspace exists. Refusing
                -- here would break account creation for every new customer,
                -- which the tables this replaces never did.
                --
                -- THE RULE IS `org_slug_from_name` IN tenancy.py, not
                -- `_ltree_label`. The two differ: _ltree_label maps each bad
                -- character to its own underscore, org_slug_from_name then
                -- COLLAPSES runs of them and trims the ends. The control plane
                -- builds `org.<slug>` with the latter, so an organisation
                -- named "Acme  Corp" is org.acme_corp there and would be
                -- org.acme__corp here -- a sibling path, not the same one, and
                -- every binding written under it would resolve against
                -- nothing.
                SELECT text2ltree('org.' || COALESCE(NULLIF(left(trim(both '_' from
                           regexp_replace(
                               regexp_replace(lower(o.name), '[^a-z0-9]', '_', 'g'),
                               '_+', '_', 'g')), 48), ''), 'org'))
                  INTO v_path
                  FROM platform_organizations o WHERE o.id = NEW.org_id;
            END IF;

            IF v_path IS NULL THEN
                RAISE EXCEPTION
                    'organisation % does not exist, so a membership in it '
                    'cannot become a binding', NEW.org_id;
            END IF;

            IF NEW.invited_by IS NOT NULL THEN
                v_grantor := agentcore_membership_principal(NEW.invited_by, NEW.org_id);
            ELSE
                v_grantor := v_principal;   -- granted_by is NOT NULL
            END IF;

            INSERT INTO platform_role_bindings
                   (org_id, kind, subject_type, subject_id, role_id,
                    scope_type, scope_id, scope_path, source, granted_by,
                    grant_reason, valid_from)
            SELECT NEW.org_id, 'binding', 'user', v_principal, NEW.role_id,
                   'org', NULL, v_path, 'manual', v_grantor,
                   'organisation membership, via AgentCore',
                   COALESCE(NEW.accepted_at, now())
             WHERE NOT EXISTS (
                   SELECT 1 FROM platform_role_bindings b
                    WHERE b.subject_id = v_principal AND b.role_id = NEW.role_id
                      AND b.scope_path = v_path AND b.revoked_at IS NULL);
            RETURN NEW;
        END $fn$;
    """)

    op.execute(f"""
        CREATE OR REPLACE FUNCTION {_DEPT_VIEW}_ins() RETURNS trigger
        LANGUAGE plpgsql SECURITY DEFINER SET search_path = public AS $fn$
        DECLARE v_principal uuid; v_grantor uuid; v_path ltree;
        BEGIN
            v_principal := agentcore_membership_principal(NEW.user_id, NEW.org_id);

            SELECT u.scope_path INTO v_path FROM platform_org_units u
             WHERE u.id = NEW.department_id;
            IF v_path IS NULL THEN
                RAISE EXCEPTION
                    'department % has no scope path, so a workspace binding '
                    'has nowhere to sit', NEW.department_id;
            END IF;

            IF NEW.assigned_by IS NOT NULL THEN
                v_grantor := agentcore_membership_principal(NEW.assigned_by, NEW.org_id);
            ELSE
                v_grantor := v_principal;
            END IF;

            INSERT INTO platform_role_bindings
                   (org_id, kind, subject_type, subject_id, role_id,
                    scope_type, scope_id, scope_path, source, granted_by,
                    grant_reason, valid_from)
            SELECT NEW.org_id, 'binding', 'user', v_principal, NEW.role_id,
                   'workspace', NEW.department_id, v_path, 'manual', v_grantor,
                   'department membership, via AgentCore',
                   COALESCE(NEW.assigned_at, now())
             WHERE NOT EXISTS (
                   SELECT 1 FROM platform_role_bindings b
                    WHERE b.subject_id = v_principal AND b.role_id = NEW.role_id
                      AND b.scope_path = v_path AND b.revoked_at IS NULL);
            RETURN NEW;
        END $fn$;
    """)

    # UPDATE and DELETE are the same for both views: the row's `id` IS the
    # binding's id, so neither has to re-resolve anything.
    for view, grantor_col in ((_ORG_VIEW, "invited_by"), (_DEPT_VIEW, "assigned_by")):
        op.execute(f"""
            CREATE OR REPLACE FUNCTION {view}_upd() RETURNS trigger
            LANGUAGE plpgsql SECURITY DEFINER SET search_path = public AS $fn$
            BEGIN
                -- LEAVING 'active'/'accepted' IS A REVOCATION. Soft delete and
                -- the department move both express removal this way.
                IF NEW.status IS DISTINCT FROM OLD.status
                   AND NEW.status NOT IN ('active', 'accepted') THEN
                    UPDATE platform_role_bindings
                       SET revoked_at = COALESCE(revoked_at, now()),
                           updated_at = now()
                     WHERE id = OLD.id;
                ELSIF NEW.status IN ('active', 'accepted')
                      AND OLD.status NOT IN ('active', 'accepted') THEN
                    UPDATE platform_role_bindings
                       SET revoked_at = NULL, updated_at = now()
                     WHERE id = OLD.id;
                END IF;

                -- Anonymising the grantor: hard delete clears it so a removed
                -- user stops being named as the person who granted something.
                IF NEW.{grantor_col} IS NULL AND OLD.{grantor_col} IS NOT NULL THEN
                    UPDATE platform_role_bindings
                       SET granted_by = NULL, updated_at = now()
                     WHERE id = OLD.id;
                END IF;

                IF NEW.role_id IS DISTINCT FROM OLD.role_id THEN
                    UPDATE platform_role_bindings
                       SET role_id = NEW.role_id, updated_at = now()
                     WHERE id = OLD.id;
                END IF;
                RETURN NEW;
            END $fn$;
        """)
        op.execute(f"""
            CREATE OR REPLACE FUNCTION {view}_del() RETURNS trigger
            LANGUAGE plpgsql SECURITY DEFINER SET search_path = public AS $fn$
            BEGIN
                DELETE FROM platform_role_bindings WHERE id = OLD.id;
                RETURN OLD;
            END $fn$;
        """)

    for view in (_ORG_VIEW, _DEPT_VIEW):
        op.execute(f"CREATE TRIGGER {view}_ins_t INSTEAD OF INSERT ON {view} "
                   f"FOR EACH ROW EXECUTE FUNCTION {view}_ins()")
        op.execute(f"CREATE TRIGGER {view}_upd_t INSTEAD OF UPDATE ON {view} "
                   f"FOR EACH ROW EXECUTE FUNCTION {view}_upd()")
        op.execute(f"CREATE TRIGGER {view}_del_t INSTEAD OF DELETE ON {view} "
                   f"FOR EACH ROW EXECUTE FUNCTION {view}_del()")

    # THE GRANT IS ON THE VIEWS ONLY. agentcore_app still holds nothing on
    # platform_role_bindings, platform_principals or platform_persons.
    for view in (_ORG_VIEW, _DEPT_VIEW):
        op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {view} TO agentcore_app")


def downgrade() -> None:
    """Rebuild the tables from the bindings and drop the views.

    The rows come back because the bindings hold them; what does not come back
    is the drift, which is the point of the change being reversed.
    """
    conn = op.get_bind()
    for view in (_ORG_VIEW, _DEPT_VIEW):
        for suffix in ("ins", "upd", "del"):
            op.execute(f"DROP TRIGGER IF EXISTS {view}_{suffix}_t ON {view}")
        op.execute(f"CREATE TABLE {view}_restore AS SELECT * FROM {view}")
        op.execute(f"DROP VIEW {view}")
        op.execute(f"ALTER TABLE {view}_restore RENAME TO {view}")
        for suffix in ("ins", "upd", "del"):
            op.execute(f"DROP FUNCTION IF EXISTS {view}_{suffix}()")
    op.execute("DROP FUNCTION IF EXISTS agentcore_membership_principal(uuid, uuid)")

    for view in (_ORG_VIEW, _DEPT_VIEW):
        conn.execute(sa.text(
            f"ALTER TABLE {view} ADD PRIMARY KEY (id)"))
        op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {view} TO agentcore_app")
