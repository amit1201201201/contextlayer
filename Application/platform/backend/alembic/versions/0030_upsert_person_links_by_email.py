"""platform_upsert_person falls back to contact_email, so SSO stops forking identities

Revision ID: 0030_upsert_person_email_link
Revises: 0029_self_join_enabled
Create Date: 2026-08-26

THE BUG. `platform_upsert_person` matched an existing person ONLY by
`primary_idp_subject`. Password signup (`auth.py:signup`) writes
`primary_idp_subject = email`; Azure SSO and OIDC (`auth.py:azure_sso`,
`oidc.py`) write `primary_idp_subject = <the token's oid/sub claim>` -- a
GUID, never the email. So a person who signed up with a password and then
signed in once with "Continue with Microsoft" got a SECOND, disconnected
`platform_persons` row for the same email: the function found no match on
the oid and fell straight to INSERT.

WHY IT WAS INVISIBLE UNTIL NOW. The fork is silent -- both rows are valid
people, the SSO one just has zero `platform_principals` rows, because org
membership was granted to the FIRST person at signup
(`_self_join_org`/an operator invite) and role bindings key off
`platform_principals.person_id`, not email. Signing in by password kept
working; signing in by SSO afterwards authenticated as a stranger with no
org and no Helix access. Confirmed live: a person created by password
signup on 2026-08-26 had an active principal; the SSO person created three
minutes later, same email, had none.

THE FIX MIRRORS A PATTERN THAT ALREADY EXISTS. `signup()`'s own person
lookup already reads `WHERE contact_email = :e OR primary_idp_subject = :s`
-- the fallback this function was missing. Adding it here closes the same
gap for the three callers that go through the SQL function instead
(`auth.py:azure_sso`, `oidc.py`, `identity.py`'s operator-invite path).

WHEN THE FALLBACK FIRES, THE SUBJECT MOVES onto the matched person rather
than the match being read-only: the person is now known under a new,
durable identity, and the SUBJECT lookup on their next sign-in must find
them next time too, not fork them a third time. Same treatment `signup()`
already gives it in the password path.

NOT FIXING EXISTING FORKS. A person already split into two rows before this
migration stays split -- reconciling those is a data question (which row
keeps the org membership, whether to merge) that a schema migration must
not decide silently for every deployment. That is being done by hand for
the one account this was caught on.
"""
from __future__ import annotations

from alembic import op

revision = "0030_upsert_person_email_link"
down_revision = "0029_self_join_enabled"
branch_labels = None
depends_on = None

_NEW = """
CREATE OR REPLACE FUNCTION public.platform_upsert_person(p_subject text, p_display_name text DEFAULT NULL::text, p_contact_email citext DEFAULT NULL::citext)
 RETURNS uuid
 LANGUAGE plpgsql
 SECURITY DEFINER
 SET search_path TO 'pg_catalog', 'public'
AS $function$
DECLARE v_id uuid;
BEGIN
  IF p_subject IS NULL OR length(trim(p_subject)) = 0 THEN
    RAISE EXCEPTION 'primary_idp_subject is required'
      USING ERRCODE = '22023';
  END IF;

  SELECT id INTO v_id FROM platform_persons WHERE primary_idp_subject = p_subject;
  IF v_id IS NOT NULL THEN
    UPDATE platform_persons
       SET display_name  = COALESCE(p_display_name, display_name),
           contact_email = COALESCE(p_contact_email, contact_email),
           updated_at    = now()
     WHERE id = v_id;
    RETURN v_id;
  END IF;

  -- THE FALLBACK. No person carries this subject yet -- but if one already
  -- carries this email, this is the SAME human arriving under a new
  -- identity provider (password signup, now signing in via SSO; or the
  -- reverse), not a new one. Adopt them: move the subject onto the
  -- existing row so their org membership and role bindings, which are
  -- keyed on this person's id, keep applying.
  IF v_id IS NULL AND p_contact_email IS NOT NULL THEN
    SELECT id INTO v_id FROM platform_persons WHERE contact_email = p_contact_email;
    IF v_id IS NOT NULL THEN
      UPDATE platform_persons
         SET primary_idp_subject = p_subject,
             display_name        = COALESCE(p_display_name, display_name),
             updated_at          = now()
       WHERE id = v_id;
      RETURN v_id;
    END IF;
  END IF;

  INSERT INTO platform_persons (primary_idp_subject, display_name, contact_email)
  VALUES (p_subject, p_display_name, p_contact_email)
  RETURNING id INTO v_id;
  RETURN v_id;
END $function$
"""

_OLD = """
CREATE OR REPLACE FUNCTION public.platform_upsert_person(p_subject text, p_display_name text DEFAULT NULL::text, p_contact_email citext DEFAULT NULL::citext)
 RETURNS uuid
 LANGUAGE plpgsql
 SECURITY DEFINER
 SET search_path TO 'pg_catalog', 'public'
AS $function$
DECLARE v_id uuid;
BEGIN
  IF p_subject IS NULL OR length(trim(p_subject)) = 0 THEN
    RAISE EXCEPTION 'primary_idp_subject is required'
      USING ERRCODE = '22023';
  END IF;

  SELECT id INTO v_id FROM platform_persons WHERE primary_idp_subject = p_subject;
  IF v_id IS NOT NULL THEN
    UPDATE platform_persons
       SET display_name  = COALESCE(p_display_name, display_name),
           contact_email = COALESCE(p_contact_email, contact_email),
           updated_at    = now()
     WHERE id = v_id;
    RETURN v_id;
  END IF;

  INSERT INTO platform_persons (primary_idp_subject, display_name, contact_email)
  VALUES (p_subject, p_display_name, p_contact_email)
  RETURNING id INTO v_id;
  RETURN v_id;
END $function$
"""


def upgrade() -> None:
    op.execute(_NEW)


def downgrade() -> None:
    op.execute(_OLD)
