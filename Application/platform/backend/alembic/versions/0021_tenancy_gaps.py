"""close two tenancy gaps the smoke test found by executing, not by reading

Revision ID: 0021_tenancy_gaps
Revises: 0020_task_slots_to_helix
Create Date: 2026-08-13

DEFECT-4 · THREE TENANT TABLES HAD NO ROW SECURITY AT ALL.

`platform_org_kms_keys`, `platform_org_quotas` and `platform_publishers` each
carry `org_id NOT NULL`, and each had RLS disabled with zero policies. The
other sixteen org-scoped `platform_` tables are `ENABLE` + `FORCE` with a
policy; these three were simply missing from the baseline's list.

Proven by execution rather than by reading the DDL. As `platform_app_rw`, with
the tenant context set to one organisation::

    SELECT set_config('app.org_id', '<org A>', false);
    SELECT count(*) FROM platform_org_quotas;   -->  2      -- BOTH tenants

`platform_org_kms_keys` holds per-organisation key references, so this was a
cross-tenant read of the thing that names each customer's keys.

ENABLE alone would not have been enough. Without FORCE, PostgreSQL exempts the
table OWNER from its own policies -- so a table can be fully configured, pass
an "is RLS on?" check, and have no isolation for the connection that matters.

DEFECT-5 · SIGNUP WAS IMPOSSIBLE AS THE PRODUCTION ROLE.

`platform_persons` deliberately had NO `org_id`: a person exists before they
belong to anywhere, which is what makes self-service signup possible at all.
But two of its three policies resolved through
`platform_principals.org_id = app_current_org()`, and `app_current_org()`
RAISES when the tenant context is unset -- fail-closed, by design.

A raising policy fails the whole statement even though the sibling permissive
policy `person_definer_resolves` is `true`: PostgreSQL evaluates the quals, and
an exception inside one is not something `OR` can rescue. So signup -- the one
path where no organisation exists yet -- could never read or insert a person.

Measured three ways on one query, which is what makes the diagnosis certain:

    postgres (SUPERUSER),     no context  ->  works   (RLS bypassed entirely)
    platform_app_rw,          no context  ->  ERROR: tenant context not set
    platform_app_rw,          context set ->  works

Every previous test of this path ran as `postgres`. That is decision 001
stated as a fact rather than a risk: connect as the role the design intends
and the platform cannot create its first account.

THE FIX IS A NULLABLE COLUMN AND A NULL-TOLERANT POLICY, not a wider grant.
`org_id` is added so a person CAN be tenant-scoped, and left nullable so one
does not have to be. The policies gain `org_id IS NULL` -- a person nobody has
placed yet is visible without a context -- and read the org through a
NON-RAISING accessor, so an unset context narrows the answer instead of
destroying the statement.
"""
from __future__ import annotations

from alembic import op

revision = "0021_tenancy_gaps"
down_revision = "0020_task_slots_to_helix"
branch_labels = None
depends_on = None

#: DEFECT-4. Each carries org_id NOT NULL and had neither RLS nor a policy.
UNPROTECTED = ("platform_org_kms_keys", "platform_org_quotas", "platform_publishers")


def upgrade() -> None:
    # ---------------------------------------------------------------- #
    #  DEFECT-4 · the three tables that had no row security
    # ---------------------------------------------------------------- #
    # app_apply_tenancy() does ENABLE + FORCE + the policy + the grants in one
    # place, which is why it exists -- re-typing the four statements per table
    # is how three of them came to be missed in the first place.
    for table in UNPROTECTED:
        op.execute(f"SELECT app_apply_tenancy('{table}'::regclass)")

    # ---------------------------------------------------------------- #
    #  DEFECT-5 · platform_persons
    # ---------------------------------------------------------------- #
    op.execute("ALTER TABLE platform_persons ADD COLUMN IF NOT EXISTS org_id uuid")
    op.execute(
        "COMMENT ON COLUMN platform_persons.org_id IS "
        "'NULLABLE ON PURPOSE. A person exists before they belong anywhere -- "
        "that is what makes self-service signup possible. NULL means "
        "not yet placed, and the row is then readable without a tenant "
        "context; set it and the person becomes tenant-scoped.'"
    )

    # A NON-RAISING reader of the tenant context.
    #
    # app_current_org() raises when unset, and that is right for a table whose
    # every row belongs to somebody. It is wrong inside a policy on a table
    # where a row may legitimately belong to nobody yet: the raise takes the
    # whole statement down instead of narrowing the result.
    #
    # SECURITY INVOKER (the default) and STABLE, so it is inlinable and cannot
    # be used to widen anyone's view -- it reads a setting, nothing more.
    op.execute("""
        CREATE OR REPLACE FUNCTION app_current_org_or_null() RETURNS uuid
        LANGUAGE plpgsql STABLE AS $$
        DECLARE v text;
        BEGIN
          v := current_setting('app.org_id', true);   -- true = do not error
          IF v IS NULL OR v = '' THEN RETURN NULL; END IF;
          RETURN v::uuid;
        EXCEPTION WHEN invalid_text_representation THEN
          -- A malformed setting is not a licence to see everything. Behave as
          -- though no context were set, which the policies read as "only rows
          -- nobody has claimed".
          RETURN NULL;
        END $$
    """)

    for name, cmd in (("person_readable_through_membership", "SELECT"),
                      ("person_updatable_through_membership", "UPDATE")):
        op.execute(f"DROP POLICY IF EXISTS {name} ON platform_persons")
        using = """(
               org_id IS NULL
            OR org_id = app_current_org_or_null()
            OR id IN (SELECT p.person_id FROM platform_principals p
                       WHERE p.org_id = app_current_org_or_null()
                         AND p.person_id IS NOT NULL)
        )"""
        if cmd == "SELECT":
            op.execute(f"CREATE POLICY {name} ON platform_persons "
                       f"FOR SELECT USING {using}")
        else:
            op.execute(f"CREATE POLICY {name} ON platform_persons "
                       f"FOR UPDATE USING {using} WITH CHECK {using}")

    # An INSERT policy, which there was none of. Signup inserts a person with
    # no org; anything else must name the org it is acting in.
    op.execute("DROP POLICY IF EXISTS person_insertable ON platform_persons")
    op.execute("""
        CREATE POLICY person_insertable ON platform_persons FOR INSERT
        WITH CHECK (org_id IS NULL OR org_id = app_current_org_or_null())
    """)

    _assert(UNPROTECTED)


def _assert(tables) -> None:
    """Refuse to report success over a boundary that is not actually there.

    A migration that counts its own tenant tables and raises beats any static
    check about the same thing -- this repository's own record says so, and it
    is why both other baselines end this way.
    """
    from sqlalchemy import text as sqltext

    conn = op.get_bind()
    bad = conn.execute(sqltext("""
        SELECT c.relname
          FROM pg_class c
          JOIN pg_namespace n ON n.oid = c.relnamespace
         WHERE n.nspname = 'public'
           AND c.relkind IN ('r','p')
           AND c.relname = ANY(:names)
           AND (NOT c.relrowsecurity OR NOT c.relforcerowsecurity
                OR (SELECT count(*) FROM pg_policy p WHERE p.polrelid = c.oid) = 0)
    """), {"names": list(tables)}).scalars().all()
    if bad:
        raise RuntimeError(
            f"These tables still lack ENABLE+FORCE row security or a policy: "
            f"{bad}. app_apply_tenancy() did not take effect, and the "
            f"cross-tenant read this revision exists to close is still open."
        )

    # And the whole namespace, not just the three -- a fourth must not appear.
    leaks = conn.execute(sqltext("""
        SELECT c.relname
          FROM pg_class c
          JOIN pg_namespace n ON n.oid = c.relnamespace
          JOIN pg_attribute a ON a.attrelid = c.oid AND a.attname = 'org_id'
                             AND a.attnum > 0 AND NOT a.attisdropped
         WHERE n.nspname = 'public' AND c.relkind IN ('r','p')
           AND c.relname LIKE 'platform\\_%' AND NOT c.relforcerowsecurity
    """)).scalars().all()
    if leaks:
        raise RuntimeError(
            f"{len(leaks)} platform_ table(s) carry org_id without FORCE row "
            f"security: {leaks}. Every one is readable across tenants by the "
            f"application role."
        )


def downgrade() -> None:
    op.execute("DROP POLICY IF EXISTS person_insertable ON platform_persons")
    for name in ("person_readable_through_membership",
                 "person_updatable_through_membership"):
        op.execute(f"DROP POLICY IF EXISTS {name} ON platform_persons")
    # Restored to the RAISING accessor, which is what they had. This
    # reinstates DEFECT-5 -- stated rather than silently improved, because a
    # downgrade that keeps the fix is not a downgrade.
    op.execute("""
        CREATE POLICY person_readable_through_membership ON platform_persons
        FOR SELECT USING (id IN (
            SELECT p.person_id FROM platform_principals p
             WHERE p.org_id = app_current_org() AND p.person_id IS NOT NULL))
    """)
    op.execute("""
        CREATE POLICY person_updatable_through_membership ON platform_persons
        FOR UPDATE USING (id IN (
            SELECT p.person_id FROM platform_principals p
             WHERE p.org_id = app_current_org() AND p.person_id IS NOT NULL))
    """)
    op.execute("ALTER TABLE platform_persons DROP COLUMN IF EXISTS org_id")
    op.execute("DROP FUNCTION IF EXISTS app_current_org_or_null()")
    for table in UNPROTECTED:
        op.execute(f"ALTER TABLE {table} NO FORCE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} DISABLE ROW LEVEL SECURITY")
