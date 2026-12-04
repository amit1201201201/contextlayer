"""The Context Learning Loop.

Every other part of the platform makes context trustworthy **at a point in
time**. None of them makes it get better on its own. That is the difference
between a governed knowledge base and a *compounding* one.

The whole document reduces to one ruling, and it is never bent:

> **A signal is never an edit.** Learning never silently changes Prod meaning.
> Every learned change enters production exactly where new meaning does —
> through Dev → Test → Prod with the eval floor and human approval — and it is
> not *done* when it ships, only when the signal that caused it has measurably
> moved, or it is reverted. Feedback is data; the promotion is the change.

Two design consequences show up as columns here:

**A vote never touches the graph.** It does not mutate a concept, a link, a
certification or a retrieval weight. It only raises a proposal's rank in a queue
a human still works.

**Measure by evidence, not by elapsed time.** A flat two-week window is wrong in
both directions — it reverts a good change on a low-traffic intent before the
evidence could exist, and wastes a month on one that proved itself in three
days. So re-measurement runs until it accumulates at least the ``n`` of its own
baseline, with a 90-day cap that resolves to ``shipped_inconclusive`` and
**never to a revert**: reverting on absent evidence is the same error as
shipping on it.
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
    Numeric,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from ..db.base import HelixBase
from ..db.types import JSONBType, UUIDType
from ._mixins import (
    DataClassMixin,
    TenantMixin,
    TimestampMixin,
    tenant_fk,
    tenant_unique,
)

#: Eleven signals. Nine already existed scattered across the platform; only the
#: two votes and the preference harvest are net-new capture. The loop is mostly
#: wiring existing outputs into existing inputs.
ORIGIN_SIGNALS = (
    "utilization", "answer_vote", "artifact_vote", "quality_event", "coverage_gap",
    "eval_regression", "grounding_failure", "preference", "drift", "contradiction",
    "change_request", "scorecard",
)

#: Per-signal windows and thresholds. A threshold with no period is not a
#: threshold: "retrieved 400 times, never cited" screams over a day and is noise
#: over a year.
SIGNAL_CADENCE: dict[str, dict] = {
    # Deterministic and unambiguous -- one broken citation is a defect, not a trend.
    "grounding_failure": {"window_days": None, "fires_on": "any failure"},
    "eval_regression": {"window_days": None, "fires_on": "any pass->fail flip"},
    "drift": {"window_days": None, "fires_on": "any authoritative_for disagreement"},
    # Volume-gated, NOT time-gated: the minimum is what stops a niche concept
    # looking like dead weight for being rare.
    "utilization": {"window_days": 30, "min_retrievals": 50, "fires_on": "cited/retrieved < 0.05"},
    # DISTINCT IDENTITIES, not vote count -- five votes from one agent is one
    # opinion repeated, which is exactly the brigade case.
    "answer_vote": {"window_days": 14, "min_distinct_identities": 5},
    "quality_event": {"window_days": 14, "fires_on": "rate exceeds trailing baseline"},
    # The slowest to accumulate, because nobody reports it. A longer window is
    # the price of catching the unknown-unknown.
    "coverage_gap": {"window_days": 30, "min_questions": 10, "min_consumers": 3},
}


class LearningChannel(TenantMixin, TimestampMixin, DataClassMixin, HelixBase):
    """One signal channel, per workspace. **Off until a human turns it on.**

    These are analyses over an organisation's own questions and edits, so a
    tenant is entitled to decide whether they run at all and when. Activation is
    an approved act; **deactivation is deliberately easier**, because stopping an
    analysis of your own people's questions should never queue behind an
    approval.

    **The first run of any channel is a dry run.** It reports *"this would have
    raised 34 proposals"* with the list and writes nothing until a human accepts
    — because a channel's thresholds are guesses until they meet real traffic,
    and a first run that dumps 300 proposals into a queue teaches a team to
    ignore that queue permanently.

    The carve-out: in-path deterministic assertions are **not** a channel and
    cannot be deactivated. They run on 100% of traffic as a guardrail.
    **Detection is a control; aggregation is learning.**
    """

    __tablename__ = "helix_learning_channels"

    workspace_id: Mapped[uuid.UUID] = mapped_column(UUIDType, nullable=False)
    signal: Mapped[str] = mapped_column(Text, nullable=False)
    state: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("'off'"))
    run_mode: Mapped[str | None] = mapped_column(Text)
    schedule_cron: Mapped[str | None] = mapped_column(Text)
    window_days: Mapped[int | None] = mapped_column(Integer)
    thresholds: Mapped[dict | None] = mapped_column(JSONBType)

    activated_by: Mapped[uuid.UUID | None] = mapped_column(UUIDType)
    activated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    approval_request_id: Mapped[uuid.UUID | None] = mapped_column(UUIDType)

    dry_run_completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    dry_run_would_have_raised: Mapped[int | None] = mapped_column(Integer)
    last_run_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        tenant_unique("helix_learning_channels"),
        UniqueConstraint(
            "org_id", "workspace_id", "signal", name="uq_helix_learning_channels"
        ),
        CheckConstraint("state IN ('off','dry_run','live')", name="state"),
        CheckConstraint(
            "run_mode IS NULL OR run_mode IN ('manual','scheduled','event_driven')",
            name="run_mode",
        ),
        # Live is unreachable without a completed dry run. The discipline is
        # structural rather than procedural.
        CheckConstraint(
            "state <> 'live' OR dry_run_completed_at IS NOT NULL",
            name="live_requires_a_dry_run",
        ),
        CheckConstraint(
            "state = 'off' OR activated_by IS NOT NULL", name="activation_names_a_human"
        ),
    )


class ImprovementProposal(TenantMixin, TimestampMixin, DataClassMixin, HelixBase):
    """The measurement object — the spine of "proven or reverted".

    Mutable Atlas-plane working state, **not a ledger row**: the ledger *proves*,
    this is *worked*. It is the same conflict/proposal card the reconciliation
    and inference queues already render, with a different origin.
    """

    __tablename__ = "helix_improvement_proposals"

    lake_id: Mapped[uuid.UUID] = mapped_column(UUIDType, nullable=False)
    title: Mapped[str] = mapped_column(Text, nullable=False)
    origin_signal: Mapped[str] = mapped_column(Text, nullable=False)
    channel: Mapped[str] = mapped_column(Text, nullable=False)
    target_metric: Mapped[str] = mapped_column(Text, nullable=False)

    #: ledger_ids, question clusters, preference pairs. Evidence reads off the
    #: ledger or an existing queue -- never a sampled trace.
    evidence_refs: Mapped[dict] = mapped_column(
        JSONBType, nullable=False, server_default=text("'{}'::jsonb")
    )
    #: Never a rate without its n.
    baseline: Mapped[dict | None] = mapped_column(JSONBType)
    predicted_delta: Mapped[dict | None] = mapped_column(JSONBType)
    #: The SAME signal, re-measured post-promotion.
    measured_delta: Mapped[dict | None] = mapped_column(JSONBType)

    confidence: Mapped[float | None] = mapped_column(Numeric)
    #: Weighted by AUTHORITY, not volume: one steward correction outranks fifty
    #: consumer thumbs. Per-consumer influence is capped so no single
    #: high-volume agent can bend retrieval to its own traffic.
    authority_weight: Mapped[float | None] = mapped_column(Numeric)
    distinct_identities: Mapped[int | None] = mapped_column(Integer)

    outcome: Mapped[str] = mapped_column(
        Text, nullable=False, server_default=text("'in_review'")
    )
    #: A down-vote is a COMPLAINT UNTIL REPRODUCED against the pinned version.
    reproduced_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    reproduced_ledger_id: Mapped[uuid.UUID | None] = mapped_column(UUIDType)

    queue_item_id: Mapped[uuid.UUID | None] = mapped_column(UUIDType)
    resulting_proposal_id: Mapped[uuid.UUID | None] = mapped_column(UUIDType)
    eval_case_id: Mapped[uuid.UUID | None] = mapped_column(UUIDType)

    window_start: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    window_end: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    #: Keyed to n, not to the calendar; hard cap 90 days.
    measure_after: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    #: Cooldown, always expiring -- a permanent suppression is a silent decision.
    suppressed_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        tenant_unique("helix_improvement_proposals"),
        tenant_fk(
            table="helix_improvement_proposals", column="lake_id", parent="helix_lakes"
        ),
        CheckConstraint(
            "origin_signal IN ('utilization','answer_vote','artifact_vote','quality_event',"
            "'coverage_gap','eval_regression','grounding_failure','preference','drift',"
            "'contradiction','change_request','scorecard')",
            name="origin_signal",
        ),
        CheckConstraint(
            "channel IN ('context_edit','retrieval_rank','eval_case','shield_rule','routing',"
            "'concept_draft','split','merge','certify')",
            name="channel",
        ),
        CheckConstraint(
            "outcome IN ('in_review','in_flight','shipped_improved','shipped_no_move_reverted',"
            "'shipped_inconclusive','rejected','suppressed')",
            name="outcome",
        ),
        # A shipped-and-measured outcome must carry its measurement. Without
        # this the headline "% measurably improved" is unfalsifiable.
        CheckConstraint(
            "outcome NOT IN ('shipped_improved','shipped_no_move_reverted') "
            "OR measured_delta IS NOT NULL",
            name="shipped_carries_measurement",
        ),
        Index("ix_helix_improvement_proposals_rank", "org_id", "lake_id", "outcome"),
        Index(
            "ix_helix_improvement_proposals_measuring",
            "org_id",
            "measure_after",
            postgresql_where=text("outcome = 'in_flight'"),
        ),
    )


class PreferencePair(TenantMixin, TimestampMixin, DataClassMixin, HelixBase):
    """*(model-produced → human-preferred)* — the counterfactual.

    Minting an eval case from a wrong answer keeps *what it should have been*
    and discards the pair, which is the stronger signal because it carries what
    was actually chosen against what was offered.

    **Evidence, never a live edit.** A pair is attached to a candidate ranker
    version or model mapping that is then eval-gated and human-approved. It never
    tunes something serving Prod: that is reward-hacking with no test partition.
    """

    __tablename__ = "helix_preference_pairs"

    lake_id: Mapped[uuid.UUID] = mapped_column(UUIDType, nullable=False)
    improvement_proposal_id: Mapped[uuid.UUID | None] = mapped_column(UUIDType)
    source_ledger_id: Mapped[uuid.UUID | None] = mapped_column(UUIDType)
    kind: Mapped[str] = mapped_column(Text, nullable=False)
    rejected: Mapped[dict] = mapped_column(JSONBType, nullable=False)
    preferred: Mapped[dict] = mapped_column(JSONBType, nullable=False)
    adjudicated_by: Mapped[uuid.UUID | None] = mapped_column(UUIDType)
    #: The candidate this is evidence FOR. Null means unattached evidence.
    candidate_ref: Mapped[str | None] = mapped_column(Text)
    #: Held out of any training/tuning set used to produce the candidate.
    held_out: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=text("false")
    )

    __table_args__ = (
        tenant_unique("helix_preference_pairs"),
        tenant_fk(table="helix_preference_pairs", column="lake_id", parent="helix_lakes"),
        CheckConstraint(
            "kind IN ('retrieval_set','synthesis','authoring','routing')", name="kind"
        ),
    )
