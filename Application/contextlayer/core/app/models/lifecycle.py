"""Lakes, products and product versions — the containers the graph hangs off.

The distinction these tables encode is the one most often got wrong, so it is
worth stating before the columns:

**A Context Lake has no environments.** It is the project-level container: one
continuously curated body of knowledge that Creators compile, edit and improve
**in place**. There is one Lake, not three copies of it. Duplicating a Lake into
Dev/Test/Prod duplicates the curation effort and immediately creates drift
between copies.

**Stages belong to the product version.** A Product is a curated, versioned
slice of its Lake, and a *version* moves Dev → Test → Prod. That is what lets
two products from one Lake ship on different cadences — "Workforce Q&A" at v1.4
in Test while "Comp Planning Context" is stable in Prod, from the same
underlying concepts. A Lake-level environment model cannot express that at all.

**Dev is not a version and not an environment.** It is the Lake's own working
compile: unversioned, continuously rebuilt as Creators edit. You build freely
there, test in the Playground, and *freeze* into the first version. Freezing
pins ``lake_tree_ref`` and creates a **Test** candidate; there is no "draft
version". A product version begins at Test.

**Freezing pins the Lake without freezing the Lake.** At freeze the version
records the exact Lake git tree it was cut from, and that pin resolves to a
*record-time coordinate*. Every traversal the frozen version performs is
filtered to the graph as recorded at that instant. The Lake keeps moving
underneath; the candidate does not — with no duplication and no second copy to
keep consistent.
"""
from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    Index,
    Integer,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import CITEXT
from sqlalchemy.orm import Mapped, mapped_column

from ..db.base import HelixBase
from ..db.types import (
    JSONBType,
    Ltree,
    SemverT,
    SensitivityT,
    StageT,
    UUIDType,
)
from ._mixins import (
    DataClassMixin,
    TenantMixin,
    TimestampMixin,
    tenant_fk,
    tenant_unique,
)


class Lake(TenantMixin, TimestampMixin, DataClassMixin, HelixBase):
    """The project-level container. Curated continuously; never promoted."""

    __tablename__ = "helix_lakes"

    workspace_id: Mapped[uuid.UUID] = mapped_column(UUIDType, nullable=False)
    key: Mapped[str] = mapped_column(CITEXT, nullable=False)
    name: Mapped[str] = mapped_column(Text, nullable=False)
    description: Mapped[str | None] = mapped_column(Text)

    #: The ltree prefix layer-3 authorization evaluates against. Workspace and
    #: lake scoping is decided here, in the repository layer — never in RLS,
    #: which only knows about org_id.
    scope_path: Mapped[str] = mapped_column(Ltree, nullable=False)
    domain_tags: Mapped[list | None] = mapped_column(JSONBType)

    git_repository_id: Mapped[uuid.UUID | None] = mapped_column(UUIDType)

    #: Existence does not leak. An undiscoverable lake is omitted from listings
    #: for principals outside its scope, never greyed out.
    discoverability: Mapped[str] = mapped_column(
        Text, nullable=False, server_default=text("'discoverable'")
    )
    sensitivity_label: Mapped[str | None] = mapped_column(SensitivityT())
    owner_user_id: Mapped[uuid.UUID | None] = mapped_column(UUIDType)
    steward_user_id: Mapped[uuid.UUID | None] = mapped_column(UUIDType)
    status: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("'active'"))
    archived_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        tenant_unique("helix_lakes"),
        UniqueConstraint("org_id", "workspace_id", "key", name="uq_helix_lakes_ws_key"),
        CheckConstraint(
            "discoverability IN ('discoverable','undiscoverable')",
            name="discoverability",
        ),
        CheckConstraint("status IN ('active','archived')", name="status"),
        Index("ix_helix_lakes_scope", "scope_path", postgresql_using="gist"),
        {"comment": "Lakes have no environments. Stages live on the product version."},
    )


class ContextProduct(TenantMixin, TimestampMixin, DataClassMixin, HelixBase):
    """A curated slice of a Lake, with its own release cadence.

    ``concept_selector`` is what the product exposes. Under the two-layer model
    it resolves over **both** the product's own concepts (``product_id = this``)
    and the Lake's shared ones (``product_id IS NULL``), with the product layer
    winning on a collision.
    """

    __tablename__ = "helix_context_products"

    lake_id: Mapped[uuid.UUID] = mapped_column(UUIDType, nullable=False)
    workspace_id: Mapped[uuid.UUID] = mapped_column(UUIDType, nullable=False)
    key: Mapped[str] = mapped_column(CITEXT, nullable=False)
    name: Mapped[str] = mapped_column(Text, nullable=False)
    description: Mapped[str | None] = mapped_column(Text)
    owner_user_id: Mapped[uuid.UUID | None] = mapped_column(UUIDType)

    discoverability: Mapped[str] = mapped_column(
        Text, nullable=False, server_default=text("'discoverable'")
    )
    sensitivity_profile: Mapped[dict | None] = mapped_column(JSONBType)
    listing_state: Mapped[str] = mapped_column(
        Text, nullable=False, server_default=text("'draft'")
    )

    #: WHICH concepts this product curates, across both layers.
    concept_selector: Mapped[dict | None] = mapped_column(JSONBType)

    #: The serving pointer. Rollback is a pointer move, not a Lake restore.
    current_prod_version_id: Mapped[uuid.UUID | None] = mapped_column(UUIDType)
    index_namespace: Mapped[str | None] = mapped_column(Text)

    #: True when this product compiles its own sources into its own layer.
    #: False means it draws purely on the Lake's shared meaning.
    owns_meaning_layer: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=text("false")
    )

    # ------------------------------------------------------------------ #
    #  Dev lives HERE, on the product — never as a version row.
    #
    #  helix_product_versions carries CHECK (stage IN ('uat','prod')),
    #  because a version begins in UAT: Dev is the Lake's own working
    #  compile and is not a version of anything. So the Dev release state
    #  is four columns on the product plus `listing_state`, and the first
    #  ProductVersion row appears only when somebody freezes a candidate.
    #
    #  Modelling Dev as `stage='dev'` would be refused by that CHECK, which
    #  is deliberate: the constraint is the thing that stops the two
    #  representations of "Dev" drifting apart.
    # ------------------------------------------------------------------ #

    #: The manifest digest the Dev pack was published at. This is the pin —
    #: readiness was evaluated against it, and if the inputs move the digest
    #: moves, so a stale pass cannot be mistaken for a current one.
    dev_manifest_digest: Mapped[str | None] = mapped_column(Text)
    #: When the Dev pack was last COMPILED (which may be after publish, and
    #: the difference is exactly what "the published pack is behind" means).
    dev_compiled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    dev_published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    dev_published_by: Mapped[uuid.UUID | None] = mapped_column(UUIDType)
    #: Required at publish. A release with no stated reason is a release
    #: nobody can review six months later.
    dev_publish_reason: Mapped[str | None] = mapped_column(Text)
    #: The advisories the publisher explicitly acknowledged. Blocking checks
    #: are NOT acknowledgeable; recording the advisories that were waved
    #: through is what makes that distinction auditable rather than verbal.
    dev_publish_acknowledged: Mapped[list | None] = mapped_column(JSONBType)

    __table_args__ = (
        tenant_unique("helix_context_products"),
        UniqueConstraint(
            "org_id", "workspace_id", "key", name="uq_helix_context_products_ws_key"
        ),
        tenant_fk(table="helix_context_products", column="lake_id", parent="helix_lakes"),
        CheckConstraint(
            "listing_state IN ('draft','published','deprecated','archived')",
            name="listing_state",
        ),
        # A published product is pinned to the digest it was published at, and
        # names the human and the reason. Publishing is the act this table
        # records; an unpinned "published" is a claim with nothing behind it.
        CheckConstraint(
            "dev_published_at IS NULL OR "
            "(dev_manifest_digest IS NOT NULL AND dev_published_by IS NOT NULL "
            "AND dev_publish_reason IS NOT NULL)",
            name="dev_publish_is_pinned_and_attributed",
        ),
        Index("ix_helix_context_products_lake", "org_id", "lake_id"),
        Index(
            "ix_helix_context_products_published",
            "org_id",
            "lake_id",
            postgresql_where=text("dev_published_at IS NOT NULL"),
        ),
    )


class ProductVersion(TenantMixin, TimestampMixin, DataClassMixin, HelixBase):
    """An immutable candidate or release.

    A version begins at **test** — there is no draft version, because Dev is the
    Lake itself. ``lake_tree_ref`` is recorded at freeze and resolves to
    ``pinned_recorded_at``, the record-time coordinate every traversal this
    version performs is filtered to.
    """

    __tablename__ = "helix_product_versions"

    product_id: Mapped[uuid.UUID] = mapped_column(UUIDType, nullable=False)
    lake_id: Mapped[uuid.UUID] = mapped_column(UUIDType, nullable=False)
    version: Mapped[str] = mapped_column(SemverT(), nullable=False)

    #: 'uat' or 'prod' only — **the ENVIRONMENT, and nothing else.**
    #:
    #: A frozen version never occupies 'dev', because dev is the Lake's
    #: working compile and is not a version at all.
    #:
    #: This column used to carry a second fact as well: `test` meant a
    #: candidate nobody had decided on, `uat` one that had cleared the gate.
    #: Two states of ONE environment, spelled as if they were two
    #: environments. The gate now lives in `approved_at` below, and this says
    #: only where the version runs.
    stage: Mapped[str] = mapped_column(StageT(), nullable=False)

    #: The exact Lake git tree this candidate was cut from.
    lake_tree_ref: Mapped[str | None] = mapped_column(Text)

    #: The record-time coordinate `lake_tree_ref` resolves to. Cached with an
    #: unbounded TTL by the resolver, which is correct by construction: a frozen
    #: version's pin never changes.
    pinned_recorded_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    manifest_digest: Mapped[str | None] = mapped_column(Text)
    frozen_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    promoted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_by: Mapped[uuid.UUID | None] = mapped_column(UUIDType)

    #: WHO promoted this to prod. There was no such column: the four-eyes rule
    #: lived only in `promote_to_prod`'s `if`, so the database could not answer
    #: "who put this in production?" and anything else that learned to write
    #: `stage='prod'` would have bypassed the rule in silence.
    promoted_by: Mapped[uuid.UUID | None] = mapped_column(UUIDType)

    #: WHEN THIS CLEARED THE UAT GATE — NULL while it is still a candidate.
    #:
    #: The half of `stage` that was not an environment. A frozen candidate and
    #: a version approved into UAT both live at `stage = 'uat'`; this is the
    #: only thing that tells them apart, so every check that used to read
    #: `stage = 'test'` reads `approved_at IS NULL` instead.
    #:
    #: `promoted_at` cannot serve: it is stamped only on the way into Prod, so
    #: an approved UAT version carries NULL there and would be indistinguishable
    #: from one nobody had reviewed.
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    #: WHO decided it into UAT. NULL on rows backfilled from before the
    #: approval spine recorded decisions — an honest blank, because a guessed
    #: approver is a fabricated audit trail and this column is read by the
    #: four-eyes checks.
    approved_by: Mapped[uuid.UUID | None] = mapped_column(UUIDType)

    #: Set when the promoter is also the freezer and holds the approving
    #: capability. The exception belongs on the row, not in a route: `WHERE
    #: self_approved` answers "which releases skipped review" without replaying
    #: a ledger, and the flag must be written in the same statement, so it
    #: cannot be back-dated onto an old promotion.
    self_approved: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=text("false")
    )

    #: The machine that froze it: interpreter, installed package versions, and
    #: which capabilities were unavailable at the time. `manifest_digest` says
    #: what was compiled; this says what it was compiled WITH, so two releases
    #: that differ only because an optional extra was missing on one box can be
    #: told apart afterwards. Written once at freeze by
    #: `deployment.build_record()`, and carries no secret or endpoint.
    #:
    #: NULL on every version frozen before this existed — which is honest.
    #: Backfilling from today's machine would fabricate the provenance the
    #: column exists to establish.
    build_record: Mapped[dict | None] = mapped_column(JSONBType)

    __table_args__ = (
        tenant_unique("helix_product_versions"),
        UniqueConstraint(
            "org_id", "product_id", "version", name="uq_helix_product_versions_semver"
        ),
        tenant_fk(
            table="helix_product_versions",
            column="product_id",
            parent="helix_context_products",
        ),
        CheckConstraint(
            "stage IN ('uat','prod')",
            name="stage_not_dev",
        ),
        # A VERSION IN PROD CLEARED UAT. The old vocabulary could not say
        # this: 'prod' carried no claim about the gate, so "promoted without
        # ever being approved" was a state the schema permitted.
        CheckConstraint(
            "stage <> 'prod' OR approved_at IS NOT NULL",
            name="prod_was_approved",
        ),
        CheckConstraint(
            "frozen_at IS NULL OR lake_tree_ref IS NOT NULL",
            name="freeze_pins_the_lake",
        ),
        Index(
            "ix_helix_product_versions_current",
            "org_id",
            "product_id",
            "stage",
            postgresql_where=text("promoted_at IS NOT NULL"),
        ),
    )


class InstanceSourceBinding(TenantMixin, TimestampMixin, DataClassMixin, HelixBase):
    """Which *physical instance* of a connection a version reads.

    Explicitly bound, never inferred — this is the difference between deliberate
    design and accidentally running UAT against the production database. The
    binding is surfaced permanently in the version header so nobody discovers it
    during an incident, and any transition *toward* a production-classed source
    is a gated moment whether or not the connection itself is new.
    """

    __tablename__ = "helix_instance_source_bindings"

    product_version_id: Mapped[uuid.UUID] = mapped_column(UUIDType, nullable=False)
    connection_id: Mapped[uuid.UUID] = mapped_column(UUIDType, nullable=False)
    binding_kind: Mapped[str] = mapped_column(Text, nullable=False)
    masking_policy_id: Mapped[uuid.UUID | None] = mapped_column(UUIDType)

    #: Surfaces permanently in the version header.
    flagged_production: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=text("false")
    )
    approval_request_id: Mapped[uuid.UUID | None] = mapped_column(UUIDType)
    bound_by: Mapped[uuid.UUID | None] = mapped_column(UUIDType)
    valid_from: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )
    valid_to: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        tenant_unique("helix_instance_source_bindings"),
        UniqueConstraint(
            "org_id",
            "product_version_id",
            "connection_id",
            name="uq_helix_instance_source_bindings",
        ),
        tenant_fk(
            table="helix_instance_source_bindings",
            column="product_version_id",
            parent="helix_product_versions",
        ),
        CheckConstraint(
            "binding_kind IN ('non_prod_replica','production_readonly_masked','none')",
            name="binding_kind",
        ),
        # A production binding that is not flagged is the exact configuration
        # this table exists to make impossible.
        CheckConstraint(
            "binding_kind <> 'production_readonly_masked' OR flagged_production",
            name="prod_must_be_flagged",
        ),
    )
