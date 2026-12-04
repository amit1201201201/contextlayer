"""Column mixins.

Three patterns repeat across the lineage and are worth defining once, because
each carries a rule that is invisible if you only read one table.

**Tenancy.** Every tenant-owned table carries ``org_id`` defaulting to
``helix_current_org()``, and a ``UNIQUE (org_id, id)`` alongside the primary
key. The unique constraint looks redundant — ``id`` is already unique — but it
is what lets every foreign key be **composite on (org_id, id)**. That is not
tidiness: foreign-key checks execute in a context that *bypasses* RLS, so a
single-column FK leaks existence across tenants through referential errors. You
insert a child pointing at another org's parent, and the error message tells you
the parent exists.

**Bitemporality.** Valid time as ``date``, record time as ``timestamptz``. A
write is a **supersede-and-insert**, never an ``UPDATE``: close the old row's
``recorded_to`` and insert a new one. Superseded rows are retained forever,
which is the entire basis of the frozen-version guarantee — a product version
pins a record-time coordinate and keeps reading the graph as it stood then,
while stewards carry on curating underneath.

**Product scoping.** ``product_id`` is nullable: ``NULL`` means lake-level
shared meaning, a value means product-owned meaning. Reads resolve as an
overlay, product winning over shared. This is a deliberate, recorded divergence
from ``helixdocx/schema/05_graph_and_atlas.sql``, which has no ``product_id`` on
``concepts`` or ``edges`` — see the plan's *hierarchy* section for why it was
taken and what it costs.
"""
from __future__ import annotations

import uuid
from datetime import date, datetime

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    Date,
    ForeignKeyConstraint,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.orm import Mapped, declarative_mixin, mapped_column

from ..db.types import DataClassT, UUIDType


@declarative_mixin
class IdMixin:
    """``id`` plus the composite-FK enabler."""

    id: Mapped[uuid.UUID] = mapped_column(
        UUIDType, primary_key=True, server_default=text("gen_random_uuid()")
    )


@declarative_mixin
class TenantMixin(IdMixin):
    """Tenant ownership.

    ``org_id`` defaults to ``helix_current_org()`` in the database rather than
    being supplied by the application. That means a forgotten ``org_id`` on an
    insert is not a mis-stamped row: with no tenant context the default itself
    raises SQLSTATE ``28000``, so the write fails loudly instead of landing
    somewhere plausible.
    """

    org_id: Mapped[uuid.UUID] = mapped_column(
        UUIDType, nullable=False, server_default=text("helix_current_org()"), index=True
    )

    @classmethod
    def __declare_last__(cls) -> None:  # pragma: no cover - declarative hook
        pass


def tenant_unique(table: str) -> UniqueConstraint:
    """``UNIQUE (org_id, id)`` — the target every composite FK points at."""
    return UniqueConstraint("org_id", "id", name=f"uq_{table}_org_id")


#: PostgreSQL truncates identifiers at 63 bytes, silently, which turns two
#: distinct constraints into one name collision at migration time. Names are
#: built from the *unprefixed* table so they stay inside the limit; the
#: ``helix_`` prefix is already implied by everything in this lineage.
MAX_IDENTIFIER = 63


def _short(table: str) -> str:
    return table.removeprefix("helix_")


def constraint_name(kind: str, table: str, column: str) -> str:
    name = f"{kind}_{_short(table)}_{column}"
    if len(name) <= MAX_IDENTIFIER:
        return name
    # Deterministic truncation, so a regenerated migration does not rename
    # constraints it did not change.
    import hashlib

    digest = hashlib.sha1(name.encode()).hexdigest()[:6]
    keep = MAX_IDENTIFIER - len(digest) - 1
    return f"{name[:keep]}_{digest}"


def tenant_fk(
    *,
    table: str,
    column: str,
    parent: str,
    ondelete: str | None = None,
    name: str | None = None,
) -> ForeignKeyConstraint:
    """A composite foreign key on ``(org_id, <column>)``.

    Always composite. A single-column FK into a tenant table is a cross-tenant
    existence oracle, because the check runs with RLS bypassed: insert a child
    pointing at another org's parent, and the referential error confirms the
    parent exists.
    """
    return ForeignKeyConstraint(
        ["org_id", column],
        [f"{parent}.org_id", f"{parent}.id"],
        ondelete=ondelete,
        name=name or constraint_name("fk", table, column),
    )


@declarative_mixin
class TimestampMixin:
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, onupdate=func.now()
    )


@declarative_mixin
class BitemporalMixin:
    """Two clocks, two granularities, one write discipline.

    *Valid time* answers **"when was this true in the business?"** — a date,
    because policies take effect on the 1st of April, not at 09:14:22.

    *Record time* answers **"when did the Lake believe it?"** — a timestamptz,
    because supersession happens at an instant and a frozen version pins to one.

    A caller supplying neither gets the live view. A caller supplying both gets
    the graph as the Lake believed it on date A about the world as it stood on
    date B — which is the query a regulator actually asks.
    """

    effective_from: Mapped[date | None] = mapped_column(Date, nullable=True)
    effective_to: Mapped[date | None] = mapped_column(Date, nullable=True)
    recorded_from: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    recorded_to: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )


def bitemporal_checks(table: str) -> tuple[CheckConstraint, ...]:
    return (
        CheckConstraint(
            "effective_to IS NULL OR effective_from IS NULL OR effective_to >= effective_from",
            name="valid_time_ordered",
        ),
        CheckConstraint(
            "recorded_to IS NULL OR recorded_to > recorded_from",
            name="record_time_ordered",
        ),
    )


@declarative_mixin
class DataClassMixin:
    """``content`` vs ``operational_metadata``.

    Decides what may cross a region boundary and what may reach the trace store.
    Defaulting to ``content`` is deliberate: mislabelling content as metadata is
    a residency violation, mislabelling metadata as content is merely
    conservative, and the default should fail in the safe direction.
    """

    data_class: Mapped[str] = mapped_column(
        DataClassT(), nullable=False, server_default=text("'content'")
    )


@declarative_mixin
class ProductScopeMixin:
    """Lake-shared (``NULL``) or product-owned (a value).

    Reads resolve as a two-layer overlay: the product layer wins over the shared
    layer on the same ``(namespace, path)``. That is what lets statutory rules
    and canonical entities live once at lake level and be inherited by every
    product, while a product whose meaning genuinely differs overrides only the
    concept that differs instead of re-deriving the world.

    The uniqueness index over this column must be ``NULLS NOT DISTINCT``, or two
    lake-level rows at the same path stop colliding and the shared layer
    silently accepts duplicates.
    """

    product_id: Mapped[uuid.UUID | None] = mapped_column(UUIDType, nullable=True)
