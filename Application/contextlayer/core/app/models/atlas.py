"""Atlas — the stewardship workbench and the glossary face.

If the Graph is the brain, **Atlas is where humans keep it honest.** The claim
that nothing reaches an agent ungoverned is only as strong as the daily
experience of the people doing the governing.

Two rules shape almost every table here:

**One inbox, ten origins.** Everything feeds ``helix_review_queue_items`` and
nothing is allowed to invent a second inbox. A steward opens one screen at 9:30
and sees every kind of work waiting, sorted by what breaches first.

**The axis is dependency, not environment.** A Context Lake has no environments
and there is no "Dev Atlas". Direct edit is the norm; a proposal is required
only where the concept is load-bearing for a live Prod version. The edit does
not change what Prod serves — the next promotion does — so the gate is
*anticipatory*, and that is the point: reviewing a load-bearing change while the
diff is one concept beats discovering it at release inside a diff of three
hundred.
"""
from __future__ import annotations

import uuid
from datetime import date, datetime

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    Date,
    Index,
    Integer,
    Numeric,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from ..db.base import HelixBase
from ..db.types import CertificationT, JSONBType, SensitivityT, UUIDType
from ._mixins import (
    DataClassMixin,
    ProductScopeMixin,
    TenantMixin,
    TimestampMixin,
    tenant_fk,
    tenant_unique,
)

#: Ten producers, one protocol, one inbox. `retrieval_dead_weight` is the one
#: teams do not think of: concepts repeatedly retrieved but never cited are
#: candidates for rewrite, merge or retirement, and the data is already in the
#: ledger.
QUEUE_KINDS = (
    "pulse_merge",
    "reconciliation",
    "inference",
    "ai_authored_verify",
    "schema_drift",
    "certification_expiry",
    "orphan",
    "retrieval_dead_weight",
    "flag_threshold",
    "improvement_proposal",
)


class SlaPolicy(TenantMixin, TimestampMixin, DataClassMixin, HelixBase):
    """SLA per (workspace, kind), in **business days** against the workspace
    calendar — not wall-clock hours.

    A Friday-afternoon item with a two-business-day SLA is due Tuesday, not
    Sunday. Getting this wrong makes every weekend look like a breach and
    teaches stewards to ignore the colour.
    """

    __tablename__ = "helix_sla_policies"

    workspace_id: Mapped[uuid.UUID] = mapped_column(UUIDType, nullable=False)
    kind: Mapped[str] = mapped_column(Text, nullable=False)
    business_days: Mapped[int] = mapped_column(Integer, nullable=False)
    description: Mapped[str | None] = mapped_column(Text)
    #: Workspace holidays, so the calendar is the tenant's rather than ours.
    holidays: Mapped[list | None] = mapped_column(JSONBType)
    escalate_to_role: Mapped[str | None] = mapped_column(Text)

    __table_args__ = (
        tenant_unique("helix_sla_policies"),
        UniqueConstraint("org_id", "workspace_id", "kind", name="uq_helix_sla_policies_ws_kind"),
    )


class ReviewQueueItem(TenantMixin, ProductScopeMixin, TimestampMixin, DataClassMixin, HelixBase):
    """The one inbox. **AI drafts every item and approves none.**"""

    __tablename__ = "helix_review_queue_items"

    lake_id: Mapped[uuid.UUID] = mapped_column(UUIDType, nullable=False)
    kind: Mapped[str] = mapped_column(Text, nullable=False)

    #: Re-enqueueing the same key while an item is open BUMPS evidence and
    #: confidence rather than creating a duplicate. Without this a nightly
    #: producer turns one real problem into thirty identical rows and the queue
    #: becomes noise.
    dedupe_key: Mapped[str] = mapped_column(Text, nullable=False)

    subject_kind: Mapped[str | None] = mapped_column(Text)
    subject_id: Mapped[uuid.UUID | None] = mapped_column(UUIDType)
    title: Mapped[str] = mapped_column(Text, nullable=False)
    summary: Mapped[str | None] = mapped_column(Text)

    origin_signal: Mapped[str | None] = mapped_column(Text)
    channel: Mapped[str | None] = mapped_column(Text)
    evidence_refs: Mapped[dict | None] = mapped_column(JSONBType)
    confidence: Mapped[float | None] = mapped_column(Numeric)

    domain: Mapped[str | None] = mapped_column(Text)
    state: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("'open'"))
    assignee_id: Mapped[uuid.UUID | None] = mapped_column(UUIDType)
    claimed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    sla_due_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    #: Breaches are recorded PERMANENTLY. Governance gets measured, which is
    #: what makes it credible in an audit.
    breached_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    escalated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    resolution: Mapped[str | None] = mapped_column(Text)

    #: Set once shipped, for the Learn measurement spine.
    measured_delta: Mapped[dict | None] = mapped_column(JSONBType)
    outcome: Mapped[str | None] = mapped_column(Text)

    __table_args__ = (
        tenant_unique("helix_review_queue_items"),
        tenant_fk(table="helix_review_queue_items", column="lake_id", parent="helix_lakes"),
        CheckConstraint(
            "kind IN ('pulse_merge','reconciliation','inference','ai_authored_verify',"
            "'schema_drift','certification_expiry','orphan','retrieval_dead_weight',"
            "'flag_threshold','improvement_proposal')",
            name="kind",
        ),
        CheckConstraint(
            "state IN ('open','claimed','resolved','dismissed','parked')", name="state"
        ),
        tenant_fk(
            table="helix_review_queue_items",
            column="product_id",
            parent="helix_context_products",
        ),
        # Dedupe only applies while the item is OPEN: the same problem
        # recurring after a resolution is a new item, not a duplicate.
        #
        # `product_id` is part of the key because several producers build
        # `dedupe_key` from an entity or pack NAME — `f"schema_drift:{entity}"`,
        # `f"pack:{pack_key}:{lake_id}"` — which is genuinely identical across
        # two products on one lake. Without it, Product B's drift item collided
        # with Product A's and was silently discarded by
        # `ON CONFLICT DO NOTHING`: no row, no error, no second task.
        #
        # NULLS NOT DISTINCT keeps the lake-shared layer deduping against
        # itself. Omitting it is the failure this index exists to prevent,
        # only moved one layer down.
        Index(
            "helix_review_queue_items_dedupe",
            "org_id",
            "lake_id",
            "product_id",
            "dedupe_key",
            unique=True,
            postgresql_nulls_not_distinct=True,
            postgresql_where=text("state IN ('open','claimed')"),
        ),
        Index("ix_helix_review_queue_sla", "org_id", "state", "sla_due_at"),
        Index("ix_helix_review_queue_assignee", "org_id", "assignee_id", "state"),
        # The per-layer queue read, which had no index at all before the
        # Pulse tab started filtering on product_id.
        Index("ix_helix_review_queue_scope", "org_id", "lake_id", "product_id", "state"),
    )


class QueueAssignmentRule(TenantMixin, TimestampMixin, DataClassMixin, HelixBase):
    """Routing: domain ownership first, then a configurable strategy."""

    __tablename__ = "helix_queue_assignment_rules"

    workspace_id: Mapped[uuid.UUID] = mapped_column(UUIDType, nullable=False)
    domain: Mapped[str | None] = mapped_column(Text)
    strategy: Mapped[str] = mapped_column(
        Text, nullable=False, server_default=text("'least_loaded'")
    )
    candidate_user_ids: Mapped[list | None] = mapped_column(JSONBType)
    #: So round-robin does not route into a void.
    out_of_office_user_ids: Mapped[list | None] = mapped_column(JSONBType)

    __table_args__ = (
        tenant_unique("helix_queue_assignment_rules"),
        CheckConstraint(
            "strategy IN ('round_robin','least_loaded','manual')", name="strategy"
        ),
    )


class Proposal(TenantMixin, ProductScopeMixin, TimestampMixin, DataClassMixin, HelixBase):
    """A reviewable change-set. Required only where the concept is load-bearing."""

    __tablename__ = "helix_proposals"

    lake_id: Mapped[uuid.UUID] = mapped_column(UUIDType, nullable=False)
    title: Mapped[str] = mapped_column(Text, nullable=False)
    description: Mapped[str | None] = mapped_column(Text)
    state: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("'draft'"))

    author_id: Mapped[uuid.UUID] = mapped_column(UUIDType, nullable=False)
    #: The Autopilot may AUTHOR and populate a proposal, and may never approve
    #: one. The approve route rejects its token before reading the body.
    authored_via_autopilot: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=text("false")
    )
    approver_id: Mapped[uuid.UUID | None] = mapped_column(UUIDType)
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    #: Set at CREATION from is_load_bearing() and IMMUTABLE afterwards by any
    #: persona. A four-eyes flag an author can clear is not four eyes.
    requires_four_eyes: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=text("false")
    )
    #: Which live Prod versions depend on the touched concepts. Rendered as the
    #: load-bearing banner, so the reviewer knows why they are being asked.
    load_bearing_versions: Mapped[list | None] = mapped_column(JSONBType)

    #: A sensitivity DOWNGRADE always needs a proposal plus a Reviewer, whether
    #: load-bearing or not. Upgrades are free -- raising protection never needs
    #: permission.
    is_sensitivity_downgrade: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=text("false")
    )

    merge_commit_sha: Mapped[str | None] = mapped_column(Text)
    bulk_operation_id: Mapped[uuid.UUID | None] = mapped_column(UUIDType)
    ledger_entry_id: Mapped[uuid.UUID | None] = mapped_column(UUIDType)

    __table_args__ = (
        tenant_unique("helix_proposals"),
        tenant_fk(table="helix_proposals", column="lake_id", parent="helix_lakes"),
        CheckConstraint(
            "state IN ('draft','open','changes_requested','approved','merged','withdrawn')",
            name="state",
        ),
        # Maker != checker, in the database. A UI rule is a suggestion; this is
        # the floor, and the test that proves it connects as the author.
        CheckConstraint(
            "approver_id IS NULL OR approver_id <> author_id",
            name="four_eyes_approver_is_not_author",
        ),
        Index("ix_helix_proposals_state", "org_id", "lake_id", "state"),
        Index(
            "ix_helix_proposals_awaiting_review",
            "org_id",
            "lake_id",
            postgresql_where=text("state = 'open'"),
        ),
    )


class ProposalChange(TenantMixin, TimestampMixin, DataClassMixin, HelixBase):
    """One concept's before/after inside a proposal.

    A bulk operation touching a Prod tree produces **one** proposal containing
    N of these — never N proposals.
    """

    __tablename__ = "helix_proposal_changes"

    proposal_id: Mapped[uuid.UUID] = mapped_column(UUIDType, nullable=False)
    concept_id: Mapped[uuid.UUID | None] = mapped_column(UUIDType)
    concept_path: Mapped[str] = mapped_column(Text, nullable=False)
    change_kind: Mapped[str] = mapped_column(Text, nullable=False)
    before: Mapped[dict | None] = mapped_column(JSONBType)
    after: Mapped[dict | None] = mapped_column(JSONBType)

    #: Computed server-side and returned as structured JSON. The frontend
    #: renders; it does not diff. Edge changes are typed triples, because a
    #: `supersedes` edge appearing is the most consequential thing a proposal
    #: can contain and must never hide inside a text diff.
    field_changes: Mapped[dict | None] = mapped_column(JSONBType)
    edge_changes: Mapped[dict | None] = mapped_column(JSONBType)
    body_changes: Mapped[dict | None] = mapped_column(JSONBType)
    #: Which constraints the change newly satisfies or newly violates, from
    #: running the constraint layer against before and after.
    constraint_delta: Mapped[dict | None] = mapped_column(JSONBType)

    __table_args__ = (
        tenant_unique("helix_proposal_changes"),
        tenant_fk(
            table="helix_proposal_changes",
            column="proposal_id",
            parent="helix_proposals",
            ondelete="CASCADE",
        ),
        CheckConstraint(
            "change_kind IN ('create','edit','deprecate','retype','retag','reowner',"
            "'sensitivity','edge_add','edge_remove')",
            name="change_kind",
        ),
    )


class ProposalComment(TenantMixin, TimestampMixin, DataClassMixin, HelixBase):
    """Inline field comments, resolvable, threaded one level deep."""

    __tablename__ = "helix_proposal_comments"

    proposal_id: Mapped[uuid.UUID] = mapped_column(UUIDType, nullable=False)
    parent_id: Mapped[uuid.UUID | None] = mapped_column(UUIDType)
    change_id: Mapped[uuid.UUID | None] = mapped_column(UUIDType)
    field_path: Mapped[str | None] = mapped_column(Text)
    author_id: Mapped[uuid.UUID] = mapped_column(UUIDType, nullable=False)
    body: Mapped[str] = mapped_column(Text, nullable=False)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        tenant_unique("helix_proposal_comments"),
        tenant_fk(
            table="helix_proposal_comments",
            column="proposal_id",
            parent="helix_proposals",
            ondelete="CASCADE",
        ),
    )


class CertificationPolicy(TenantMixin, TimestampMixin, DataClassMixin, HelixBase):
    """Expiry per concept type: 12 months default, 6 for rules, 24 for glossary."""

    __tablename__ = "helix_certification_policies"

    node_type_key: Mapped[str] = mapped_column(Text, nullable=False)
    months: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("12"))

    __table_args__ = (
        tenant_unique("helix_certification_policies"),
        UniqueConstraint("org_id", "node_type_key", name="uq_helix_cert_policies_type"),
    )


class Certification(TenantMixin, TimestampMixin, DataClassMixin, HelixBase):
    """The ladder: ``uncertified -> steward_verified -> certified``.

    Distinct from lifecycle status, and orthogonal to it. On expiry the concept
    **drops to steward_verified and the certificate row is retained** — it does
    not vanish, because the audit question is *"was this certified in March?"*
    """

    __tablename__ = "helix_certifications"

    lake_id: Mapped[uuid.UUID] = mapped_column(UUIDType, nullable=False)
    concept_id: Mapped[uuid.UUID] = mapped_column(UUIDType, nullable=False)
    level: Mapped[str] = mapped_column(CertificationT(), nullable=False)
    #: Structurally refused on one's own authored change. A reviewer verifying
    #: their own edit is not a review.
    certified_by: Mapped[uuid.UUID] = mapped_column(UUIDType, nullable=False)
    certified_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    revoked_reason: Mapped[str | None] = mapped_column(Text)
    #: De-certification is a proposal plus a Reviewer, never a direct action and
    #: never an automatic consequence of flags.
    decertification_proposal_id: Mapped[uuid.UUID | None] = mapped_column(UUIDType)

    __table_args__ = (
        tenant_unique("helix_certifications"),
        tenant_fk(table="helix_certifications", column="lake_id", parent="helix_lakes"),
        Index(
            "ix_helix_certifications_active",
            "org_id",
            "concept_id",
            postgresql_where=text("revoked_at IS NULL"),
        ),
        Index(
            "ix_helix_certifications_expiring",
            "org_id",
            "expires_at",
            postgresql_where=text("revoked_at IS NULL AND expires_at IS NOT NULL"),
        ),
    )


class DriftItem(TenantMixin, TimestampMixin, DataClassMixin, HelixBase):
    """Two systems disagreeing on a shared fact. **Never auto-resolved.**

    The system of record's ruling is applied only when a human confirms it —
    this is a data-quality queue item, not a coin flip. Unmatched source keys
    land here too, parked by default with the count visible, rather than being
    silently dropped.
    """

    __tablename__ = "helix_drift_items"

    lake_id: Mapped[uuid.UUID] = mapped_column(UUIDType, nullable=False)
    kind: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("'value_drift'"))
    concept_id: Mapped[uuid.UUID | None] = mapped_column(UUIDType)
    attribute: Mapped[str | None] = mapped_column(Text)

    authoritative_source_id: Mapped[uuid.UUID | None] = mapped_column(UUIDType)
    authoritative_value: Mapped[str | None] = mapped_column(Text)
    other_source_id: Mapped[uuid.UUID | None] = mapped_column(UUIDType)
    other_value: Mapped[str | None] = mapped_column(Text)

    observed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    sample_count: Mapped[int | None] = mapped_column(Integer)
    disagreement_pct: Mapped[float | None] = mapped_column(Numeric)
    unmatched_count: Mapped[int | None] = mapped_column(Integer)

    state: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("'open'"))
    resolution: Mapped[str | None] = mapped_column(Text)
    resolved_by_id: Mapped[uuid.UUID | None] = mapped_column(UUIDType)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        tenant_unique("helix_drift_items"),
        tenant_fk(table="helix_drift_items", column="lake_id", parent="helix_lakes"),
        CheckConstraint(
            "kind IN ('value_drift','unmatched_key','schema_drift')", name="kind"
        ),
        CheckConstraint(
            "state IN ('open','confirmed','escalated','parked','resolved')", name="state"
        ),
        # A resolved drift item always names the human who resolved it. The
        # resolve route rejects the Autopilot token outright.
        CheckConstraint(
            "state NOT IN ('confirmed','resolved') OR resolved_by_id IS NOT NULL",
            name="resolution_needs_a_human",
        ),
    )


class BulkOperation(TenantMixin, TimestampMixin, DataClassMixin, HelixBase):
    """Scale ergonomics with a mandatory preview and a real undo.

    **Undo is a forward action.** It replays ``before`` as a new supersession
    rather than deleting the rows the operation created — history is never
    rewritten, which is what keeps the ledger's immutability claim true.
    """

    __tablename__ = "helix_bulk_operations"

    lake_id: Mapped[uuid.UUID] = mapped_column(UUIDType, nullable=False)
    op: Mapped[str] = mapped_column(Text, nullable=False)
    selector: Mapped[dict] = mapped_column(JSONBType, nullable=False)
    params: Mapped[dict | None] = mapped_column(JSONBType)
    state: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("'previewed'"))
    actor_id: Mapped[uuid.UUID] = mapped_column(UUIDType, nullable=False)

    #: A load-bearing selection becomes ONE batched proposal, never N.
    proposal_id: Mapped[uuid.UUID | None] = mapped_column(UUIDType)

    item_count: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))
    #: A preview older than 10 minutes is stale: the selector is re-evaluated at
    #: apply time and a changed count blocks with a diff, because a bulk
    #: operation is precisely where a steward discovers their filter was wrong.
    previewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    applied_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    undone_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    ledger_entry_id: Mapped[uuid.UUID | None] = mapped_column(UUIDType)

    __table_args__ = (
        tenant_unique("helix_bulk_operations"),
        tenant_fk(table="helix_bulk_operations", column="lake_id", parent="helix_lakes"),
        CheckConstraint(
            "op IN ('retype','retag','reowner','resteward','deprecate','certify',"
            "'sensitivity_upgrade','domain_transfer')",
            name="op",
        ),
        CheckConstraint(
            "state IN ('previewed','applied','undone','failed')", name="state"
        ),
        # Apply is unreachable without a preview.
        CheckConstraint(
            "state <> 'applied' OR previewed_at IS NOT NULL",
            name="apply_requires_preview",
        ),
    )


class BulkOperationItem(TenantMixin, TimestampMixin, DataClassMixin, HelixBase):
    """Per-item result. A partial apply is recorded per item, never hidden."""

    __tablename__ = "helix_bulk_operation_items"

    bulk_operation_id: Mapped[uuid.UUID] = mapped_column(UUIDType, nullable=False)
    concept_id: Mapped[uuid.UUID | None] = mapped_column(UUIDType)
    concept_path: Mapped[str] = mapped_column(Text, nullable=False)
    before: Mapped[dict | None] = mapped_column(JSONBType)
    after: Mapped[dict | None] = mapped_column(JSONBType)
    result: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("'applied'"))
    error: Mapped[str | None] = mapped_column(Text)

    __table_args__ = (
        tenant_unique("helix_bulk_operation_items"),
        tenant_fk(
            table="helix_bulk_operation_items",
            column="bulk_operation_id",
            parent="helix_bulk_operations",
            ondelete="CASCADE",
        ),
        CheckConstraint("result IN ('applied','skipped','failed')", name="result"),
    )


class GlossaryEngagement(TenantMixin, TimestampMixin, DataClassMixin, HelixBase):
    """Endorse / Flag — the non-technical expert's whole contribution surface.

    One click and an optional note, zero YAML. This is what recruits the people
    who actually know whether "active employee" is right.

    **A flag is a symptom, not a proposal.** A threshold, or a flag carrying a
    note, auto-populates a *draft* proposal in the review queue; de-certification
    driven by flags is itself a proposal plus a Reviewer. A crowd never silently
    strips a certificate.
    """

    __tablename__ = "helix_glossary_engagements"

    lake_id: Mapped[uuid.UUID] = mapped_column(UUIDType, nullable=False)
    concept_id: Mapped[uuid.UUID] = mapped_column(UUIDType, nullable=False)
    kind: Mapped[str] = mapped_column(Text, nullable=False)
    actor_id: Mapped[uuid.UUID] = mapped_column(UUIDType, nullable=False)
    note: Mapped[str | None] = mapped_column(Text)
    #: Weighted by authority, never by volume: one steward correction outranks
    #: fifty consumer votes. Encoded as a weight, never as a democracy.
    actor_weight: Mapped[float | None] = mapped_column(Numeric)
    withdrawn_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        tenant_unique("helix_glossary_engagements"),
        tenant_fk(table="helix_glossary_engagements", column="lake_id", parent="helix_lakes"),
        CheckConstraint("kind IN ('endorse','flag')", name="kind"),
        # One live opinion per person per concept -- five votes from one actor
        # is one opinion repeated, which is exactly the brigade case.
        Index(
            "helix_glossary_engagements_uk",
            "org_id",
            "concept_id",
            "actor_id",
            unique=True,
            postgresql_where=text("withdrawn_at IS NULL"),
        ),
    )


class AiAssistEvent(TenantMixin, TimestampMixin, DataClassMixin, HelixBase):
    """Every AI assist, with its accept/reject outcome.

    Exists to make the kill switch enforceable: **any assist stewards accept
    less than 50% of the time is removed.** Without the measurement that rule is
    a sentiment.
    """

    __tablename__ = "helix_ai_assist_events"

    lake_id: Mapped[uuid.UUID] = mapped_column(UUIDType, nullable=False)
    assist_kind: Mapped[str] = mapped_column(Text, nullable=False)
    concept_id: Mapped[uuid.UUID | None] = mapped_column(UUIDType)
    actor_id: Mapped[uuid.UUID | None] = mapped_column(UUIDType)
    model_slot: Mapped[str | None] = mapped_column(Text)
    suggestion: Mapped[dict | None] = mapped_column(JSONBType)
    outcome: Mapped[str | None] = mapped_column(Text)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        tenant_unique("helix_ai_assist_events"),
        tenant_fk(table="helix_ai_assist_events", column="lake_id", parent="helix_lakes"),
        CheckConstraint(
            "assist_kind IN ('description','auto_summary','link_suggestion','duplicate',"
            "'tag','sensitivity','reviewer_copilot','usage_narrative','ask_the_atlas')",
            name="assist_kind",
        ),
        CheckConstraint(
            "outcome IS NULL OR outcome IN ('accepted','edited','rejected')", name="outcome"
        ),
        Index("ix_helix_ai_assist_kind", "org_id", "assist_kind", "outcome"),
    )


class QualitySnapshot(TenantMixin, TimestampMixin, DataClassMixin, HelixBase):
    """Seven metrics, snapshotted nightly so trends are real.

    Recomputing history from current state gives you a trend line that changes
    retroactively every time someone edits a concept. Atlas supplies the
    numbers; the promotion gate decides pass or fail. One owner for gate policy.
    """

    __tablename__ = "helix_quality_snapshots"

    lake_id: Mapped[uuid.UUID] = mapped_column(UUIDType, nullable=False)
    scope_kind: Mapped[str] = mapped_column(Text, nullable=False)
    scope_id: Mapped[str | None] = mapped_column(Text)
    metric: Mapped[str] = mapped_column(Text, nullable=False)
    value: Mapped[float] = mapped_column(Numeric, nullable=False)
    #: Never a rate without its n.
    denominator: Mapped[int | None] = mapped_column(Integer)
    captured_at: Mapped[date] = mapped_column(Date, nullable=False)

    __table_args__ = (
        tenant_unique("helix_quality_snapshots"),
        tenant_fk(table="helix_quality_snapshots", column="lake_id", parent="helix_lakes"),
        CheckConstraint("scope_kind IN ('lake','domain','owner')", name="scope_kind"),
        UniqueConstraint(
            "org_id", "lake_id", "scope_kind", "scope_id", "metric", "captured_at",
            name="uq_helix_quality_snapshots",
        ),
    )


class ConstraintViolation(
    TenantMixin, ProductScopeMixin, TimestampMixin, DataClassMixin, HelixBase
):
    """Advisory in the Lake, blocking at the gate. Same rule set, staged
    enforcement — authoring gently, release strictly."""

    __tablename__ = "helix_constraint_violations"

    lake_id: Mapped[uuid.UUID] = mapped_column(UUIDType, nullable=False)
    concept_id: Mapped[uuid.UUID] = mapped_column(UUIDType, nullable=False)
    constraint_id: Mapped[uuid.UUID | None] = mapped_column(UUIDType)
    constraint_key: Mapped[str] = mapped_column(Text, nullable=False)
    message: Mapped[str] = mapped_column(Text, nullable=False)
    severity: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("'error'"))
    #: A pii-derived concept marked public needs a recorded steward override
    #: with an actor -- sensitivity inheritance is a constraint, not a default.
    override_by: Mapped[uuid.UUID | None] = mapped_column(UUIDType)
    override_reason: Mapped[str | None] = mapped_column(Text)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        tenant_unique("helix_constraint_violations"),
        tenant_fk(table="helix_constraint_violations", column="lake_id", parent="helix_lakes"),
        Index(
            "ix_helix_constraint_violations_open",
            "org_id",
            "lake_id",
            "severity",
            postgresql_where=text("resolved_at IS NULL"),
        ),
    )


class SavedGraphView(TenantMixin, TimestampMixin, DataClassMixin, HelixBase):
    """Named perspectives and story mode — the demo choreography, productized."""

    __tablename__ = "helix_saved_graph_views"

    lake_id: Mapped[uuid.UUID] = mapped_column(UUIDType, nullable=False)
    name: Mapped[str] = mapped_column(Text, nullable=False)
    owner_id: Mapped[uuid.UUID | None] = mapped_column(UUIDType)
    spec: Mapped[dict] = mapped_column(JSONBType, nullable=False)
    is_story: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    shared: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))

    __table_args__ = (
        tenant_unique("helix_saved_graph_views"),
        tenant_fk(table="helix_saved_graph_views", column="lake_id", parent="helix_lakes"),
        UniqueConstraint("org_id", "lake_id", "name", name="uq_helix_saved_graph_views_name"),
    )
