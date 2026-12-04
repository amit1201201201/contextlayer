"""Autopilot — brief, plan, execute, reside.

The correct interaction pattern, borrowed from agentic coding tools and applied
to context engineering: **intent → plan → human approval → execution → resident
iteration.** Not a form-driven ETL tool; a colleague you brief.

The old order was wrong: pick sources → click Transform → a lake appears → *then*
the human starts fixing what the AI guessed. The human arrived **after** the
machine instead of before and during it, and nothing in that flow let anyone say
*"'associate' means employee; attrition excludes interns"* before the machine
acted.

**Nine defects in the shipped schema are fixed here**, each noted at its column.
"""
from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    Index,
    Integer,
    Text,
    UniqueConstraint,
    text,
)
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

#: The state machine. `resident` is the one that makes this a product rather
#: than a wizard: the chat never vanishes.
THREAD_STATES = (
    "briefing",
    "planning",
    "awaiting_approval",
    "executing",
    "resident",
    "archived",
)

#: Eleven kinds, and NO TWELFTH WITHOUT A MIGRATION -- this CHECK is the
#: contract with the execution engine.
PLAN_ITEM_KINDS = (
    "entity", "table_mapping", "join_rule", "glossary_term", "business_rule",
    "metric", "document_taxonomy", "sensitivity_tag", "dq_queue", "exclusion",
    "pending_source",
)

#: Set BY KIND FROM DATA, not by an `if` chain. Deterministic items are applied
#: mechanically; the rest are woven into authoring prompts -- which is precisely
#: what stops the model re-litigating a decision the human already settled.
DETERMINISTIC_KINDS = frozenset(
    {"table_mapping", "join_rule", "exclusion", "sensitivity_tag", "dq_queue", "pending_source"}
)


class AutopilotThread(TenantMixin, ProductScopeMixin, TimestampMixin, DataClassMixin, HelixBase):
    """One thread per **layer**. The spine everything else hangs off.

    It used to be one thread per *lake*, and that was the defect: two Context
    Products built from the same lake shared one conversation, one brief
    history and one plan sequence. Product B's builder opened the thread and
    read Product A's brief, because the only key was `lake_id`.

    `product_id` NULL is the lake-shared thread. A product does **not** inherit
    it: a thread is a conversation spine, not overlay content, so the read is
    exact-layer (`IS NOT DISTINCT FROM`) and never the
    `IS NULL OR = :p` overlay form used for concepts and edges. Inheriting
    would put the lake's brief into a product's cockpit, which is the bug
    reversed rather than fixed.
    """

    __tablename__ = "helix_autopilot_threads"

    lake_id: Mapped[uuid.UUID] = mapped_column(UUIDType, nullable=False)
    workspace_id: Mapped[uuid.UUID] = mapped_column(UUIDType, nullable=False)
    title: Mapped[str | None] = mapped_column(Text)
    state: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("'briefing'"))

    #: DEFECT S5. This records WHO OPENED THE THREAD. It is NOT an authorisation
    #: input, and nothing may derive capability from it. A resident thread is
    #: re-entered months later, possibly by a different person; deriving
    #: authority from the opener would silently let the second person act with
    #: the first person's permissions. That is a privilege-escalation defect
    #: sitting in the shipped schema, and it gets its own test.
    owner_user_id: Mapped[uuid.UUID] = mapped_column(UUIDType, nullable=False)

    #: Constrained to the workspace's allowlisted mappings.
    model_slot_overrides: Mapped[dict | None] = mapped_column(JSONBType)
    retention_policy_id: Mapped[uuid.UUID | None] = mapped_column(UUIDType)
    last_active_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    archived_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        tenant_unique("helix_autopilot_threads"),
        tenant_fk(table="helix_autopilot_threads", column="lake_id", parent="helix_lakes"),
        # ProductScopeMixin declares the COLUMN only; the composite FK is a
        # separate declaration. Without it a thread can name a product that
        # does not exist, or survive one that was deleted.
        tenant_fk(
            table="helix_autopilot_threads",
            column="product_id",
            parent="helix_context_products",
        ),
        CheckConstraint(
            "state IN ('briefing','planning','awaiting_approval','executing','resident','archived')",
            name="state",
        ),
        # DEFECT S4. The shipped schema has a TOTAL UNIQUE (org_id, lake_id)
        # while `state` includes 'archived' -- so an archived thread permanently
        # occupies the lake's only slot and a second thread can NEVER be opened.
        # A partial unique index frees the lake on archive.
        #
        # `product_id` joins the key so each layer gets its own live thread.
        # NULLS NOT DISTINCT is load-bearing and not a detail: PostgreSQL
        # treats NULLs as distinct by default, so without it two *lake-shared*
        # threads (product_id NULL) would not collide and the lake would
        # quietly regain the "second thread" bug this index exists to prevent.
        Index(
            "helix_autopilot_threads_live_uk",
            "org_id",
            "lake_id",
            "product_id",
            unique=True,
            postgresql_nulls_not_distinct=True,
            postgresql_where=text("state <> 'archived'"),
        ),
        # An archived thread always carries the timestamp the retention job
        # filters on, or it is invisible to retention forever.
        CheckConstraint(
            "state <> 'archived' OR last_active_at IS NOT NULL",
            name="archived_has_last_active",
        ),
    )


class AutopilotMessage(TenantMixin, TimestampMixin, DataClassMixin, HelixBase):
    """Durable chat storage. ``seq`` is allocated under a row lock.

    Not a retry loop on unique-violation: twenty concurrent posts must produce
    twenty distinct values with no 23505 in the logs, and a retry loop is a
    design that *usually* achieves that. ``SELECT ... FOR UPDATE`` on the thread
    row achieves it always.
    """

    __tablename__ = "helix_autopilot_messages"

    thread_id: Mapped[uuid.UUID] = mapped_column(UUIDType, nullable=False)
    seq: Mapped[int] = mapped_column(BigInteger, nullable=False)
    role: Mapped[str] = mapped_column(Text, nullable=False)
    content_md: Mapped[str | None] = mapped_column(Text)
    attachments: Mapped[dict | None] = mapped_column(JSONBType)
    tool_call: Mapped[dict | None] = mapped_column(JSONBType)
    #: Large bodies spill to object storage rather than bloating the row.
    tool_result_ref: Mapped[str | None] = mapped_column(Text)
    model_registry_id: Mapped[uuid.UUID | None] = mapped_column(UUIDType)
    tokens: Mapped[int | None] = mapped_column(Integer)
    voice_transcript_ref: Mapped[str | None] = mapped_column(Text)

    __table_args__ = (
        tenant_unique("helix_autopilot_messages"),
        tenant_fk(
            table="helix_autopilot_messages",
            column="thread_id",
            parent="helix_autopilot_threads",
            ondelete="CASCADE",
        ),
        UniqueConstraint("org_id", "thread_id", "seq", name="uq_helix_autopilot_messages_seq"),
        CheckConstraint("role IN ('user','autopilot','system','tool')", name="role"),
        # SSE reconnect maps Last-Event-ID to seq, so this index is the replay
        # path as well as the read path.
        Index("ix_helix_autopilot_messages_seq", "org_id", "thread_id", text("seq DESC")),
    )


class AutopilotBrief(TenantMixin, TimestampMixin, DataClassMixin, HelixBase):
    """Versioned intent. **Never updated in place** — revising writes v2."""

    __tablename__ = "helix_autopilot_briefs"

    thread_id: Mapped[uuid.UUID] = mapped_column(UUIDType, nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False)

    #: THE RAW PROSE, VERBATIM. Structured extraction below is lossy by nature,
    #: so a mis-extraction must always be recoverable by a human reading what
    #: was actually said.
    intent_summary: Mapped[str | None] = mapped_column(Text)

    #: The four typed structures, surfaced in a right rail so the user can see
    #: what the machine heard.
    synonyms: Mapped[dict | None] = mapped_column(JSONBType)
    exclusions: Mapped[dict | None] = mapped_column(JSONBType)
    sensitivity_directives: Mapped[dict | None] = mapped_column(JSONBType)
    uploaded_file_refs: Mapped[dict | None] = mapped_column(JSONBType)

    created_by: Mapped[uuid.UUID | None] = mapped_column(UUIDType)

    __table_args__ = (
        tenant_unique("helix_autopilot_briefs"),
        tenant_fk(
            table="helix_autopilot_briefs",
            column="thread_id",
            parent="helix_autopilot_threads",
            ondelete="CASCADE",
        ),
        UniqueConstraint("org_id", "thread_id", "version", name="uq_helix_briefs_version"),
    )


class AutopilotMemory(TenantMixin, TimestampMixin, DataClassMixin, HelixBase):
    """Structured memory — decisions as **objects**, not transcript prose.

    *"The rule we discussed yesterday"* resolves because decisions are rows with
    kinds and validity, not because something scraped a chat log.

    Supersession is **a write plus a pointer**: set ``valid_to`` and
    ``superseded_by_id`` on the old row and insert a new one. Never
    ``UPDATE ... SET value`` — that destroys the answer to *"what did we decide
    in August?"*, which ``as_of`` exists to answer.
    """

    __tablename__ = "helix_autopilot_memory"

    thread_id: Mapped[uuid.UUID] = mapped_column(UUIDType, nullable=False)
    kind: Mapped[str] = mapped_column(Text, nullable=False)
    key: Mapped[str] = mapped_column(Text, nullable=False)
    value: Mapped[dict] = mapped_column(JSONBType, nullable=False)
    source: Mapped[str | None] = mapped_column(Text)
    source_ref: Mapped[uuid.UUID | None] = mapped_column(UUIDType)

    valid_from: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )
    valid_to: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    superseded_by_id: Mapped[uuid.UUID | None] = mapped_column(UUIDType)
    created_by: Mapped[uuid.UUID | None] = mapped_column(UUIDType)

    __table_args__ = (
        tenant_unique("helix_autopilot_memory"),
        tenant_fk(
            table="helix_autopilot_memory",
            column="thread_id",
            parent="helix_autopilot_threads",
            ondelete="CASCADE",
        ),
        CheckConstraint(
            "kind IN ('decision','preference','definition','constraint','open_question')",
            name="kind",
        ),
        # The partial index resolve_memory() reads through.
        Index(
            "helix_autopilot_memory_live",
            "org_id",
            "thread_id",
            "kind",
            postgresql_where=text("valid_to IS NULL"),
        ),
        Index(
            "helix_autopilot_memory_live_uk",
            "org_id",
            "thread_id",
            "kind",
            "key",
            unique=True,
            postgresql_where=text("valid_to IS NULL"),
        ),
    )


class CompositionPlan(TenantMixin, TimestampMixin, DataClassMixin, HelixBase):
    """**An artefact, not a chat scroll.** Versioned, reviewable, approvable."""

    __tablename__ = "helix_composition_plans"

    thread_id: Mapped[uuid.UUID] = mapped_column(UUIDType, nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    state: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("'draft'"))

    #: WHICH BRIEF THIS PLAN ANSWERS. Briefs are versioned and never updated in
    #: place, so a plan that does not name its brief version cannot be checked
    #: against the intent it claims to implement — and "the Autopilot ignored
    #: what I said" becomes unfalsifiable.
    brief_id: Mapped[uuid.UUID | None] = mapped_column(UUIDType)

    #: The connections this plan draws on, resolved at draft time. Recorded so
    #: the plan's scope is reviewable before approval rather than discovered
    #: when the compile starts reading a source nobody expected.
    connection_ids: Mapped[list | None] = mapped_column(JSONBType)

    #: Which product this plan targets, when the compile is product-scoped.
    #: NULL means a lake-scoped compile writing the shared layer.
    target_product_id: Mapped[uuid.UUID | None] = mapped_column(UUIDType)
    compile_scope: Mapped[str] = mapped_column(
        Text, nullable=False, server_default=text("'lake'")
    )

    summary: Mapped[dict | None] = mapped_column(JSONBType)

    #: THE TRUST AFFORDANCE. First-class, at equal visual weight to the plan
    #: body, never inside an accordion. An EMPTY list renders a warning, never a
    #: blank panel: "the Autopilot did not exclude anything -- check that your
    #: brief stated boundaries."
    will_not_do: Mapped[list] = mapped_column(
        JSONBType, nullable=False, server_default=text("'[]'::jsonb")
    )

    open_questions: Mapped[dict | None] = mapped_column(JSONBType)
    #: Copied from the cheap pass WITH EVIDENCE AND CONFIDENCE INTACT, so the
    #: plan shows "these two share 94% of email values" -- the number, not a hedge.
    reconciliation_findings: Mapped[dict | None] = mapped_column(JSONBType)

    #: Plan approval is the OPERATOR'S OWN approval against an ungated Dev lake.
    #: It deliberately does NOT enter the approval engine: routing it there
    #: would make `approver <> actor` refuse every plan approval in the product.
    #: A test asserts self-approval SUCCEEDS, because the next engineer to read
    #: that CHECK will otherwise "fix" this into a product that cannot approve
    #: a plan at all.
    approved_by: Mapped[uuid.UUID | None] = mapped_column(UUIDType)
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    ledger_entry_id: Mapped[uuid.UUID | None] = mapped_column(UUIDType)
    execution_job_id: Mapped[uuid.UUID | None] = mapped_column(UUIDType)

    __table_args__ = (
        tenant_unique("helix_composition_plans"),
        tenant_fk(
            table="helix_composition_plans",
            column="thread_id",
            parent="helix_autopilot_threads",
            ondelete="CASCADE",
        ),
        UniqueConstraint("org_id", "thread_id", "version", name="uq_helix_plans_version"),
        CheckConstraint(
            "state IN ('draft','revised','approved','superseded','executed')", name="state"
        ),
        CheckConstraint("compile_scope IN ('lake','product')", name="compile_scope"),
        # A product-scoped plan must name its product.
        CheckConstraint(
            "compile_scope <> 'product' OR target_product_id IS NOT NULL",
            name="product_scope_names_its_product",
        ),
        # At most one live plan per thread. Revising supersedes in the SAME
        # transaction, so there is never a moment with two.
        Index(
            "helix_composition_plans_live_uk",
            "org_id",
            "thread_id",
            unique=True,
            postgresql_where=text("state IN ('draft','revised','approved')"),
        ),
    )


class PlanItem(TenantMixin, TimestampMixin, DataClassMixin, HelixBase):
    """One line of the plan."""

    __tablename__ = "helix_plan_items"

    plan_id: Mapped[uuid.UUID] = mapped_column(UUIDType, nullable=False)
    ordinal: Mapped[int] = mapped_column(Integer, nullable=False)
    kind: Mapped[str] = mapped_column(Text, nullable=False)
    spec: Mapped[dict] = mapped_column(JSONBType, nullable=False)

    #: Applied mechanically when true; woven into an authoring prompt when
    #: false. Derived from `kind` via DETERMINISTIC_KINDS, never hand-set.
    deterministic: Mapped[bool] = mapped_column(Boolean, nullable=False)

    state: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("'planned'"))
    resulting_concept_id: Mapped[uuid.UUID | None] = mapped_column(UUIDType)
    executed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    error: Mapped[str | None] = mapped_column(Text)

    __table_args__ = (
        tenant_unique("helix_plan_items"),
        tenant_fk(
            table="helix_plan_items",
            column="plan_id",
            parent="helix_composition_plans",
            ondelete="CASCADE",
        ),
        UniqueConstraint("org_id", "plan_id", "ordinal", name="uq_helix_plan_items_ordinal"),
        CheckConstraint(
            "kind IN ('entity','table_mapping','join_rule','glossary_term','business_rule',"
            "'metric','document_taxonomy','sensitivity_tag','dq_queue','exclusion',"
            "'pending_source')",
            name="kind",
        ),
        CheckConstraint(
            "state IN ('planned','executing','done','skipped','failed')", name="state"
        ),
    )


class MediationCheckpoint(TenantMixin, ProductScopeMixin, TimestampMixin, DataClassMixin, HelixBase):
    """Execution pauses here. **Nothing unresolved is ever guessed.**

    `product_id` is denormalised from `helix_jobs` for the same reason
    `lake_id` below is denormalised from the thread: the checkpoint queue is
    polled *while a run is paused*, which is exactly when nobody wants a join.
    NULL means the lake compile paused, and stays a legitimate value.
    """

    __tablename__ = "helix_mediation_checkpoints"

    thread_id: Mapped[uuid.UUID] = mapped_column(UUIDType, nullable=False)
    plan_id: Mapped[uuid.UUID | None] = mapped_column(UUIDType)
    execution_job_id: Mapped[uuid.UUID | None] = mapped_column(UUIDType)
    #: The RUN the checkpoint belongs to. `GET /compile/{runId}/checkpoint` is
    #: the route a paused run links to, and without this column that route is a
    #: join through helix_jobs to find a row the caller already named.
    run_id: Mapped[uuid.UUID | None] = mapped_column(UUIDType)
    #: Denormalised from the thread so the lake-scoped checkpoint list is one
    #: indexed read. The checkpoint queue is polled while a run is paused, which
    #: is exactly when nobody wants a join.
    lake_id: Mapped[uuid.UUID | None] = mapped_column(UUIDType)
    reconciliation_run_id: Mapped[uuid.UUID] = mapped_column(UUIDType, nullable=False)
    state: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("'open'"))
    #: UNIFY with unresolved_count > 0 is 409 autopilot.checkpoint.unresolved.
    unresolved_count: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default=text("0")
    )
    opened_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    resolved_by: Mapped[uuid.UUID | None] = mapped_column(UUIDType)

    __table_args__ = (
        tenant_unique("helix_mediation_checkpoints"),
        tenant_fk(
            table="helix_mediation_checkpoints",
            column="thread_id",
            parent="helix_autopilot_threads",
            ondelete="CASCADE",
        ),
        CheckConstraint("state IN ('open','resolved','cancelled')", name="state"),
        CheckConstraint(
            "state <> 'resolved' OR unresolved_count = 0",
            name="resolved_means_nothing_left",
        ),
        tenant_fk(
            table="helix_mediation_checkpoints",
            column="product_id",
            parent="helix_context_products",
        ),
        # `product_id` joins the key because the open-checkpoint poll is now
        # per layer: a paused Product A run must not appear as a pending
        # decision in Product B's cockpit.
        Index("ix_helix_mediation_open", "org_id", "product_id", "state"),
        Index(
            "ix_helix_mediation_run",
            "org_id",
            "run_id",
            postgresql_where=text("run_id IS NOT NULL"),
        ),
    )


class ToolInvocation(TenantMixin, TimestampMixin, DataClassMixin, HelixBase):
    """Every Autopilot tool call, ledgered like any consumer's.

    The platform's own agent lives under the platform's own observability.
    """

    __tablename__ = "helix_tool_invocations"

    thread_id: Mapped[uuid.UUID | None] = mapped_column(UUIDType)
    lake_id: Mapped[uuid.UUID | None] = mapped_column(UUIDType)
    tool_name: Mapped[str] = mapped_column(Text, nullable=False)

    #: DEFECT S6. Nullable with no CHECK in the shipped schema, which permits an
    #: Autopilot-sourced row with a NULL principal -- an unattributable act,
    #: which is precisely what dual attribution exists to prevent. The CHECK
    #: below closes it.
    acting_as_user_id: Mapped[uuid.UUID | None] = mapped_column(UUIDType)
    actor_kind: Mapped[str] = mapped_column(Text, nullable=False)

    arguments: Mapped[dict | None] = mapped_column(JSONBType)
    outcome: Mapped[str | None] = mapped_column(Text)
    error_code: Mapped[str | None] = mapped_column(Text)
    duration_ms: Mapped[int | None] = mapped_column(Integer)
    ledger_entry_id: Mapped[uuid.UUID | None] = mapped_column(UUIDType)

    __table_args__ = (
        tenant_unique("helix_tool_invocations"),
        CheckConstraint(
            "actor_kind IN ('user','autopilot','service_account','system')", name="actor_kind"
        ),
        # DEFECT S6, closed: an autopilot act always names the human it acted for.
        CheckConstraint(
            "actor_kind <> 'autopilot' OR acting_as_user_id IS NOT NULL",
            name="autopilot_act_is_attributable",
        ),
        Index("ix_helix_tool_invocations_thread", "org_id", "thread_id", text("created_at DESC")),
    )


class TaskSlotMapping(TenantMixin, TimestampMixin, DataClassMixin, HelixBase):
    """Which model serves which slot, with the judge carve-out enforced."""

    __tablename__ = "helix_task_slot_mappings"

    workspace_id: Mapped[uuid.UUID | None] = mapped_column(UUIDType)
    lake_id: Mapped[uuid.UUID | None] = mapped_column(UUIDType)
    stage: Mapped[str | None] = mapped_column(Text)
    slot_key: Mapped[str] = mapped_column(Text, nullable=False)
    fallback_order: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default=text("0")
    )

    model_group_id: Mapped[uuid.UUID | None] = mapped_column(UUIDType)
    #: DEFECT S1. The shipped trigger reads model_family from a table the
    #: rewrite deletes, and the column lives on the GROUP not the endpoint --
    #: so the trigger will not compile after the rewrite. Denormalised here and
    #: checked in application code plus the CI view.
    model_family: Mapped[str | None] = mapped_column(Text)
    model_endpoint_id: Mapped[uuid.UUID | None] = mapped_column(UUIDType)

    #: DEFECT S7. `workload_class` appears zero times in all 5,383 lines of the
    #: shipped pack, so the degradation order -- authoring, evaluation,
    #: maintenance, consumption -- had nothing to degrade on. Not retrofittable
    #: for historical attribution, so it goes in now.
    workload_class: Mapped[str | None] = mapped_column(Text)

    created_by: Mapped[uuid.UUID | None] = mapped_column(UUIDType)
    approval_request_id: Mapped[uuid.UUID | None] = mapped_column(UUIDType)

    __table_args__ = (
        tenant_unique("helix_task_slot_mappings"),
        CheckConstraint(
            "workload_class IS NULL OR workload_class IN "
            "('authoring','evaluation','maintenance','consumption')",
            name="workload_class",
        ),
        # DEFECT S3. The shipped UNIQUE treats NULL lake_id as distinct, so
        # unlimited duplicate WORKSPACE-level mappings are insertable and the
        # resolver silently picks one. NULLS NOT DISTINCT is the fix.
        Index(
            "helix_task_slot_mappings_uk",
            "org_id",
            "workspace_id",
            "lake_id",
            "stage",
            "slot_key",
            "fallback_order",
            unique=True,
            postgresql_nulls_not_distinct=True,
        ),
        Index("ix_helix_task_slot_mappings_slot", "org_id", "slot_key", "fallback_order"),
    )
