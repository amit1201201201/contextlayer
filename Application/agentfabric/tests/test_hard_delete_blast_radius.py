"""What deleting one person destroys must be a reviewed decision. DECO-01.4.

    agentfabric/backend/.venv/Scripts/python -m pytest agentcore/tests -q

`hard_delete_user` walks SQLModel.metadata for foreign keys to
agentcore_user.id. A NULLABLE one is set to NULL. A NON-NULLABLE one causes the
WHOLE ROW to be deleted.

The hazard was never that the scan deletes too much. It is that THE SET OF
TABLES IT DELETES FROM WAS DECIDED AT RUNTIME. Add a table with a non-nullable
user FK and the blast radius of deleting a person silently widens -- no code
review, no migration note, no test. The list is now checked in and the scan
refuses anything absent from it.

THE SECOND-ORDER HAZARD, worth stating so triage is never ambiguous:
`hard_delete_user` first walks `Organization.owner_user_id` and
`Department.admin_user_id`, cascading into hard_delete_organization /
hard_delete_department for anything the person owns or administers. SO
DELETING ONE PERSON CAN DESTROY A TENANT. Both organization.owner_user_id and
organization.created_by are NOT NULL FKs to user.id. The only protection is
that org deletion skips `root` and department deletion additionally skips
`super_admin` when cascading into member users.

AND: users are HARD-deleted (api/users.py -- `await session.delete(target_user)`),
a physical row deletion with no tombstone and no deleted_at. Anything assuming
a deleted AgentCore user leaves a resolvable identity behind is wrong today,
which matters for Gate G2's backfill.
"""

from __future__ import annotations

from conftest import requires_agentcore


def _destructive_from_metadata() -> set[tuple[str, str]]:
    """Recompute what the runtime scan would treat as row-deleting."""
    from sqlmodel import SQLModel
    import agentcore.services.database.models  # noqa: F401  -- registers models
    from agentcore.services.database.models.user.model import User

    user_table = User.__tablename__
    out = set()
    for table in SQLModel.metadata.sorted_tables:
        if table.name == user_table:
            continue
        for col in table.c:
            is_user_fk = any(
                fk.column.table.name == user_table and fk.column.name == "id"
                for fk in col.foreign_keys)
            if is_user_fk and not col.nullable:
                out.add((table.name, col.name))
    return out


@requires_agentcore
def test_every_destructive_fk_is_checked_in():
    """THE NET. A new non-nullable user FK must fail here, not in production."""
    from agentcore.services.auth.hard_delete import USER_FK_CASCADE_DELETES

    live = _destructive_from_metadata()
    unlisted = live - set(USER_FK_CASCADE_DELETES)
    assert not unlisted, (
        f"{len(unlisted)} non-nullable foreign key(s) to agentcore_user.id are "
        f"not in USER_FK_CASCADE_DELETES: {sorted(unlisted)}. Deleting a user "
        f"would DELETE ROWS from those tables and nobody has reviewed it. Add "
        f"them deliberately, or make the column nullable.")


#: Cascades the DATABASE no longer enforces, kept because the CODE still
#: performs them.
#:
#: `_destructive_from_metadata()` derives the honest list from the ORM: columns
#: that are non-nullable foreign keys to the user table, where deleting the user
#: must take the row with it. These two are not that any more. When
#: `agentcore_organization` was replaced by the control plane's
#: `platform_organizations`, the ownership columns came across NULLABLE and
#: WITHOUT foreign keys, because AgentCore's model deliberately does not declare
#: FKs into a table it does not own.
#:
#: OPEN QUESTION, WRITTEN DOWN RATHER THAN DECIDED HERE: the cascade is now a
#: choice, not a consequence. Hard-deleting a person still destroys any
#: organisation they own, and nothing in the schema requires that any more --
#: nulling the ownership would satisfy the database equally well and destroy
#: nothing. Changing it is a product decision about what "delete this user"
#: means; this constant makes the discrepancy visible instead of letting one
#: test demand the entries while another demands their removal, which is where
#: this suite was.
POLICY_CASCADES = {
    ("platform_organizations", "owner_user_id"),
    ("platform_organizations", "created_by"),
}


@requires_agentcore
def test_the_list_has_not_gone_stale():
    """The other direction: an entry for a column that no longer exists.

    A stale entry is not dangerous, but it is a lie about the blast radius,
    and it makes the real list harder to read.
    """
    from agentcore.services.auth.hard_delete import USER_FK_CASCADE_DELETES

    live = _destructive_from_metadata()
    stale = set(USER_FK_CASCADE_DELETES) - live - POLICY_CASCADES
    assert not stale, (
        f"USER_FK_CASCADE_DELETES lists {sorted(stale)}, which are no longer "
        f"non-nullable foreign keys to the user table. Remove them, or add "
        f"them to POLICY_CASCADES with the reason.")


@requires_agentcore
def test_the_org_cascade_is_still_recorded():
    """The remaining path from one deletion to a tenant deletion."""
    from agentcore.services.auth.hard_delete import USER_FK_CASCADE_DELETES

    # THE REASON THESE ARE LISTED HAS CHANGED, and the old comment here said
    # something that is no longer true: "both are NOT NULL foreign keys to the
    # user table". On `platform_organizations` they are neither. Checked
    # against the live schema: `created_by` and `owner_user_id` are NULLABLE and
    # carry NO foreign key at all -- AgentCore's model deliberately omits the
    # three FKs to `agentcore_user.id` because the table belongs to the control
    # plane.
    #
    # So the database will neither cascade nor refuse. The entries remain
    # because the CASCADE IS POLICY: hard_delete_user still walks through
    # owner_user_id into hard_delete_organization. They are kept here rather
    # than quietly dropped, because dropping them changes what a deletion
    # destroys, and that is a decision to take deliberately -- see
    # POLICY_CASCADES for the open question.
    for pair in sorted(POLICY_CASCADES):
        assert pair in USER_FK_CASCADE_DELETES, (
            f"{pair} is missing. hard_delete_user cascades through "
            f"owner_user_id into hard_delete_organization, so removing it "
            f"silently changes what deleting a person destroys.")


@requires_agentcore
def test_the_department_cascade_is_gone_and_stays_gone():
    """The blast radius shrank twice, and this pins the second one.

    FIRST: `department.admin_user_id` was a NOT NULL foreign key, so deleting a
    department's admin deleted the DEPARTMENT ROW, and hard_delete_user cascaded
    through it into hard_delete_department -- one person leaving destroyed a
    department. Making the column nullable turned that into a SET NULL.

    SECOND, AND WHY THIS TEST NOW READS DIFFERENTLY: the column and the table
    are both gone. `agentcore_department` was dropped; a department is a
    `platform_org_units` row, and who administers it is an
    `agentcore.department_admin` binding at its scope.

    So the assertion is no longer "the column is nullable" -- there is no
    column, and `SQLModel.metadata.tables["agentcore_department"]` now raises
    KeyError, which is how this test failed when the drop landed. What is worth
    pinning is that nothing put the cascade BACK, in either of the two places it
    could return.
    """
    from agentcore.services.auth.hard_delete import (
        ORG_SCOPED_TABLES, USER_FK_CASCADE_DELETES)
    from sqlmodel import SQLModel
    import agentcore.services.database.models  # noqa: F401

    dropped = [pair for pair in USER_FK_CASCADE_DELETES
               if pair[0] == "agentcore_department"]
    assert not dropped, (
        f"{dropped} names a table that no longer exists. Deleting a user would "
        f"try to cascade into it and fail on the first statement.")

    assert "agentcore_department" not in ORG_SCOPED_TABLES, (
        "deleting an organisation would try to purge a dropped table. Its "
        "scopes are platform_org_units rows and the control plane's to remove.")

    assert "agentcore_department" not in SQLModel.metadata.tables, (
        "the ORM declares a table the database does not have. That is schema "
        "drift, and on this codebase drift ends in "
        "try_downgrade_upgrade_until_success and a service that will not boot.")

    # And the model still resolves -- repointed, not deleted, exactly as
    # Organization was when agentcore_organization went.
    assert SQLModel.metadata.tables["platform_org_units"] is not None

@requires_agentcore
def test_the_scan_refuses_an_unlisted_destructive_column():
    """Prove the guard raises rather than deleting.

    Asserted on the source: reaching the branch needs a live database and a
    real user row, and the property under test is that the code refuses rather
    than proceeds -- which is visible in the control flow.
    """
    import inspect
    from agentcore.services.auth import hard_delete

    src = inspect.getsource(hard_delete.hard_delete_user)
    assert "USER_FK_CASCADE_DELETES" in src, (
        "hard_delete_user no longer consults the checked-in list; the blast "
        "radius is decided at runtime again")
    assert "raise RuntimeError" in src, (
        "an unlisted destructive column must REFUSE. Logging and proceeding "
        "would delete the rows anyway, which is the whole defect.")
    # The refusal must come before the delete, or it refuses nothing.
    assert src.index("USER_FK_CASCADE_DELETES") < src.index("delete(table)"), \
        "the list is consulted after the delete is issued"


@requires_agentcore
def test_org_scoped_list_still_excludes_the_user_table():
    """DECO-01.4.d, ahead of DECO-04.2.

    agentcore_user has no org_id today, so it is correctly absent. The moment
    DECO-04.2 adds user.org_id, a runtime scan would begin issuing
    DELETE FROM agentcore_user WHERE org_id = :org -- unconditionally,
    bypassing the delete_member_users flag and the skip_user_ids set, and
    deleting the acting operator's own row. The list being explicit is what
    prevents that; this test states the reason so the next person does not
    "helpfully" add it.
    """
    from agentcore.services.auth.hard_delete import ORG_SCOPED_TABLES
    from agentcore.services.database.models.user.model import User

    assert User.__tablename__ not in ORG_SCOPED_TABLES, (
        f"{User.__tablename__} is in ORG_SCOPED_TABLES. Deleting an "
        f"organisation would delete its users unconditionally, bypassing both "
        f"delete_member_users and skip_user_ids -- including the operator "
        f"running the deletion.")
