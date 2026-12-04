"""Staged compile: sub-ontologies, reconciliation, mediation, authority.

**A lake built from N sources is never merged in one blind pass.**

```
1 · EXTRACT     each source -> its own namespaced sub-ontology
                 NO cross-source guessing at all
2 · RECONCILE   typed proposals with evidence and confidence -- NEVER auto-merges
3 · MEDIATE     proposals land as decisions: map, define, reject, or park
4 · UNIFY       approved decisions become canonical entities and bridges;
                 namespaces are RETAINED underneath as grounding
```

The invariant stage 1 exists to hold: **at the end of extraction, sub-ontologies
are strangers.** No ``same_as``, no canonical entity, no cross-source edge. A
wrong guess there is invisible and permanent.

The LLM generates hypotheses; **SQL measures them**. Every proposal carries a
counted percentage a reviewer can re-verify by re-running the stated query, not
a model's estimate of one.
"""
from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import (
    CheckConstraint,
    DateTime,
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
from ..db.types import JSONBType, UUIDType
from ._mixins import (
    DataClassMixin,
    ProductScopeMixin,
    TenantMixin,
    TimestampMixin,
    tenant_fk,
    tenant_unique,
)

#: Five conflict types, each with a DIFFERENT correct resolution. The one people
#: forget is `semantic_collision`, which exists to *prevent* a merge.
CONFLICT_TYPES = (
    "overlap",            # same fact, two owners -> designate a system of record
    "identity",           # two nodes, one real thing -> same_as, human confirms
    "semantic_collision", # same name, different meaning -> KEEP DISTINCT
    "synonymy",           # different names, same meaning -> synonym_of
    "format_conflict",    # same fact, different encodings -> maps_via
)


class SubOntology(TenantMixin, ProductScopeMixin, TimestampMixin, DataClassMixin, HelixBase):
    """One source's namespaced extraction. Survives unification as grounding.

    ``workday.*`` stays browsable *beneath* the canonical layer forever, which
    is what keeps *"which system said this?"* answerable per source, per fact.
    """

    __tablename__ = "helix_sub_ontologies"

    lake_id: Mapped[uuid.UUID] = mapped_column(UUIDType, nullable=False)
    namespace: Mapped[str] = mapped_column(CITEXT, nullable=False)
    connection_id: Mapped[uuid.UUID | None] = mapped_column(UUIDType)
    extraction_sync_run_id: Mapped[uuid.UUID | None] = mapped_column(UUIDType)
    concept_count: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))
    state: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("'extracting'"))

    #: The watermark the extraction read at. Re-running against an unchanged
    #: source is a no-op, and this is how that is decided -- which is also what
    #: lets a product-scoped compile reuse a lake-scoped extraction instead of
    #: re-reading the customer's database.
    source_watermark: Mapped[str | None] = mapped_column(Text)

    __table_args__ = (
        tenant_unique("helix_sub_ontologies"),
        tenant_fk(table="helix_sub_ontologies", column="lake_id", parent="helix_lakes"),
        # One namespace per source per layer.
        Index(
            "helix_sub_ontologies_uk",
            "org_id",
            "lake_id",
            "product_id",
            "namespace",
            unique=True,
            postgresql_nulls_not_distinct=True,
        ),
        CheckConstraint(
            "state IN ('extracting','extracted','reconciled','unified')",
            name="state",
        ),
    )


class ReconciliationRun(TenantMixin, ProductScopeMixin, TimestampMixin, DataClassMixin, HelixBase):
    """One pass of the Reconciliation Agent.

    **Two passes, deliberately.** The *cheap* pass (schema shape + sampled
    values) runs at plan time, so identity questions appear inside the
    Composition Plan before anything executes. The *deep* pass (full value
    overlap, embeddings, mined join paths) runs post-extraction, because some
    conflicts are invisible until the data is actually read.
    """

    __tablename__ = "helix_reconciliation_runs"

    lake_id: Mapped[uuid.UUID] = mapped_column(UUIDType, nullable=False)
    pass_kind: Mapped[str] = mapped_column(Text, nullable=False)
    triggered_by: Mapped[str] = mapped_column(Text, nullable=False)
    autopilot_thread_id: Mapped[uuid.UUID | None] = mapped_column(UUIDType)
    matchers: Mapped[dict | None] = mapped_column(JSONBType)
    proposals_generated: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default=text("0")
    )
    state: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("'running'"))
    started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    error: Mapped[str | None] = mapped_column(Text)

    __table_args__ = (
        tenant_unique("helix_reconciliation_runs"),
        tenant_fk(table="helix_reconciliation_runs", column="lake_id", parent="helix_lakes"),
        CheckConstraint("pass_kind IN ('cheap','deep')", name="pass_kind"),
        CheckConstraint(
            "triggered_by IN ('plan','post_extraction','incremental','mesh')",
            name="triggered_by",
        ),
        CheckConstraint(
            "state IN ('running','completed','failed','cancelled')", name="state"
        ),
    )


class GraphProposal(TenantMixin, ProductScopeMixin, TimestampMixin, DataClassMixin, HelixBase):
    """A typed proposal with measured evidence. **The agent never merges.**

    The agent's database role has no write path to canonical or cross-source
    edges — enforced by grant, not by convention. It writes here.
    """

    __tablename__ = "helix_graph_proposals"

    lake_id: Mapped[uuid.UUID] = mapped_column(UUIDType, nullable=False)
    run_id: Mapped[uuid.UUID | None] = mapped_column(UUIDType)

    conflict_type: Mapped[str] = mapped_column(Text, nullable=False)
    left_concept_id: Mapped[uuid.UUID | None] = mapped_column(UUIDType)
    right_concept_id: Mapped[uuid.UUID | None] = mapped_column(UUIDType)
    left_ref: Mapped[str | None] = mapped_column(Text)
    right_ref: Mapped[str | None] = mapped_column(Text)

    #: Every proposal carries a MEASURED number and the query that produced it,
    #: so a reviewer can re-run it: "EMP_CODE = 'IN' + zero-padded Employee_ID
    #: holds on 97% of rows". A model's estimate is not evidence.
    evidence: Mapped[dict] = mapped_column(
        JSONBType, nullable=False, server_default=text("'{}'::jsonb")
    )
    measurement_sql: Mapped[str | None] = mapped_column(Text)
    measured_pct: Mapped[float | None] = mapped_column(Numeric)
    confidence: Mapped[float | None] = mapped_column(Numeric)

    #: The exceptions, enumerated, so a human sees exactly what they accept.
    exceptions: Mapped[dict | None] = mapped_column(JSONBType)
    proposed_action: Mapped[str | None] = mapped_column(Text)

    state: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("'proposed'"))
    decided_by: Mapped[uuid.UUID | None] = mapped_column(UUIDType)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    #: A rejection records WHY, so the next compile does not re-raise a settled
    #: question. Re-raising is how a review queue loses its audience.
    decision_reason: Mapped[str | None] = mapped_column(Text)
    #: A durable fingerprint of the pair, so a settled decision suppresses the
    #: same proposal on re-compile even though the run id differs.
    dedupe_key: Mapped[str | None] = mapped_column(Text)
    review_again_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    ledger_entry_id: Mapped[uuid.UUID | None] = mapped_column(UUIDType)

    __table_args__ = (
        tenant_unique("helix_graph_proposals"),
        tenant_fk(table="helix_graph_proposals", column="lake_id", parent="helix_lakes"),
        CheckConstraint(
            "conflict_type IN ('overlap','identity','reference',"
            "'semantic_collision','synonymy','format_conflict')",
            name="conflict_type",
        ),
        # `parked` is a FIRST-CLASS OUTCOME, not a deferral: it blocks nothing,
        # guesses nothing, and appears in a data-quality queue with an owner.
        CheckConstraint(
            "state IN ('proposed','approved','rejected','parked')", name="state"
        ),
        CheckConstraint(
            "state NOT IN ('rejected','parked') OR decision_reason IS NOT NULL",
            name="rejection_records_why",
        ),
        # Both indexes gained `product_id` because the predicates they back
        # already filter on it at runtime and the indexes did not — so the
        # MEDIATE gate, which runs on every compile, was doing a wider scan
        # than the query it serves.
        Index(
            "ix_helix_graph_proposals_open",
            "org_id",
            "lake_id",
            "product_id",
            "state",
            postgresql_where=text("state = 'proposed'"),
        ),
        # NULLS NOT DISTINCT, or the shared layer loses its dedupe: two
        # lake-shared proposals over the same concept pair would stop
        # colliding and both would be written.
        #
        # Adding `product_id` also closes a silent swallow. `dedupe_key` is
        # built from concept ids, so two products that INHERIT the same shared
        # pair produce the same key — and the writer uses
        # `ON CONFLICT DO NOTHING`, so Product B's identity question was
        # discarded without a row, a log line or an error.
        Index(
            "helix_graph_proposals_dedupe",
            "org_id",
            "lake_id",
            "product_id",
            "dedupe_key",
            unique=True,
            postgresql_nulls_not_distinct=True,
            postgresql_where=text("dedupe_key IS NOT NULL"),
        ),
    )


class AuthoritativeAssignment(
    TenantMixin, ProductScopeMixin, TimestampMixin, DataClassMixin, HelixBase
):
    """``authoritative_for`` — the decision that steers retrieval forever.

    **Attribute-level, not entity-level.** Workday is authoritative for grade
    and status; the salary register for amounts actually paid. Whole-entity
    ownership cannot express that, and settlement maths depends on it.

    Retrieval consults this when an attribute is available from two groundings,
    with **no per-query configuration** — the steward decides once.
    """

    __tablename__ = "helix_authoritative_assignments"

    lake_id: Mapped[uuid.UUID] = mapped_column(UUIDType, nullable=False)
    canonical_concept_id: Mapped[uuid.UUID] = mapped_column(UUIDType, nullable=False)
    attribute: Mapped[str] = mapped_column(Text, nullable=False)
    source_concept_id: Mapped[uuid.UUID] = mapped_column(UUIDType, nullable=False)
    decided_by: Mapped[uuid.UUID] = mapped_column(UUIDType, nullable=False)
    reason: Mapped[str | None] = mapped_column(Text)
    proposal_id: Mapped[uuid.UUID | None] = mapped_column(UUIDType)

    #: Approving an overlap resolution AUTOMATICALLY registers a Pulse drift
    #: check. Registration is automatic; forgetting is not an option. A
    #: disagreement becomes a data-quality queue item, never a silent coin flip.
    drift_check_id: Mapped[uuid.UUID | None] = mapped_column(UUIDType)
    ledger_entry_id: Mapped[uuid.UUID | None] = mapped_column(UUIDType)

    __table_args__ = (
        tenant_unique("helix_authoritative_assignments"),
        tenant_fk(
            table="helix_authoritative_assignments", column="lake_id", parent="helix_lakes"
        ),
        # One authority per attribute per layer -- two would be the ambiguity
        # this table exists to remove.
        Index(
            "helix_authoritative_assignments_uk",
            "org_id",
            "lake_id",
            "product_id",
            "canonical_concept_id",
            "attribute",
            unique=True,
            postgresql_nulls_not_distinct=True,
        ),
    )


class MappingRule(TenantMixin, ProductScopeMixin, TimestampMixin, DataClassMixin, HelixBase):
    """``maps_via`` — code and format reconciliation.

    Includes the no-counterpart case, which is the interesting one: payroll's
    ``AB`` (absconding) has no Workday equivalent, so it becomes a governed
    state the global HCM cannot express rather than being dropped as noise.
    """

    __tablename__ = "helix_mapping_rules"

    lake_id: Mapped[uuid.UUID] = mapped_column(UUIDType, nullable=False)
    concept_id: Mapped[uuid.UUID | None] = mapped_column(UUIDType)
    from_attribute: Mapped[str | None] = mapped_column(Text)
    to_attribute: Mapped[str | None] = mapped_column(Text)
    #: [{from, to, note}] — with `to: null` meaning "no counterpart; governed
    #: locally", recorded rather than silently discarded.
    mapping: Mapped[dict] = mapped_column(
        JSONBType, nullable=False, server_default=text("'{}'::jsonb")
    )
    proposal_id: Mapped[uuid.UUID | None] = mapped_column(UUIDType)
    created_by: Mapped[uuid.UUID | None] = mapped_column(UUIDType)

    __table_args__ = (
        tenant_unique("helix_mapping_rules"),
        tenant_fk(table="helix_mapping_rules", column="lake_id", parent="helix_lakes"),
    )


class ReconciliationDecision(TenantMixin, TimestampMixin, DataClassMixin, HelixBase):
    """The human's decision, dual-attributed.

    Both the deciding user *and* the proposing agent are named. Same decision,
    two doors: this row is what the Atlas conflict card and the Autopilot
    mediation drawer each write, so the drawer is built once and mounted twice.
    """

    __tablename__ = "helix_reconciliation_decisions"

    proposal_id: Mapped[uuid.UUID] = mapped_column(UUIDType, nullable=False)
    lake_id: Mapped[uuid.UUID] = mapped_column(UUIDType, nullable=False)
    conflict_type: Mapped[str] = mapped_column(Text, nullable=False)
    decision: Mapped[str] = mapped_column(Text, nullable=False)
    payload: Mapped[dict | None] = mapped_column(JSONBType)
    decided_by_id: Mapped[uuid.UUID] = mapped_column(UUIDType, nullable=False)
    proposed_by_actor: Mapped[str | None] = mapped_column(Text)
    #: Which door it came through — 'atlas' or 'autopilot'. Same decision,
    #: recorded once, with the surface noted for the audit trail.
    surface: Mapped[str | None] = mapped_column(Text)
    ledger_entry_id: Mapped[uuid.UUID | None] = mapped_column(UUIDType)

    __table_args__ = (
        tenant_unique("helix_reconciliation_decisions"),
        tenant_fk(
            table="helix_reconciliation_decisions",
            column="proposal_id",
            parent="helix_graph_proposals",
            ondelete="CASCADE",
        ),
        CheckConstraint(
            "decision IN ('map','keep_distinct','set_system_of_record','accept_synonym',"
            "'add_mapping_rule','reject','park')",
            name="decision",
        ),
        CheckConstraint(
            # `compose` is first-class: `AnswerBody` defaults to it, so without
            # it here every "answer in your own words" from Compose raised a
            # CheckViolation after the model had already read the sentence.
            "surface IS NULL OR surface IN ('atlas','autopilot','compose')",
            name="surface",
        ),
    )
