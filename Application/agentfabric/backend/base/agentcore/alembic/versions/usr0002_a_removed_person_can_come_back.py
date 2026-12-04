"""A person deleted from every product can be added back.

Deletion plan U1: removing someone's last role makes the control plane switch them off -- their principal becomes
`deprovisioned` (which sign-in and `/me/orgs` refuse) and their password stops working. Adding them again from the
Admin page writes a new membership through `agentcore_membership_principal`, which found that switched-off principal
and bound the new role to it -- so the person was "added" and still could not sign in.

A new membership is the decision to let them back in, so the function switches the principal (and the password the
removal turned off) back on. Nothing they owned returns: it was handed over or deleted when they left.

Revision ID: usr0002
Revises: usr0001
"""
from __future__ import annotations

import importlib.util
from pathlib import Path

from alembic import op


def _usr0001():
    spec = importlib.util.spec_from_file_location(
        "usr0001", Path(__file__).with_name("usr0001_a_new_user_has_a_person.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


revision = "usr0002"
down_revision = "usr0001"
branch_labels = None
depends_on = None

_PRINCIPAL = """
CREATE OR REPLACE FUNCTION agentcore_membership_principal(
    p_user_id uuid, p_org_id uuid) RETURNS uuid
LANGUAGE plpgsql SECURITY DEFINER SET search_path = public AS $fn$
DECLARE v_person uuid; v_principal uuid; v_email text; v_name text;
BEGIN
    -- `display_name` MUST NOT FALL BACK TO THE ADDRESS (tests/test_user_names.py); NULL is the honest answer.
    v_person := agentcore_user_person(p_user_id);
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
    ELSE
        -- Added back after a removal: on again, password included.
        UPDATE platform_principals SET status = 'active', deprovisioned_at = NULL, updated_at = now()
         WHERE id = v_principal AND status = 'deprovisioned';
        IF FOUND THEN
            UPDATE platform_credentials SET is_active = true, updated_at = now() WHERE person_id = v_person;
        END IF;
    END IF;
    RETURN v_principal;
END $fn$;
"""


def upgrade() -> None:
    op.execute(_PRINCIPAL)


def downgrade() -> None:
    op.execute(_usr0001()._PRINCIPAL)     # usr0001's version, verbatim
