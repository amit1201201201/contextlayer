"""A department, which is a node in the control plane's scope tree.

`__tablename__` is `platform_org_units`. AgentCore no longer keeps its own
department table: `agentcore_department` was dropped, exactly as
`agentcore_organization` was dropped when `Organization` was repointed at
`platform_organizations`. Same reasoning, same shape.

WHY THE TABLE WENT. `platform_role_bindings.scope_path` is the enforcement key,
so the control plane has to be able to see the tree a binding resolves against.
While departments lived in an AgentCore table, the console's Departments tab was
empty, the Dashboard counted zero, and exactly one role binding existed in the
whole system because there was nowhere below the organisation to point one.

WHY THE CLASS STAYED. The row is the same row -- migration 0026 gave each org
unit the department's OWN id, so nothing had to move. Twenty-four
`select(Department)` calls and two hundred-odd attribute reads keep working
against the class they already name, and the forty-two foreign keys that used to
reference `agentcore_department.id` now reference `platform_org_units.id` with
the same values in them.

`kind` IS WHY THIS IS NOT JUST A RENAME. The table holds `domain` rows as well,
and a domain is a root, not a department. A query that means "departments" must
say `kind == "workspace"`; one that filters by id or org_id is already specific
enough. AgentCore calls these departments and Helix calls them workspaces --
one table, two vocabularies, which is what `kind` is for.

WHAT IS NO LONGER HERE, and it is not an oversight:

* `admin_user_id` -- who administers a department is an
  `agentcore.department_admin` binding at its scope. It was the only record of
  an authorisation fact, written where one product could read it and the
  control plane could not, which is why an operator never saw a department's
  admin in the console. See `services/auth/dept_admin.py`.
* `platform_scope_id`, `scope_type` -- the projection columns from DECO-04.
  There is nothing left to project to: this IS the scope row, so a pointer to
  it would point at itself.
* `description`, `code` -- set on no row in any observed estate. If either
  acquires a use it belongs on the org unit, not on a private copy of it.
"""

from datetime import datetime, timezone
from enum import Enum
from uuid import UUID, uuid4

from sqlalchemy import Column, DateTime, Text, cast
from sqlalchemy.types import TypeDecorator, UserDefinedType
from sqlmodel import Field, SQLModel


class _Ltree(UserDefinedType):
    """PostgreSQL's `ltree`, named so a CAST can be spelled."""

    cache_ok = True

    def get_col_spec(self, **kw: object) -> str:
        return "ltree"


class LtreePath(TypeDecorator):
    """`str` in Python, `ltree` in the database.

    WHY A TYPE AND NOT A CAST AT THE CALL SITE. `scope_path` was declared plain
    `Text`, which reads correctly -- PostgreSQL renders ltree to text on the way
    out -- and fails on every WRITE:

        column "scope_path" is of type ltree but expression is of type
        character varying

    A cast added to the one INSERT that surfaced it would leave the next writer
    to find the same error. `bind_expression` applies to every parameter bound
    to this column, so an insert, an update and a `WHERE scope_path = :x` are
    all cast alike.

    `impl` STAYS Text so the parameter is still SENT as text -- psycopg has no
    ltree adapter, and the CAST is what turns it into one. This type also does
    not own the DDL: the column is created by the control plane's migrations,
    which is where `ltree` is declared for real.
    """

    impl = Text
    cache_ok = True

    def bind_expression(self, bindvalue: object) -> object:
        return cast(bindvalue, _Ltree())


class DeptStatusEnum(str, Enum):
    ACTIVE = "active"
    ARCHIVED = "archived"


class Department(SQLModel, table=True):  # type: ignore[call-arg]
    __tablename__ = "platform_org_units"

    id: UUID = Field(default_factory=uuid4, primary_key=True)
    org_id: UUID = Field(foreign_key="platform_organizations.id",
                         nullable=False, index=True)

    #: `domain` or `workspace`, constrained in the database. A department is
    #: always a workspace; a domain is a root and is not one.
    kind: str = Field(default="workspace", sa_column=Column(Text, nullable=False))

    #: The machine name, unique per (org, kind) and CASE-INSENSITIVE -- the real
    #: column is `citext`, so "HR" and "hr" are one key. Declared as Text
    #: because AgentCore only reads it; the comparison happens in PostgreSQL.
    key: str = Field(sa_column=Column(Text, nullable=False))
    name: str = Field(sa_column=Column(Text, nullable=False))

    #: The tree, not a department-specific parent. `parent_dept_id` was the old
    #: name for this and nothing read it.
    parent_id: UUID | None = Field(
        default=None, foreign_key="platform_org_units.id", nullable=True)

    #: The control plane's ltree path. `str` in Python; `ltree` in the database.
    #:
    #: THIS WAS `Column(Text)`, and the comment said AgentCore "has no ltree
    #: extension and does not need one -- it reads this for display". Reading
    #: was indeed fine. Writing was not: a text parameter against an ltree
    #: column is `DatatypeMismatch`, and creating a department -- the ordinary
    #: way a Department Admin is added -- writes one. See `LtreePath`.
    scope_path: str | None = Field(
        default=None, sa_column=Column(LtreePath, nullable=True))

    #: TEXT, NOT AN ENUM. AgentCore's table used `dept_status_enum` with two
    #: values; the control plane's column is plain text and allows four --
    #: active, deprecated, sunset, archived. The two AgentCore uses are a subset,
    #: so `DeptStatusEnum` still compares correctly (it is a `str` subclass),
    #: but the TYPE follows the table rather than the other way round.
    status: str = Field(default=DeptStatusEnum.ACTIVE.value,
                        sa_column=Column(Text, nullable=True))

    # `data_class` IS DELETED, NOT DECLARED NULLABLE. It was
    #
    #     data_class: str | None = Field(default=None,
    #                                    sa_column=Column(Text, nullable=True))
    #
    # with the comment "set by the control plane on rows it creates. NOT NULL
    # with a default there, so it is never written from here." The intent was
    # right and the code did the opposite: a Python default of None is a VALUE,
    # so every insert named the column and passed NULL -- and an explicit NULL
    # OVERRIDES a column default, which only applies when the column is left
    # out of the statement entirely. The real column is NOT NULL DEFAULT
    # 'operational_metadata', so creating a department raised
    #
    #     null value in column "data_class" of relation "platform_org_units"
    #     violates not-null constraint
    #
    # which the add-user handler classified as none of username/email/
    # organization/department and reported as "Could not create user due to a
    # data conflict" -- a message naming nothing, about a column the caller
    # never supplied.
    #
    # Removing the field is what makes the comment true: the column is absent
    # from the INSERT, so the database's own default applies. Nothing in
    # AgentCore read it -- this was its only mention outside a migration.

    # No `foreign_key=` on these two, for the same reason the organisation model
    # omits them: AgentCore does not get to declare a reference from a control
    # plane table into its own, and the real columns carry no such constraint.
    created_by: UUID | None = Field(default=None, nullable=True)
    updated_by: UUID | None = Field(default=None, nullable=True)

    created_at: datetime = Field(
        default_factory=lambda: datetime.now(timezone.utc),
        sa_column=Column(DateTime(timezone=True), nullable=False),
    )
    updated_at: datetime | None = Field(
        default=None, sa_column=Column(DateTime(timezone=True), nullable=True))
