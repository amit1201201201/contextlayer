"""A new user is a platform person before anything else.

Creating a user from the Admin page failed for EVERY role. mb2dropmemb01 made memberships views over
`platform_role_bindings`, and its INSERT trigger needs the user's platform person to find or create the principal
-- but `POST /users/` only creates the person after its transaction commits, and only when
USERS_CREATE_VIA_CONTROL_PLANE is on. So the org membership raised "agentcore_user … has no platform_person_id", the
route reported it as "An organization with this name already exists", and the page then hid even that behind a
validation error from its fallback lookup.

`agentcore_user_person(user_id)` closes the gap the way mb2dropmemb01 closes the rest: in the database, in the same
transaction, as SECURITY DEFINER. It finds the person by the user's email exactly as the control plane's own sign-in
and sign-up do (`contact_email = email OR primary_idp_subject = email`), creates one the same way when there is none,
and links it to the user. `agentcore_membership_principal` calls it instead of raising, so all eleven membership
writers get it; `POST /users/` calls it right after the user row exists, so the department-admin and Helix grants
that need the person are not skipped.

Revision ID: usr0001
Revises: agentdel0002
"""
from __future__ import annotations

from alembic import op

revision = "usr0001"
down_revision = "agentdel0002"
branch_labels = None
depends_on = None

_PERSON = """
CREATE OR REPLACE FUNCTION agentcore_user_person(p_user_id uuid) RETURNS uuid
LANGUAGE plpgsql SECURITY DEFINER SET search_path = public AS $fn$
DECLARE v_person uuid; v_email text; v_name text;
BEGIN
    SELECT platform_person_id, lower(COALESCE(email, username)), display_name
      INTO v_person, v_email, v_name
      FROM agentcore_user WHERE id = p_user_id;
    IF v_person IS NOT NULL THEN
        RETURN v_person;
    END IF;
    IF v_email IS NULL OR position('@' in v_email) = 0 THEN
        RAISE EXCEPTION 'agentcore_user % has no email address, so no platform person can be found or created '
                        'for it', p_user_id USING ERRCODE = '23503';
    END IF;
    -- The control plane's own rule (sign-in, sign-up, "add a person"), so a person made here is the one they
    -- are recognised as when they sign in.
    SELECT id INTO v_person FROM platform_persons
     WHERE contact_email = v_email::citext OR primary_idp_subject = v_email
     LIMIT 1;
    IF v_person IS NULL THEN
        INSERT INTO platform_persons (primary_idp_subject, display_name, contact_email)
        VALUES (v_email, v_name, v_email::citext)
        RETURNING id INTO v_person;
    END IF;
    UPDATE agentcore_user SET platform_person_id = v_person WHERE id = p_user_id;
    RETURN v_person;
END $fn$;
"""

_PRINCIPAL = """
CREATE OR REPLACE FUNCTION agentcore_membership_principal(
    p_user_id uuid, p_org_id uuid) RETURNS uuid
LANGUAGE plpgsql SECURITY DEFINER SET search_path = public AS $fn$
DECLARE v_person uuid; v_principal uuid; v_email text; v_name text;
BEGIN
    -- `display_name` MUST NOT FALL BACK TO THE ADDRESS (tests/test_user_names.py); NULL is the honest answer.
    v_person := agentcore_user_person(p_user_id);     -- found or created; was: raise when missing
    SELECT COALESCE(u.email, u.username), COALESCE(u.display_name, pe.display_name)
      INTO v_email, v_name
      FROM agentcore_user u
      LEFT JOIN platform_persons pe ON pe.id = v_person
     WHERE u.id = p_user_id;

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
"""

# mb2dropmemb01's function, verbatim, for the downgrade.
_PRINCIPAL_BEFORE = """
CREATE OR REPLACE FUNCTION agentcore_membership_principal(
    p_user_id uuid, p_org_id uuid) RETURNS uuid
LANGUAGE plpgsql SECURITY DEFINER SET search_path = public AS $fn$
DECLARE v_person uuid; v_principal uuid; v_email text; v_name text;
BEGIN
    SELECT u.platform_person_id, COALESCE(u.email, u.username),
           COALESCE(u.display_name, pe.display_name)
      INTO v_person, v_email, v_name
      FROM agentcore_user u
      LEFT JOIN platform_persons pe ON pe.id = u.platform_person_id
     WHERE u.id = p_user_id;

    IF v_person IS NULL THEN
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
"""


def upgrade() -> None:
    op.execute(_PERSON)
    op.execute(_PRINCIPAL)


def downgrade() -> None:
    op.execute(_PRINCIPAL_BEFORE)
    op.execute("DROP FUNCTION IF EXISTS agentcore_user_person(uuid)")
