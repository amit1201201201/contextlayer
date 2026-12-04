"""Concepts, edges, the type registry, and the reconciliation artefacts.

**The graph is the product.** Everything else is logistics — Connect moves bits,
Pulse keeps them fresh, the Gateway serves them — but the reason an agent's
answer is *right* is the web of typed meaning in between.

Physically it is two tables and two indexes. A traversal is a pair of indexed
reads; there is no graph engine, and this module is where that claim is earned
or lost. Questions resolve in two to three hops **by design**, because stewards
curated the links — which is why indexed ``SELECT``s are the right tool and a
dedicated graph database would be a bullet train to cross the street.

Two things here are load-bearing and easy to erode:

* **Edges are typed, and the type is machine-actionable.** OKF's own links are
  untyped — a link asserts *a* relationship and the kind is conveyed by
  surrounding prose. The seven families below are the layer that gives lineage,
  join planning, blast radius, version selection and contradiction detection.
  They are also the layer that does **not** survive an OKF export, which is why
  the export is documented one-way for edge semantics.

* **Inference is propose-only, permanently.** Every inferred edge lands
  ``proposed`` and names the rule that produced it. This is not a phase to be
  graduated out of: explainability is the brand, and an inferred edge that goes
  live unasked is indistinguishable to a reader from one a human drew.
"""
from __future__ import annotations

import uuid
from datetime import date, datetime

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKeyConstraint,
    Index,
    Integer,
    Numeric,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import CITEXT
from sqlalchemy.orm import Mapped, mapped_column

from ..db.base import HelixBase
from ..db.types import (
    CertificationT,
    JSONBType,
    LifecycleT,
    SensitivityT,
    UUIDType,
)
from ._mixins import (
    BitemporalMixin,
    DataClassMixin,
    ProductScopeMixin,
    TenantMixin,
    TimestampMixin,
    bitemporal_checks,
    tenant_fk,
    tenant_unique,
)

# --------------------------------------------------------------------------- #
#  The seven edge families.
#
#  Registered as data (see helix_edge_type_registry) rather than hardcoded, so a
#  tenant can extend the vocabulary through the approval engine. These constants
#  are the built-in seed and the reference the constraint layer keys off.
# --------------------------------------------------------------------------- #
EDGE_FAMILIES: dict[str, tuple[str, ...]] = {
    # lineage and citation precision
    "grounding": ("grounded_in", "derived_from", "measures"),
    # governed SQL planning and rollups
    "structure": ("joins_via", "part_of", "instance_of"),
    # compliance mapping and blast radius
    "governance": ("governs", "constrains", "mitigates", "owned_by"),
    # version selection — the structural signal similarity search cannot see
    "time": ("supersedes",),
    # contradiction and dedup detection
    "quality": ("contradicts", "duplicates", "exemplifies", "same_as", "synonym_of", "maps_via"),
    # Skills: governed reasoning attached to entities, metrics and personas
    "expertise": ("invokes", "diagnoses", "applies_to", "serves"),
    # reverse impact — out to dashboards, agents and products
    "consumption": ("surfaced_by", "consumed_by", "feeds"),
}

#: Reachable-by-these means *always included*, before any ranking or truncation.
#: A governing rule rarely shares vocabulary with the question it must veto:
#: "never pause payroll runs without approval" has no overlap with "can we hold
#: this month's run while finance reconciles?" — so attachment, not similarity,
#: is its route into the context.
MANDATORY_INBOUND: tuple[str, ...] = ("governs", "constrains")
MANDATORY_OUTBOUND: tuple[str, ...] = ("diagnoses", "applies_to")

#: Populated automatically from the query-history miner, the Consumer Registry
#: and Gateway citation logs — behaviour-derived, never hand-drawn, and always
#: landing as a proposal for steward confirmation.
CONSUMPTION_FAMILY = "consumption"


# --------------------------------------------------------------------------- #
#  The type registry — types are governed, not an enum
# --------------------------------------------------------------------------- #
class NodeTypeRegistry(TenantMixin, TimestampMixin, DataClassMixin, HelixBase):
    """Registering a type is an approved act.

    **Ontology sprawl is the failure mode of every catalogue product ever
    sold** — 200 types where 30 would do, and a registry nobody trusts. So a
    custom type goes through the approval engine, and the approver sees an
    impact preview showing how many existing concepts the change would
    invalidate *before* deciding.
    """

    __tablename__ = "helix_node_type_registry"

    key: Mapped[str] = mapped_column(CITEXT, nullable=False)
    label: Mapped[str] = mapped_column(Text, nullable=False)
    description: Mapped[str | None] = mapped_column(Text)
    builtin: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))

    #: Frontmatter keys a concept of this type must carry.
    required_frontmatter: Mapped[list | None] = mapped_column(JSONBType)
    #: Which edge types are permitted, in which direction.
    allowed_relationships: Mapped[dict | None] = mapped_column(JSONBType)
    #: Author, approver, certification expiry.
    review_policy: Mapped[dict | None] = mapped_column(JSONBType)
    #: A blank template so a new concept of this type opens pre-structured
    #: rather than blank.
    template: Mapped[dict | None] = mapped_column(JSONBType)

    version: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("1"))
    approval_request_id: Mapped[uuid.UUID | None] = mapped_column(UUIDType)

    __table_args__ = (
        tenant_unique("helix_node_type_registry"),
        UniqueConstraint("org_id", "key", name="uq_helix_node_type_registry_key"),
    )


class EdgeTypeRegistry(TenantMixin, TimestampMixin, DataClassMixin, HelixBase):
    """Per-type directionality, permitted endpoints, cardinality, inferability.

    An edge whose type is not registered is rejected — **and the error names the
    valid types for that source/target pair**, because "invalid edge type" tells
    an author nothing about what they may write instead.
    """

    __tablename__ = "helix_edge_type_registry"

    key: Mapped[str] = mapped_column(CITEXT, nullable=False)
    family: Mapped[str] = mapped_column(Text, nullable=False)
    label: Mapped[str] = mapped_column(Text, nullable=False)
    description: Mapped[str | None] = mapped_column(Text)
    builtin: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))

    #: How the edge reads from the TARGET end: `part_of` / "has part". A canvas
    #: without it can only label the forward direction, leaving the reader to
    #: reverse every inbound arrow in their head.
    inverse_label: Mapped[str | None] = mapped_column(Text)

    #: Node-type keys permitted at each end. A `governs` edge runs Rule -> Metric;
    #: the reverse direction is a different assertion and is refused.
    allowed_source_types: Mapped[list | None] = mapped_column(JSONBType)
    allowed_target_types: Mapped[list | None] = mapped_column(JSONBType)
    cardinality: Mapped[str | None] = mapped_column(Text)

    #: Whether an inference rule may propose this type at all.
    inferable: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))

    #: Consumption-family types are created by the platform, never by hand, and
    #: always land as proposals.
    propose_only: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=text("false")
    )

    __table_args__ = (
        tenant_unique("helix_edge_type_registry"),
        UniqueConstraint("org_id", "key", name="uq_helix_edge_type_registry_key"),
        CheckConstraint(
            # `domain` is the eighth family and the only one with no built-in
            # members. The other seven describe how the knowledge layer relates
            # to itself; this one describes how the BUSINESS relates to itself,
            # and its verbs can only come from the estate in front of us —
            # `reports_to` for a workforce, `supplied_by` for a supply chain.
            # Proposed by the engine, registered only on a steward's accept.
            "family IN ('grounding','structure','governance','time','quality',"
            "'expertise','consumption','domain')",
            name="family",
        ),
    )


class TypeConstraint(TenantMixin, TimestampMixin, DataClassMixin, HelixBase):
    """Validation rules, enforced in stages.

    **Constraints are properties of the concept; what is staged is
    *enforcement*.** In the Lake they are advisory — half-built concepts are
    normal while authoring, and blocking there just teaches people to avoid the
    editor. At the Test → Prod gate they block, because nothing ungoverned
    reaches a consumer. One rule set, governing authoring gently and release
    strictly.
    """

    __tablename__ = "helix_type_constraints"

    node_type_id: Mapped[uuid.UUID] = mapped_column(UUIDType, nullable=False)
    key: Mapped[str] = mapped_column(Text, nullable=False)
    kind: Mapped[str] = mapped_column(Text, nullable=False)
    spec: Mapped[dict] = mapped_column(JSONBType, nullable=False)
    message: Mapped[str] = mapped_column(Text, nullable=False)
    severity: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("'error'"))

    __table_args__ = (
        tenant_unique("helix_type_constraints"),
        tenant_fk(
            table="helix_type_constraints",
            column="node_type_id",
            parent="helix_node_type_registry",
            ondelete="CASCADE",
        ),
        CheckConstraint(
            "kind IN ('required_edge','required_frontmatter','value_predicate',"
            "'cross_concept','sensitivity_inheritance')",
            name="kind",
        ),
        CheckConstraint("severity IN ('error','warning')", name="severity"),
    )


# --------------------------------------------------------------------------- #
#  Concepts — the dots
# --------------------------------------------------------------------------- #
class Concept(
    TenantMixin, BitemporalMixin, ProductScopeMixin, TimestampMixin, DataClassMixin, HelixBase
):
    """One governed concept, at one record-time revision.

    The row primary key identifies a **version** of a concept; ``path`` (within
    a namespace, within a lake, within a product layer) identifies the concept
    itself. Editing does not update in place: it closes ``recorded_to`` on the
    current row and inserts a new one, so a reader pinned to last Tuesday still
    sees last Tuesday's text.

    ``DELETE`` is revoked from the application role, which is what makes that a
    property of the database rather than a convention.
    """

    __tablename__ = "helix_concepts"

    lake_id: Mapped[uuid.UUID] = mapped_column(UUIDType, nullable=False)

    #: 'workday', 'payroll', 'docs' — the source sub-ontology this came from.
    #: NULL means canonical: it survived unification and sits above the
    #: namespaces, with the namespaced originals retained beneath as grounding
    #: so "which system said this?" stays answerable forever.
    namespace: Mapped[str | None] = mapped_column(CITEXT)

    #: The OKF Concept ID: the bundle-relative path minus `.md`.
    path: Mapped[str] = mapped_column(Text, nullable=False)
    title: Mapped[str | None] = mapped_column(Text)
    node_type_id: Mapped[uuid.UUID] = mapped_column(UUIDType, nullable=False)

    #: The full OKF frontmatter, including unknown producer-extension keys.
    #: Preserved verbatim on round-trip: dropping a key we do not recognise is
    #: how an interchange format stops being one.
    frontmatter: Mapped[dict] = mapped_column(
        JSONBType, nullable=False, server_default=text("'{}'::jsonb")
    )
    body_md: Mapped[str | None] = mapped_column(Text)

    #: A one-to-two sentence AI abstract, distinct from the authored body.
    #: First-class rather than derived, so it is citable and travels in the
    #: agent bundle. Regenerates on material change; steward-editable.
    ai_summary: Mapped[str | None] = mapped_column(Text)
    description: Mapped[str | None] = mapped_column(Text)

    lifecycle: Mapped[str] = mapped_column(
        LifecycleT(), nullable=False, server_default=text("'draft'")
    )
    sensitivity: Mapped[str] = mapped_column(
        SensitivityT(), nullable=False, server_default=text("'internal'")
    )
    owner_user_id: Mapped[uuid.UUID | None] = mapped_column(UUIDType)
    steward_user_id: Mapped[uuid.UUID | None] = mapped_column(UUIDType)

    #: Denormalised from helix_certifications by trigger, because the coverage
    #: gate scans every concept in a lake and a join per row is the difference
    #: between a gate that runs and one nobody waits for.
    certification: Mapped[str] = mapped_column(
        CertificationT(), nullable=False, server_default=text("'uncertified'")
    )
    certification_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    #: OKF v0.2 §5.5 — an ABSOLUTE date, not a TTL, so staleness is a plain date
    #: comparison with no reference to when the concept was read. Distinct from
    #: certification expiry: this is a property of the *content*, that is a
    #: property of the *review*. Both are kept.
    stale_after: Mapped[date | None] = mapped_column(DateTime(timezone=True))

    #: OKF v0.2 §5.4 — draft | stable | deprecated. ABSENT MEANS STABLE.
    #: Helix adopts OKF's vocabulary rather than diverging for nothing.
    okf_status: Mapped[str | None] = mapped_column(Text)

    #: OKF v0.2 §5.2 — `generated: {by, at}`. `by` is an actor under the §7
    #: convention: `<producer>/<version>`, `human:<id>` or `process:<id>`.
    generated_by: Mapped[str | None] = mapped_column(Text)
    generated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    #: OKF v0.2 §5.2 — `verified` is a LIST of {by, at}. A bare mapping MUST be
    #: read as a one-element list. The trust TIER is derived from this at read
    #: time and stored in no column, so it can never drift from the evidence.
    verified: Mapped[list | None] = mapped_column(JSONBType)

    #: The anti-definition: [{term, why, instead}]. Always retrieved with its
    #: concept and never ranked out, and rendered ABOVE the definition.
    #: "Attrition is not turnover" is exactly the correction a model needs and
    #: exactly what similarity search discards.
    not_definitions: Mapped[list | None] = mapped_column(JSONBType)

    #: Dual attribution: an AI-executed edit is never anonymous.
    authored_by_user_id: Mapped[uuid.UUID | None] = mapped_column(UUIDType)
    authored_by_model_registry_id: Mapped[uuid.UUID | None] = mapped_column(UUIDType)
    via_autopilot: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=text("false")
    )
    connector_version: Mapped[str | None] = mapped_column(Text)

    #: WHERE THIS CAME FROM, machine-readable:
    #: ``{connection_id, object_key, sha256, page, char_range, extraction_id}``.
    #:
    #: Distinct from ``helix_edges.provenance``, which is a one-word account of
    #: *how* an edge was drawn (human / inferred / mined). This answers a
    #: different question — *which bytes, at which offset, produced this claim* —
    #: and it is the difference between a citation a reader can open and a
    #: footnote saying "from the policy document". Every derived claim carries
    #: it; a hand-authored concept leaves it empty.
    #:
    #: ``helix_concept_sources`` remains the OKF ``sources[]`` list and is not
    #: replaced by this: that is the human-facing bibliography, this is the
    #: extraction coordinate.
    provenance: Mapped[dict] = mapped_column(
        JSONBType, nullable=False, server_default=text("'{}'::jsonb")
    )

    content_hash: Mapped[str | None] = mapped_column(Text)
    git_blob_sha: Mapped[str | None] = mapped_column(Text)
    superseded_by_id: Mapped[uuid.UUID | None] = mapped_column(UUIDType)

    __table_args__ = (
        tenant_unique("helix_concepts"),
        tenant_fk(table="helix_concepts", column="lake_id", parent="helix_lakes"),
        tenant_fk(
            table="helix_concepts",
            column="product_id",
            parent="helix_context_products",
        ),
        *bitemporal_checks("helix_concepts"),
        # Exactly one OPEN record-time row per logical concept, per layer.
        #
        # NULLS NOT DISTINCT is essential: product_id is NULL for lake-shared
        # concepts, and under the default NULLS DISTINCT two shared concepts at
        # the same path would not collide -- the shared layer would silently
        # accept duplicates and retrieval would return both.
        #
        # This index also drops the `stage` column the shipped pack indexes
        # here, which does not exist on this table (defect #2 of the five).
        Index(
            "helix_concepts_current_uk",
            "org_id",
            "lake_id",
            "product_id",
            "namespace",
            "path",
            unique=True,
            postgresql_nulls_not_distinct=True,
            postgresql_where=text("recorded_to IS NULL"),
        ),
        Index("ix_helix_concepts_type", "org_id", "lake_id", "node_type_id"),
        Index(
            "ix_helix_concepts_lifecycle",
            "org_id",
            "lake_id",
            "lifecycle",
            postgresql_where=text("recorded_to IS NULL"),
        ),
        # Trust-family queries without a column per field.
        Index(
            "ix_helix_concepts_frontmatter",
            "frontmatter",
            postgresql_using="gin",
            postgresql_ops={"frontmatter": "jsonb_path_ops"},
        ),
        # Bitemporality is, physically, a date filter on indexed columns.
        Index("ix_helix_concepts_valid", "org_id", "lake_id", "effective_from", "effective_to"),
        Index(
            "ix_helix_concepts_recorded",
            "org_id",
            "lake_id",
            "path",
            text("recorded_from DESC"),
        ),
        # The staleness sweep raises a queue item AHEAD of the date, not after.
        Index(
            "ix_helix_concepts_stale_after",
            "org_id",
            "stale_after",
            postgresql_where=text("stale_after IS NOT NULL AND recorded_to IS NULL"),
        ),
        Index(
            "ix_helix_concepts_cert_expiry",
            "org_id",
            "certification_expires_at",
            postgresql_where=text(
                "certification <> 'uncertified' AND recorded_to IS NULL"
            ),
        ),
        {
            "comment": (
                "The highest-cardinality authoring table. Design target: 50k "
                "concepts per lake. product_id NULL = lake-shared meaning; set = "
                "product-owned. Reads overlay product over shared."
            )
        },
    )


class ConceptSource(TenantMixin, TimestampMixin, DataClassMixin, HelixBase):
    """OKF v0.2 §5.1 — one ``sources[]`` entry.

    **Signals are recorded; a score is not.** The spec is explicit that a stored
    credibility score is subjective, unportable across consumers, and goes
    stale. So ``usage_count`` and friends are kept as raw signals and
    credibility is inferred at read time by whoever is reading.

    ``usage_count`` in particular reads as **liveness and trend, never as a
    ranking key** — a scheduled query's executions and a human's deliberate
    dashboard views do not carry equal weight, and sorting by the number
    silently prefers automation over judgement.
    """

    __tablename__ = "helix_concept_sources"

    concept_id: Mapped[uuid.UUID] = mapped_column(UUIDType, nullable=False)

    #: The footnote label. `[^ga4-schema]` in the body resolves THROUGH this
    #: id, never by parsing footnote prose -- keyed, not positional, because
    #: agents constantly rewrite these documents and a positional index
    #: misattributes silently the moment the list is reordered.
    source_key: Mapped[str | None] = mapped_column(Text)

    #: REQUIRED by the spec. May be a followable artifact *or a scope descriptor
    #: it cannot follow* -- "all queries in BigQuery project X". A reader that
    #: chokes on the second is not conformant.
    resource: Mapped[str] = mapped_column(Text, nullable=False)
    title: Mapped[str | None] = mapped_column(Text)

    #: Credibility signals, under the actor convention.
    author: Mapped[str | None] = mapped_column(Text)
    usage_count: Mapped[int | None] = mapped_column(Integer)
    last_modified: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    #: Frames every usage_count. An entry may override the concept-level window.
    usage_window: Mapped[dict | None] = mapped_column(JSONBType)

    #: When `resource` points at another concept we also write a grounded_in
    #: edge, so OKF `sources` and the Helix edge table stay ONE fact, not two
    #: that can disagree.
    grounded_edge_id: Mapped[uuid.UUID | None] = mapped_column(UUIDType)

    __table_args__ = (
        tenant_unique("helix_concept_sources"),
        tenant_fk(
            table="helix_concept_sources",
            column="concept_id",
            parent="helix_concepts",
            ondelete="CASCADE",
        ),
        Index("ix_helix_concept_sources_concept", "org_id", "concept_id"),
        UniqueConstraint(
            "org_id", "concept_id", "source_key", name="uq_helix_concept_sources_key"
        ),
    )


class ConceptRevision(TenantMixin, TimestampMixin, DataClassMixin, HelixBase):
    """Git parity, and the revision an approval binds to.

    Dual attribution lands here as well as in the ledger and the git trailer:
    *Maya (via Autopilot)* is one human and one delegate, never anonymous.
    """

    __tablename__ = "helix_concept_revisions"

    concept_path: Mapped[str] = mapped_column(Text, nullable=False)
    concept_id: Mapped[uuid.UUID] = mapped_column(UUIDType, nullable=False)
    revision_no: Mapped[int] = mapped_column(Integer, nullable=False)
    content_hash: Mapped[str] = mapped_column(Text, nullable=False)
    git_commit_sha: Mapped[str | None] = mapped_column(Text)
    diff: Mapped[dict | None] = mapped_column(JSONBType)
    author_id: Mapped[uuid.UUID | None] = mapped_column(UUIDType)
    via_autopilot: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=text("false")
    )
    model_registry_id: Mapped[uuid.UUID | None] = mapped_column(UUIDType)
    proposal_id: Mapped[uuid.UUID | None] = mapped_column(UUIDType)

    __table_args__ = (
        tenant_unique("helix_concept_revisions"),
        UniqueConstraint(
            "org_id", "concept_id", "revision_no", name="uq_helix_concept_revisions_no"
        ),
        Index(
            "ix_helix_concept_revisions_latest",
            "org_id",
            "concept_id",
            text("revision_no DESC"),
        ),
    )


# --------------------------------------------------------------------------- #
#  Edges — the arrows
# --------------------------------------------------------------------------- #
class Edge(
    TenantMixin, BitemporalMixin, ProductScopeMixin, TimestampMixin, DataClassMixin, HelixBase
):
    """A typed, directional, bitemporal relationship.

    The two partial indexes below **are** the traversal. ``INCLUDE`` avoids a
    heap fetch on the outbound hop, which is the hot direction; the mirrored
    inbound index serves blast radius and the consumption family.

    ``provenance`` and ``proposal_state`` together enforce propose-only
    inference: an edge with ``provenance='inferred'`` cannot be ``accepted``
    without a named human in ``accepted_by``, and a conformance test asserts
    that count is zero.
    """

    __tablename__ = "helix_edges"

    lake_id: Mapped[uuid.UUID] = mapped_column(UUIDType, nullable=False)
    from_concept_id: Mapped[uuid.UUID] = mapped_column(UUIDType, nullable=False)
    to_concept_id: Mapped[uuid.UUID] = mapped_column(UUIDType, nullable=False)
    edge_type_id: Mapped[uuid.UUID] = mapped_column(UUIDType, nullable=False)

    #: Denormalised from the registry so the walk can filter by family without
    #: a join on the hot path.
    family: Mapped[str] = mapped_column(Text, nullable=False)

    weight: Mapped[float | None] = mapped_column(Numeric)
    properties: Mapped[dict] = mapped_column(
        JSONBType, nullable=False, server_default=text("'{}'::jsonb")
    )
    confidence: Mapped[float | None] = mapped_column(Numeric)

    provenance: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("'human'"))
    #: The rule that produced this, when inferred. Every inferred fact names its
    #: rule, or it is not explainable and has no business being in a trust path.
    inferred_by_rule: Mapped[str | None] = mapped_column(Text)

    proposal_state: Mapped[str] = mapped_column(
        Text, nullable=False, server_default=text("'accepted'")
    )
    accepted_by: Mapped[uuid.UUID | None] = mapped_column(UUIDType)
    accepted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    rejection_reason: Mapped[str | None] = mapped_column(Text)
    proposal_id: Mapped[uuid.UUID | None] = mapped_column(UUIDType)

    __table_args__ = (
        tenant_unique("helix_edges"),
        tenant_fk(table="helix_edges", column="lake_id", parent="helix_lakes"),
        tenant_fk(
            table="helix_edges",
            column="from_concept_id",
            parent="helix_concepts",
            ondelete="CASCADE",
            name="fk_helix_edges_from_concept",
        ),
        tenant_fk(
            table="helix_edges",
            column="to_concept_id",
            parent="helix_concepts",
            ondelete="CASCADE",
            name="fk_helix_edges_to_concept",
        ),
        tenant_fk(
            table="helix_edges",
            column="edge_type_id",
            parent="helix_edge_type_registry",
        ),
        tenant_fk(
            table="helix_edges", column="product_id", parent="helix_context_products"
        ),
        *bitemporal_checks("helix_edges"),
        CheckConstraint(
            "provenance IN ('human','inferred','reconciled','imported','mined')",
            name="provenance",
        ),
        CheckConstraint(
            "proposal_state IN ('proposed','accepted','rejected','parked')",
            name="proposal_state",
        ),
        # Propose-only inference, as a database rule rather than a convention.
        # An inferred or mined edge cannot be active without a named human.
        CheckConstraint(
            "provenance NOT IN ('inferred','mined') "
            "OR proposal_state <> 'accepted' "
            "OR accepted_by IS NOT NULL",
            name="inference_needs_named_human",
        ),
        # Every inferred edge names its rule.
        CheckConstraint(
            "provenance <> 'inferred' OR inferred_by_rule IS NOT NULL",
            name="inference_names_its_rule",
        ),
        UniqueConstraint(
            "org_id",
            "lake_id",
            "product_id",
            "from_concept_id",
            "to_concept_id",
            "edge_type_id",
            "effective_from",
            name="uq_helix_edges_natural",
        ),
        # The outbound hop -- the hottest path in the product.
        Index(
            "helix_edges_out",
            "org_id",
            "lake_id",
            "from_concept_id",
            postgresql_include=["edge_type_id", "to_concept_id", "family"],
            postgresql_where=text("recorded_to IS NULL AND proposal_state = 'accepted'"),
        ),
        # The reverse hop -- blast radius and the consumption family.
        Index(
            "helix_edges_in",
            "org_id",
            "lake_id",
            "to_concept_id",
            postgresql_include=["edge_type_id", "from_concept_id", "family"],
            postgresql_where=text("recorded_to IS NULL AND proposal_state = 'accepted'"),
        ),
        # Time-travel reads, without the partial predicate.
        Index(
            "helix_edges_hist",
            "org_id",
            "lake_id",
            "from_concept_id",
            text("recorded_from DESC"),
        ),
        Index("ix_helix_edges_valid", "org_id", "lake_id", "effective_from", "effective_to"),
        Index(
            "ix_helix_edges_proposed",
            "org_id",
            "lake_id",
            "proposal_state",
            postgresql_where=text("proposal_state = 'proposed'"),
        ),
        {
            "comment": (
                "Property graph on PostgreSQL. Traversal is two indexed SELECTs; "
                "questions resolve in 2-3 hops by design because stewards curated "
                "the links. All consumers go through the Graph API, never raw SQL, "
                "so the engine can be swapped under it on measured evidence."
            )
        },
    )
