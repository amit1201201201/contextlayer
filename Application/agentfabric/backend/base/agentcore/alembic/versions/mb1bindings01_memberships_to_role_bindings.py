"""record AgentCore memberships as control-plane role bindings

Revision ID: mb1bindings01
Revises: ro1droprole01
Create Date: 2026-08-21

WHAT THIS DOES AND DOES NOT DO. It projects every active row of
`agentcore_user_organization_membership` and
`agentcore_user_department_membership` onto `platform_role_bindings`, so the
control plane can finally answer "who administers this scope". It does NOT drop
the membership tables: 106 select/join sites across 58 AgentCore modules still
read them, and each one gates what somebody can see. Those move separately.

WHY THIS IS WORTH DOING ON ITS OWN. There were ZERO AgentCore bindings in the
estate -- every binding belonged to Helix. So `dept_admin.resolve()`, which the
department cutover made the only source of a department's admin, returned None
for everybody, and `scopes_administered_by()` returned nothing for everyone.
The cutover removed the column and nothing was ever written in its place. This
migration writes it.

THE THREE ROWS, and what each becomes:

    org membership   super_admin       @ pwc      -> scope_type 'org',
                                                    scope_path org.pwc
    org membership   department_admin  @ pwc      -> scope_type 'org'
    dept membership  department_admin  @ HR       -> scope_type 'workspace',
                                                    scope_path org.pwc.hr

`role_id` NEEDS NO TRANSLATION, which is why this migration sits after
ro1droprole01 rather than in the platform lineage: that migration already
rewrote every membership's `role_id` to the matching `platform_roles.id`. A
platform-lineage migration would run FIRST on a fresh database, when those
columns still held `agentcore_role` ids, and would bind the wrong roles.

THE ORG SCOPE PATH IS DERIVED, NOT REBUILT. `subpath(unit.scope_path, 0, 2)`
takes `org.pwc` from `org.pwc.hr`. Re-deriving it from the organisation's name
would mean copying `_ltree_label`'s slug rules into SQL, and the two would
drift the first time a name contained something the copy did not handle.

RLS IS FORCED ON ALL THREE TARGET TABLES, and `tenant_isolation` reads
`org_id = app_current_org()`, which raises outside a request. So `app.org_id`
is set per organisation before each write. THIS IS NOT OPTIONAL EVEN THOUGH IT
LOOKS OPTIONAL IN DEVELOPMENT: a superuser BYPASSES row-level security
entirely, so a migration tested as `postgres` passes without the setting and
then fails, or silently writes nothing, under the application role.

A USER WITH NO EMAIL STILL HAS ONE. `agentcore_user.email` is NULL on the
department admin, while `username` holds `miadityas181@gmail.com` -- AgentFabric
wrote the address to one column and not the other. `platform_principals` CHECKs
`principals_human_has_email`, so a human principal cannot be created without it;
`COALESCE(email, username)` recovers it. A row with neither is skipped and
reported rather than guessed at.

IDEMPOTENT THROUGHOUT. Persons, principals and bindings are each matched before
being inserted, so re-running adds nothing. The binding is matched on
(subject, role, scope) with `revoked_at IS NULL`, which is the same key
`grant_department_admin()` uses -- running this and then creating a department
admin through the UI must not stack two grants.
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "mb1bindings01"
down_revision = "ro1droprole01"
branch_labels = None
depends_on = None


# Every membership worth binding, already joined to the scope it names.
# `scope_id` is NULL for an organisation-level grant and the org unit's id for
# a departmental one -- `rb_scoped_kinds_name_a_scope` requires the id whenever
# scope_type is not 'org'.
_ROWS = sa.text("""
    SELECT m.org_id,
           u.id                                   AS user_id,
           COALESCE(u.email, u.username)          AS email,
           u.display_name                         AS display_name,
           u.platform_person_id                   AS person_id,
           m.role_id,
           'org'                                  AS scope_type,
           NULL::uuid                             AS scope_id,
           subpath(root.scope_path, 0, 2)::text   AS scope_path,
           m.invited_by                           AS granted_by_user
      FROM agentcore_user_organization_membership m
      JOIN agentcore_user u ON u.id = m.user_id
      -- ANY unit of the org gives the org's own path; they all share the first
      -- two labels. LIMIT 1 in a lateral keeps it to one row per membership.
      JOIN LATERAL (SELECT ou.scope_path FROM platform_org_units ou
                     WHERE ou.org_id = m.org_id AND ou.scope_path IS NOT NULL
                     ORDER BY nlevel(ou.scope_path), ou.key LIMIT 1) root ON true
     WHERE m.status = 'active'

    UNION ALL

    SELECT m.org_id,
           u.id,
           COALESCE(u.email, u.username),
           u.display_name,
           u.platform_person_id,
           m.role_id,
           'workspace',
           ou.id,
           ou.scope_path::text,
           m.assigned_by
      FROM agentcore_user_department_membership m
      JOIN agentcore_user u ON u.id = m.user_id
      JOIN platform_org_units ou ON ou.id = m.department_id
     WHERE m.status = 'active' AND ou.scope_path IS NOT NULL
""")


def _person_id(conn, row) -> str | None:
    """The platform person for this user, created if the link was never made."""
    if row.person_id:
        return str(row.person_id)
    if not row.email:
        return None

    existing = conn.execute(sa.text(
        # `contact_email` is citext, so the comparison is already
        # case-insensitive; the cast is what stops PostgreSQL refusing the
        # text-versus-citext operator outright.
        "SELECT id FROM platform_persons"
        " WHERE contact_email = CAST(:e AS citext)"
    ), {"e": row.email}).scalar()
    if existing:
        return str(existing)

    # `primary_idp_subject` is NOT NULL with no default. The address is what
    # the identity provider will present, and it is what the control plane's
    # own provisioning path uses for a person it has never seen.
    #
    # TWO BIND PARAMETERS FOR ONE VALUE, deliberately: the same placeholder in
    # a text column and a citext column makes PostgreSQL deduce two types for
    # it and refuse the statement outright ("inconsistent types deduced for
    # parameter $1"). Naming them separately is what keeps the cast local.
    return str(conn.execute(sa.text("""
        INSERT INTO platform_persons (primary_idp_subject, contact_email,
                                      display_name, status)
        VALUES (:subj, CAST(:e AS citext), :n, 'active')
        RETURNING id
    """), {"subj": row.email, "e": row.email,
           # NOT `or row.email`. `display_name` is what the console shows in
           # the people list, and AgentCore's `username` holds the address --
           # so falling back names every person after their own email. NULL is
           # the honest answer, and it is what the control plane's own
           # provisioning path leaves when nobody supplied a name.
           "n": row.display_name}).scalar())


def _principal_id(conn, org_id, person_id, email, display_name) -> str:
    """This person's principal IN THIS ORGANISATION.

    A principal is org-scoped: one human working for two organisations is one
    person with two principals, which is why this is keyed on both.
    """
    existing = conn.execute(sa.text(
        "SELECT id FROM platform_principals"
        " WHERE org_id = :o AND person_id = :p AND type = 'human'"
    ), {"o": str(org_id), "p": person_id}).scalar()
    if existing:
        return str(existing)

    return str(conn.execute(sa.text("""
        INSERT INTO platform_principals (org_id, type, person_id, email,
                                         display_name, status)
        VALUES (:o, 'human', :p, :e, :n, 'active')
        RETURNING id
    """), {"o": str(org_id), "p": person_id, "e": email,
           "n": display_name}).scalar())


def upgrade() -> None:
    conn = op.get_bind()

    if conn.execute(sa.text(
            "SELECT to_regclass('public.agentcore_user_organization_membership')"
    )).scalar() is None:
        return

    rows = conn.execute(_ROWS).all()
    bound = skipped = 0

    for row in rows:
        # PER ORGANISATION, BEFORE EVERY WRITE. See the module docstring: this
        # is what makes the migration work under the application role rather
        # than only under a superuser that bypasses RLS.
        conn.execute(sa.text("SELECT set_config('app.org_id', :o, true)"),
                     {"o": str(row.org_id)})

        person_id = _person_id(conn, row)
        if person_id is None:
            print(f"  SKIPPED user {row.user_id}: no email and no username, so "
                  f"no human principal can be created for it")
            skipped += 1
            continue

        # LINK THE USER TO THE PERSON, or the translation back is impossible.
        #
        # A binding names a PRINCIPAL, and everything in AgentCore speaks in
        # `agentcore_user.id`. `dept_admin.resolve()` walks
        # principal -> person -> agentcore_user to get back, and that last join
        # is on `platform_person_id`. Creating the person without writing this
        # column leaves a binding that resolves to a principal nobody can turn
        # into a user -- an approval routed to an id that fetches None.
        if not row.person_id:
            conn.execute(sa.text(
                "UPDATE agentcore_user SET platform_person_id = CAST(:p AS uuid)"
                " WHERE id = :u AND platform_person_id IS NULL"),
                {"p": person_id, "u": str(row.user_id)})

        principal_id = _principal_id(conn, row.org_id, person_id, row.email,
                                     row.display_name)

        # `granted_by` is NOT NULL for a binding, and every existing binding in
        # the estate points it at a PRINCIPAL. The membership records the
        # granting USER, so it is resolved through that user's person to their
        # principal in the same org. Where the membership names nobody -- the
        # rows AgentCore wrote without an inviter -- the grant is attributed to
        # the subject, which is honest: nothing else is known.
        granted_by = principal_id
        if row.granted_by_user:
            actor = conn.execute(sa.text("""
                SELECT p.id FROM platform_principals p
                  JOIN agentcore_user au ON au.platform_person_id = p.person_id
                 WHERE au.id = :u AND p.org_id = :o
            """), {"u": str(row.granted_by_user), "o": str(row.org_id)}).scalar()
            if actor:
                granted_by = str(actor)

        result = conn.execute(sa.text("""
            INSERT INTO platform_role_bindings
                   (org_id, kind, subject_type, subject_id, role_id,
                    scope_type, scope_id, scope_path, source, granted_by,
                    grant_reason)
            SELECT :o, 'binding', 'user', :subj, :role,
                   :stype, CAST(:sid AS uuid), text2ltree(:path),
                   'manual', :grantor,
                   'AgentCore membership, projected by mb1bindings01'
             WHERE NOT EXISTS (
                   SELECT 1 FROM platform_role_bindings
                    WHERE subject_id = :subj AND role_id = :role
                      AND scope_path = text2ltree(:path)
                      AND revoked_at IS NULL)
        """), {"o": str(row.org_id), "subj": principal_id,
               "role": str(row.role_id), "stype": row.scope_type,
               "sid": str(row.scope_id) if row.scope_id else None,
               "path": row.scope_path, "grantor": granted_by})
        bound += result.rowcount

    print(f"  {bound} binding(s) written from {len(rows)} active membership(s)"
          + (f"; {skipped} skipped" if skipped else ""))


def downgrade() -> None:
    """Remove only the bindings this migration wrote.

    Matched on `grant_reason`, not on subject or scope: a department admin
    granted through the UI after this ran is a real grant somebody made, and
    reversing a backfill must not delete it. The principals and persons stay --
    they are identity records, and other bindings may already reference them.
    """
    op.execute("""
        DELETE FROM platform_role_bindings
         WHERE grant_reason = 'AgentCore membership, projected by mb1bindings01'
    """)
