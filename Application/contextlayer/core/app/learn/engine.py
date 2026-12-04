"""The Context Improvement Engine — signals become **proposals**, never edits.

The shape is inviolable::

    SIGNAL → AGGREGATE + ATTRIBUTE + THRESHOLD → CANDIDATE IMPROVEMENT
           → the Learn backlog → A HUMAN decides to pursue it
           → an ordinary Lake edit → Dev→Test→Prod → MEASURED IMPACT

**Why aggregation is the whole game.** A single thumb-down is noise; a single
retrieved-never-cited event is a coincidence. The engine's only job is to turn
raw signals into a *ranked queue of typed proposals*, each carrying its
evidence.

> **A vote never touches the graph.** It never mutates a concept, a link, a
> certification or a retrieval weight. It only raises a proposal's rank in a
> queue a human still works.

And feedback is **untrusted input**, so it is weighted by **authority, not
volume** — one expert correction outranks fifty consumer thumbs, encoded as a
weight and never as a democracy.
"""
from __future__ import annotations

import json
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Sequence

from sqlalchemy import text as sqltext

from .. import ledger
from ..db.session import TenantSession
from ..models.learn import SIGNAL_CADENCE

#: Authority weights. One steward correction outranks fifty consumer thumbs.
#: A democracy here would mean the loudest consumer defines the glossary.
AUTHORITY_WEIGHT = {
    "steward": 5.0,
    "reviewer": 4.0,
    "domain_expert": 3.0,
    "creator": 2.0,
    "consumer": 1.0,
    "service_account": 0.5,
}

#: No single consumer may contribute more than this share of a cluster's weight.
#: The ranking-side analogue of a source-dominance rule: without it one
#: high-volume agent bends retrieval to its own traffic.
PER_CONSUMER_CAP = 0.4


@dataclass
class Signal:
    origin: str
    subject_id: uuid.UUID | None
    subject_path: str | None
    actor_id: uuid.UUID | None
    actor_role: str
    evidence: dict[str, Any]
    observed_at: datetime


def channel_is_live(
    scoped: TenantSession, *, workspace_id: uuid.UUID, signal: str
) -> tuple[bool, str]:
    """**Every channel is off until a human turns it on.**

    These are analyses over an organisation's own questions and edits, so the
    tenant decides whether they run at all. Activation is an approved act;
    deactivation is deliberately easier — stopping an analysis of your own
    people's questions should never queue behind an approval.
    """
    row = scoped.session.execute(
        sqltext(
            "SELECT state, dry_run_completed_at FROM helix_learning_channels "
            "WHERE workspace_id = :ws AND signal = :s"
        ),
        {"ws": workspace_id, "s": signal},
    ).first()

    if row is None:
        return False, "channel not configured — off by default"
    if row.state == "off":
        return False, "channel is off"
    if row.state == "dry_run":
        return False, "channel is in dry run — proposals are reported, not written"
    return True, "live"


def aggregate(
    signals: Sequence[Signal], *, origin: str
) -> list[dict[str, Any]]:
    """Cluster, weight by authority, cap per consumer, apply the cadence.

    The cadence matters as much as the threshold: *"retrieved 400 times, never
    cited"* is a screaming signal over a day and noise over a year, so every
    aggregating signal declares what it counts, over how long, and how much is
    enough.
    """
    cadence = SIGNAL_CADENCE.get(origin, {})
    window_days = cadence.get("window_days")
    cutoff = (
        datetime.now(timezone.utc) - timedelta(days=window_days)
        if window_days else None
    )

    clusters: dict[str, dict[str, Any]] = {}
    for s in signals:
        if cutoff and s.observed_at < cutoff:
            continue
        key = s.subject_path or str(s.subject_id) or "unknown"
        cluster = clusters.setdefault(
            key,
            {"subject": key, "subject_id": s.subject_id, "signals": [],
             "identities": set(), "weight_by_actor": {}},
        )
        cluster["signals"].append(s)
        if s.actor_id:
            cluster["identities"].add(str(s.actor_id))
            w = AUTHORITY_WEIGHT.get(s.actor_role, 1.0)
            cluster["weight_by_actor"][str(s.actor_id)] = (
                cluster["weight_by_actor"].get(str(s.actor_id), 0.0) + w
            )

    out: list[dict[str, Any]] = []
    for cluster in clusters.values():
        raw_total = sum(cluster["weight_by_actor"].values()) or 0.0
        if raw_total <= 0:
            continue

        # Cap any single actor's share. Five votes from one agent is ONE opinion
        # repeated, which is exactly the brigade case a raw sum would reward.
        capped = 0.0
        for actor_weight in cluster["weight_by_actor"].values():
            capped += min(actor_weight, raw_total * PER_CONSUMER_CAP)

        distinct = len(cluster["identities"])

        if not _clears_threshold(origin, cadence, cluster, distinct):
            continue

        out.append(
            {
                "subject": cluster["subject"],
                "subject_id": cluster["subject_id"],
                "count": len(cluster["signals"]),
                # DISTINCT IDENTITIES, not vote count.
                "distinct_identities": distinct,
                "authority_weight": round(capped, 3),
                "evidence": [s.evidence for s in cluster["signals"][:20]],
                "window_days": window_days,
            }
        )

    out.sort(key=lambda c: -c["authority_weight"])
    return out


def _clears_threshold(origin, cadence, cluster, distinct: int) -> bool:
    if origin == "answer_vote":
        # Distinct identities, deliberately: a brigade or one loud consumer must
        # not trip a threshold.
        return distinct >= cadence.get("min_distinct_identities", 5)
    if origin == "utilization":
        # Volume-gated, not time-gated -- a rarely-seeded concept must not be
        # flagged as dead weight for being rare.
        retrieved = sum(
            int(s.evidence.get("retrieved", 0)) for s in cluster["signals"]
        )
        return retrieved >= cadence.get("min_retrievals", 50)
    if origin == "coverage_gap":
        return (
            len(cluster["signals"]) >= cadence.get("min_questions", 10)
            and distinct >= cadence.get("min_consumers", 3)
        )
    # Deterministic signals fire on any occurrence: one broken citation is a
    # defect, not a trend.
    return True


def raise_proposal(
    scoped: TenantSession,
    *,
    lake_id: uuid.UUID,
    origin_signal: str,
    channel: str,
    target_metric: str,
    cluster: dict[str, Any],
    actor: ledger.Actor,
    title: str | None = None,
    dry_run: bool = False,
) -> uuid.UUID | None:
    """Raise one improvement proposal. **Nothing in the graph changes.**

    In dry run it returns ``None`` and writes nothing: the first run of any
    channel reports *"this would have raised 34 proposals"* and waits for a
    human, because a channel's thresholds are guesses until they meet real
    traffic and a first run that dumps 300 proposals teaches a team to ignore
    the queue permanently.
    """
    if dry_run:
        return None

    proposal_id = uuid.uuid4()
    scoped.session.execute(
        sqltext(
            """
            INSERT INTO helix_improvement_proposals
              (id, org_id, lake_id, title, origin_signal, channel, target_metric,
               evidence_refs, baseline, confidence, authority_weight,
               distinct_identities, outcome, window_start, window_end, data_class)
            VALUES (:id, :org, :lake, :title, :origin, :channel, :metric,
                    CAST(:ev AS jsonb), CAST(:base AS jsonb), :conf, :weight,
                    :ident, 'in_review', :ws, now(), 'operational_metadata')
            """
        ),
        {
            "id": proposal_id, "org": scoped.org_id, "lake": lake_id,
            "title": title or f"{origin_signal} on {cluster['subject']}",
            "origin": origin_signal, "channel": channel, "metric": target_metric,
            "ev": json.dumps(cluster.get("evidence") or [], default=str),
            # Never a rate without its n.
            "base": json.dumps(
                {"n": cluster.get("count"), "distinct": cluster.get("distinct_identities")}
            ),
            "conf": min(0.95, cluster["authority_weight"] / 20.0),
            "weight": cluster["authority_weight"],
            "ident": cluster.get("distinct_identities"),
            "ws": datetime.now(timezone.utc) - timedelta(days=cluster.get("window_days") or 30),
        },
    )
    return proposal_id


def require_reproduction(
    scoped: TenantSession, *, proposal_id: uuid.UUID
) -> dict[str, Any]:
    """**A down-vote is a complaint until reproduced.**

    Acting on an unreproduced vote means changing governed meaning because
    someone was unhappy, which is exactly what a learning loop must not do. The
    ledger id resolves the exact answer, product version, SQL and citations, and
    the steward replays it against the pinned version before anything moves.
    """
    row = scoped.session.execute(
        sqltext(
            "SELECT reproduced_at, evidence_refs FROM helix_improvement_proposals "
            "WHERE id = :id"
        ),
        {"id": proposal_id},
    ).first()

    if row is None:
        from ..errors import not_found

        raise not_found(message="No such improvement proposal.")

    if row.reproduced_at is None:
        return {
            "actionable": False,
            "reason": (
                "Not yet reproduced. Replay the top-cited ledger entry against "
                "the pinned product version in the Playground, then adjudicate. "
                "A down-vote is a complaint until reproduced."
            ),
            "evidence": row.evidence_refs,
        }
    return {"actionable": True}


def measure(
    scoped: TenantSession, *, proposal_id: uuid.UUID, current_value: float, n: int
) -> dict[str, Any]:
    """Re-measure the **same** signal after promotion. Keyed to ``n``.

    A flat calendar window is wrong in both directions: it reverts a good change
    on a low-traffic intent before the evidence could possibly exist, and wastes
    a month on a high-traffic one that proved itself in three days.

    At the 90-day cap with insufficient ``n`` the outcome is
    ``shipped_inconclusive`` — **not reverted**. Reverting on absent evidence is
    the same error as shipping on it, and it would discard a change a human
    approved on evidence.
    """
    row = scoped.session.execute(
        sqltext(
            """
            SELECT baseline, target_metric, measure_after, window_start, outcome
            FROM helix_improvement_proposals WHERE id = :id
            """
        ),
        {"id": proposal_id},
    ).first()

    baseline = row.baseline or {}
    baseline_n = int(baseline.get("n") or 0)
    baseline_value = float(baseline.get("value") or 0)

    age_days = (
        datetime.now(timezone.utc) - (row.window_start or datetime.now(timezone.utc))
    ).days

    if n < baseline_n and age_days < 90:
        return {"outcome": "in_flight", "reason": f"n={n} of {baseline_n} needed"}

    if n < baseline_n and age_days >= 90:
        outcome = "shipped_inconclusive"
        reason = (
            f"90-day cap reached with n={n} against a baseline of {baseline_n}. "
            "There was never enough traffic to tell. NOT reverted: the human "
            "approval and the eval gate still stand."
        )
    elif _moved(row.target_metric, baseline_value, current_value):
        outcome = "shipped_improved"
        reason = f"{row.target_metric} moved from {baseline_value} to {current_value}."
    else:
        outcome = "shipped_no_move_reverted"
        reason = (
            f"{row.target_metric} did not move ({baseline_value} → {current_value}). "
            "Reopened and the generating pattern suppressed for a cooldown."
        )

    scoped.session.execute(
        sqltext(
            """
            UPDATE helix_improvement_proposals
            SET outcome = :o, measured_delta = CAST(:md AS jsonb),
                suppressed_until = CASE WHEN :o = 'shipped_no_move_reverted'
                                        THEN now() + interval '30 days' ELSE NULL END
            WHERE id = :id
            """
        ),
        {
            "o": outcome,
            "md": json.dumps({"value": current_value, "n": n, "reason": reason}),
            "id": proposal_id,
        },
    )
    return {"outcome": outcome, "reason": reason}


def _moved(metric: str, baseline: float, current: float) -> bool:
    """Direction depends on the metric. Down is good for a down-vote rate."""
    lower_is_better = metric in (
        "downvote_rate", "coverage_cluster_size", "report_wrong_rate"
    )
    if lower_is_better:
        return current < baseline * 0.9
    return current > baseline * 1.05


def health(scoped: TenantSession, *, lake_id: uuid.UUID | None = None) -> dict[str, Any]:
    """The Learning Loop Health figure — **the honest, falsifiable definition**.

    *"Of everything we learned and shipped, what fraction measurably improved?"*
    ``shipped_inconclusive`` is listed **separately** and excluded from the
    headline, because counting it either way would be a lie in one direction.
    """
    rows = scoped.session.execute(
        sqltext(
            """
            SELECT outcome, count(*) AS n FROM helix_improvement_proposals
            WHERE (CAST(:lake AS uuid) IS NULL OR lake_id = CAST(:lake AS uuid))
            GROUP BY outcome
            """
        ),
        {"lake": lake_id},
    ).all()

    counts = {r.outcome: r.n for r in rows}
    improved = counts.get("shipped_improved", 0)
    reverted = counts.get("shipped_no_move_reverted", 0)
    inconclusive = counts.get("shipped_inconclusive", 0)
    measurable = improved + reverted

    return {
        "generated": sum(counts.values()),
        "in_review": counts.get("in_review", 0),
        "in_flight": counts.get("in_flight", 0),
        "shipped_improved": improved,
        "shipped_no_move_reverted": reverted,
        "shipped_inconclusive": inconclusive,
        "pct_measurably_improved": (
            round(100.0 * improved / measurable, 1) if measurable else None
        ),
        "note": (
            "The headline excludes shipped_inconclusive: those changes were "
            "promoted and re-measured but never accumulated comparable n. "
            "Counting them as improvements would overstate; counting them as "
            "failures would revert good work on absent evidence."
        ),
    }
