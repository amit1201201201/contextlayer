"""
The derivation loop — what happens *after* a change event lands.

`events.py` normalises change into a `ChangeEvent`. This is the half that was
missing: turning an event into either silence or a review task, and getting that
choice right every time.

**The rule, in one line: data flows; meaning waits for a human.**

A patient's phone number changing is data. It flows — the source is the source,
the graph never held that value, and nothing needs deciding. A clause changing
in the policy that *defines* a business rule is meaning: the concept grounded in
that clause may now be wrong, and no amount of confidence justifies rewriting it
silently.

Four stages, and each exists because the naive version fails:

**MAP** — walk `grounded_in` backwards from what changed to the concepts that
depend on it. Without the closure you either refresh everything (expensive and
noisy) or refresh only direct matches (and miss the metric two hops away that is
now wrong).

**PLAN** — debounce. Ten thousand row changes in one table inside a minute are
one refresh, not ten thousand. A loop without this converts a bulk update into
a self-inflicted denial of service, and the first production bulk load finds it.

**EXECUTE** — do the data-level work: re-extract structure, re-embed changed
passages. Never touches meaning.

**GATE** — anything that would change what a concept *means* becomes a review
item naming the concepts affected. This is the stage the whole module exists for.

A fifth thing this does NOT do: resolve anything itself. Every gated item goes
to the queue that already exists, as a producer kind that already exists.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

from sqlalchemy import text as sqltext

if TYPE_CHECKING:  # pragma: no cover
    from ..db.session import TenantSession

#: How long changes to one target are collected before a refresh is planned.
#: Long enough that a bulk load collapses into one job, short enough that a
#: steward editing a document sees the consequence while still holding the
#: context of what they changed.
DEBOUNCE_SECONDS = 60

#: Depth for the `grounded_in` dependency walk. Bounded because a cycle in a
#: hand-authored graph would otherwise make this loop non-terminating, and a
#: worker that hangs takes the whole tier with it.
MAX_DEPTH = 4


#: Which change kinds can alter MEANING rather than only values.
#:
#: This is the load-bearing decision of the module, so it is a named table
#: rather than a condition buried in a branch. A kind absent from here flows
#: silently; a kind present here stops and asks.
#:
#: `row_changed` is deliberately NOT here. A changed row is the source being the
#: source — the graph never held that value, so nothing in it can be wrong.
MEANING_LEVEL: dict[str, str] = {
    "column_added": "A new column may carry meaning no concept covers yet.",
    "column_removed": "A concept may be grounded in a column that no longer exists.",
    "column_type_changed": "A metric computed over this column may now mean "
                           "something different.",
    "table_removed": "Every concept grounded in this table is now ungrounded.",
    "passage_changed": "The text that defines a concept has been edited. The "
                       "definition may no longer match its source.",
    "document_removed": "A concept's only citation has gone.",
}


@dataclass
class Impact:
    """One concept affected by one change, and how far away it was."""

    concept_id: uuid.UUID
    path: str
    title: str
    node_type: str
    depth: int
    #: The chain that made this concept dependent — the first entry is what
    #: actually changed. A blast radius without the path is a list a steward
    #: cannot argue with.
    via: list[str] = field(default_factory=list)


@dataclass
class DerivationResult:
    """What one derivation pass concluded."""

    events_seen: int = 0
    events_debounced: int = 0
    data_level: int = 0
    meaning_level: int = 0
    concepts_impacted: int = 0
    review_items: list[uuid.UUID] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return {
            "events_seen": self.events_seen,
            "events_debounced": self.events_debounced,
            "data_level_flowed": self.data_level,
            "meaning_level_gated": self.meaning_level,
            "concepts_impacted": self.concepts_impacted,
            "review_items": [str(i) for i in self.review_items],
            "notes": self.notes,
        }


# ---------------------------------------------------------------------------
#  MAP — from what changed to what depends on it
# ---------------------------------------------------------------------------
def impacted_by(
    scoped: "TenantSession",
    *,
    lake_id: uuid.UUID,
    resource: str | None = None,
    passage_id: uuid.UUID | None = None,
    max_depth: int = MAX_DEPTH,
    product_id: uuid.UUID | None = None,
) -> list[Impact]:
    """Every concept that depends on the thing that changed.

    Walks `grounded_in` and `derived_from` **backwards**: the seed is what
    changed, and each hop finds concepts that point at the previous layer. A
    metric derived from an entity grounded in a changed column is two hops out
    and is exactly the case a direct-match implementation misses.

    Cycle-guarded by a visited set rather than by depth alone, because a
    hand-authored graph can and does contain loops.
    """
    seeds = scoped.session.execute(
        sqltext(
            """
            SELECT c.id FROM helix_concepts c
             WHERE c.org_id = :org AND c.lake_id = :lake AND c.recorded_to IS NULL
               -- EXACT LAYER: the seed set for a blast radius must be the
               -- concepts THIS layer holds, or the walk reports another
               -- product's concepts as affected by this product's change.
               AND c.product_id IS NOT DISTINCT FROM :pid
               AND (
                    (CAST(:res AS text) IS NOT NULL
                     AND c.frontmatter->>'resource' = CAST(:res AS text))
                 OR (CAST(:passage AS uuid) IS NOT NULL AND EXISTS (
                        SELECT 1 FROM helix_passages p
                         WHERE p.org_id = c.org_id AND p.id = CAST(:passage AS uuid)
                           AND p.document_concept_id = c.id))
               )
            """
        ),
        {"org": scoped.org_id, "lake": lake_id,
         "res": resource, "pid": product_id,
         "passage": str(passage_id) if passage_id else None},
    ).scalars().all()

    if not seeds:
        return []

    seen: set[uuid.UUID] = set(seeds)
    frontier = list(seeds)
    impacts: list[Impact] = []

    for depth in range(1, max_depth + 1):
        if not frontier:
            break
        rows = scoped.session.execute(
            sqltext(
                """
                SELECT DISTINCT c.id, c.path, c.title, nt.key AS node_type,
                       tgt.path AS via_path
                  FROM helix_edges e
                  JOIN helix_edge_type_registry r
                    ON r.id = e.edge_type_id AND r.org_id = e.org_id
                  JOIN helix_concepts c
                    ON c.id = e.from_concept_id AND c.org_id = e.org_id
                   AND c.recorded_to IS NULL
                  JOIN helix_concepts tgt
                    ON tgt.id = e.to_concept_id AND tgt.org_id = e.org_id
                   AND tgt.recorded_to IS NULL
                  JOIN helix_node_type_registry nt
                    ON nt.id = c.node_type_id AND nt.org_id = c.org_id
                 WHERE e.org_id = :org AND e.lake_id = :lake
                   AND e.recorded_to IS NULL
                   AND e.proposal_state = 'accepted'
                   AND r.key IN ('grounded_in', 'derived_from', 'measures',
                                 'governs', 'part_of')
                   AND e.to_concept_id = ANY(:ids)
                """
            ),
            {"org": scoped.org_id, "lake": lake_id, "ids": frontier},
        ).all()

        nxt: list[uuid.UUID] = []
        for r in rows:
            if r.id in seen:
                continue  # visited-set guard, not depth alone
            seen.add(r.id)
            nxt.append(r.id)
            impacts.append(Impact(
                concept_id=r.id, path=r.path, title=r.title,
                node_type=r.node_type, depth=depth,
                via=[r.via_path],
            ))
        frontier = nxt

    return impacts


# ---------------------------------------------------------------------------
#  PLAN — debounce
# ---------------------------------------------------------------------------
def _debounce_key(
    lake_id: uuid.UUID, target: str, product_id: uuid.UUID | None = None
) -> str:
    """The collapse key, per LAYER.

    It hashed `lake:target` only, so two products watching the same table
    produced the same key — and the dedupe below then treated Product B's
    gated question as a duplicate of Product A's and UPDATEd A's row instead of
    raising B's. One product's steward answered a question the other product
    never saw.
    """
    return hashlib.sha256(
        f"{lake_id}:{product_id or ''}:{target}".encode()
    ).hexdigest()[:32]


def plan(
    scoped: "TenantSession",
    *,
    lake_id: uuid.UUID,
    events: list[dict[str, Any]],
    window_seconds: int = DEBOUNCE_SECONDS,
    product_id: uuid.UUID | None = None,
) -> tuple[list[dict[str, Any]], int]:
    """Collapse many events on one target into one unit of work.

    Ten thousand row changes in one table are one refresh. Without this the loop
    turns a routine bulk load into a self-inflicted outage, and it is the first
    thing a real customer's nightly ETL finds.

    Returns ``(planned, debounced_count)`` so the caller can report what it
    collapsed rather than quietly doing less work than it was asked for.
    """
    by_target: dict[str, dict[str, Any]] = {}
    debounced = 0

    for ev in events:
        target = str(ev.get("resource") or ev.get("passage_id") or "")
        kind = str(ev.get("kind", "row_changed"))
        # A meaning-level change is NEVER collapsed into a data-level one: two
        # column additions debounce together, but a column addition and a row
        # change are different work with different outcomes.
        key = f"{target}|{'meaning' if kind in MEANING_LEVEL else 'data'}"
        if key in by_target:
            by_target[key]["count"] += 1
            by_target[key]["kinds"].add(kind)
            debounced += 1
        else:
            by_target[key] = {
                "target": target, "kinds": {kind}, "count": 1,
                "meaning_level": kind in MEANING_LEVEL,
                "debounce_key": _debounce_key(lake_id, key, product_id),
                "window_ends": datetime.now(UTC) + timedelta(seconds=window_seconds),
                "sample": ev,
            }

    return list(by_target.values()), debounced


# ---------------------------------------------------------------------------
#  GATE — where meaning changes, a human decides
# ---------------------------------------------------------------------------
def derive(
    scoped: "TenantSession",
    *,
    lake_id: uuid.UUID,
    events: list[dict[str, Any]],
    dry_run: bool = False,
    product_id: uuid.UUID | None = None,
) -> DerivationResult:
    """Run one derivation pass over a batch of change events.

    Data-level changes are counted and pass through. Meaning-level changes are
    mapped through the dependency closure and gated into the review queue,
    naming every concept affected — because *"3 concepts affected"* without the
    names is a notification, not a task.
    """
    result = DerivationResult(events_seen=len(events))
    planned, debounced = plan(
        scoped, lake_id=lake_id, events=events, product_id=product_id
    )
    result.events_debounced = debounced

    for unit in planned:
        if not unit["meaning_level"]:
            # Flows. The source is the source; the graph never held this value,
            # so there is nothing in it that can now be wrong.
            result.data_level += unit["count"]
            continue

        sample = unit["sample"]
        impacts = impacted_by(
            scoped, lake_id=lake_id, product_id=product_id,
            resource=sample.get("resource"),
            passage_id=(uuid.UUID(sample["passage_id"])
                        if sample.get("passage_id") else None),
        )
        result.meaning_level += unit["count"]
        result.concepts_impacted += len(impacts)

        kinds = sorted(unit["kinds"])
        why = " ".join(MEANING_LEVEL[k] for k in kinds if k in MEANING_LEVEL)

        if not impacts:
            # Reported, not dropped. A meaning-level change grounding nothing is
            # usually a concept somebody forgot to ground, and silence there is
            # how a lake quietly stops covering its sources.
            result.notes.append(
                f"{unit['target']}: {', '.join(kinds)} — no concept is grounded "
                f"in this, so nothing was gated. Worth checking whether it "
                f"should be covered."
            )
            continue

        if dry_run:
            result.notes.append(
                f"{unit['target']}: would raise 1 review item naming "
                f"{len(impacts)} concept(s)."
            )
            continue

        # Dedupe by SELECT then INSERT-or-UPDATE rather than by `ON CONFLICT`.
        # The queue has no partial unique index on `(org_id, dedupe_key) WHERE
        # state IN ('open','claimed')`, and `ON CONFLICT` without one is not a
        # no-op — PostgreSQL refuses the statement outright.
        payload = {
                "org": scoped.org_id, "lake": lake_id, "pid": product_id,
                "dk": unit["debounce_key"],
                "title": f"{unit['target']} changed — {len(impacts)} concept(s) affected",
                "summary": why,
                "origin": kinds[0],
                "ev": json.dumps({
                    "target": unit["target"],
                    "kinds": kinds,
                    "event_count": unit["count"],
                    # Named, never counted. "3 concepts affected" is a
                    # notification; the list is a task.
                    "concepts": [
                        {"id": str(i.concept_id), "path": i.path, "title": i.title,
                         "node_type": i.node_type, "depth": i.depth, "via": i.via}
                        for i in impacts
                    ],
                }, default=str),
        }

        existing = scoped.session.execute(
            sqltext(
                """
                SELECT id FROM helix_review_queue_items
                 WHERE org_id = :org AND lake_id = :lake
                   AND product_id IS NOT DISTINCT FROM :pid
                   AND dedupe_key = :dk
                   AND state IN ('open', 'claimed')
                """
            ),
            {"org": scoped.org_id, "lake": lake_id, "pid": product_id,
             "dk": unit["debounce_key"]},
        ).scalar()

        if existing:
            # Re-enqueueing an open item refreshes its evidence rather than
            # adding a second row. A queue that multiplies under a bulk load is
            # a queue nobody reads.
            scoped.session.execute(
                sqltext(
                    """
                    UPDATE helix_review_queue_items
                       SET evidence_refs = CAST(:ev AS jsonb),
                           title = :title, summary = :summary, updated_at = now()
                     WHERE org_id = :org AND id = :id
                    """
                ),
                {"ev": payload["ev"], "title": payload["title"],
                 "summary": payload["summary"], "org": scoped.org_id, "id": existing},
            )
            result.review_items.append(existing)
            continue

        item_id = uuid.uuid4()
        payload["id"] = item_id
        scoped.session.execute(
            sqltext(
                """
                INSERT INTO helix_review_queue_items
                    (id, org_id, lake_id, product_id, kind, dedupe_key,
                     subject_kind, title, summary, origin_signal, channel,
                     evidence_refs, confidence, state, data_class)
                VALUES (:id, :org, :lake, :pid, 'schema_drift', :dk, 'concept',
                        :title, :summary, :origin, 'pulse',
                        CAST(:ev AS jsonb), 1.0, 'open', 'operational_metadata')
                """
            ),
            payload,
        )
        result.review_items.append(item_id)

    return result
