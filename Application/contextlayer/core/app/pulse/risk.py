"""How much a change is allowed to do on its own — the four risk classes.

**The defect this replaces.** Pulse had two derivation implementations with two
meaning-level vocabularies, and their intersection was empty:

    events.MEANING_LEVEL = {schema_change, doc_added, doc_modified, doc_removed}
                           ← matches the helix_change_events.kind CHECK
    derive.MEANING_LEVEL = {column_added, column_removed, column_type_changed,
                            table_removed, passage_changed, document_removed}
                           ← matches nothing the database can store

So feeding the live endpoint a genuinely captured event classified every one of
them as data-level: the gate the module exists for could not fire from a real
event, only from a hand-authored body using the other vocabulary. Confirmed by
the deployment matrix, which computes the intersection and reports `pulse.gate`
as `disabled`.

**Why `derive`'s vocabulary is not simply deleted.** Its distinctions are the
useful ones — a column ADDED and a column REMOVED are not the same risk, and
collapsing both to `schema_change` throws away the difference a steward needs.
The mistake was where they lived: as event *kinds*, which the CHECK constrains,
rather than as a reading of what the event *says*. The capture side already
records the detail (`build_routes.py` writes `{"columns": [...]}` for a new
object and `{"added": [...], "removed": [...]}` for a changed one) and the
planner discarded it.

So the kind stays the storable set, the detail supplies the granularity, and
this module is the one place that turns the pair into a decision.

**The four classes, and why a boolean was not enough.** `meaning_level` as a
flag forced every schema change into "stop and ask a human", which is how a
review queue becomes something people clear without reading. A new column
nobody models yet is not the same event as a column three metrics are grounded
in disappearing.
"""

from __future__ import annotations

from typing import Any

#: Recompute and move on. The graph never held this value, so nothing in it can
#: be wrong — a changed row is the source being the source.
SAFE_REFRESH = "safe_refresh"

#: Run, but write CANDIDATES only. New material may carry meaning no concept
#: covers; proposing it is useful, applying it unreviewed is standing rule 2.
PROPOSAL_ONLY = "proposal_only"

#: Stop. A human decides before anything downstream moves, because something a
#: published definition depends on has changed underneath it.
REVIEW_REQUIRED = "review_required"

#: Stop, and say that the definition is now unsupportable. Its grounding is
#: gone — not changed, gone — so re-running would produce a concept citing
#: something that no longer exists.
BLOCKED = "blocked"

#: Ordered least-to-most restrictive. A bucket of events takes the MAXIMUM,
#: never the average: one removed column in a batch of a thousand row changes
#: makes the batch review-required, and a scheme that let the majority win would
#: be a scheme for hiding exactly the event that mattered.
ORDER = (SAFE_REFRESH, PROPOSAL_ONLY, REVIEW_REQUIRED, BLOCKED)

#: Which classes may execute without a human. The gate, as data.
AUTOMATIC = frozenset({SAFE_REFRESH, PROPOSAL_ONLY})


def escalate(a: str, b: str) -> str:
    """The more restrictive of two classes."""
    return a if ORDER.index(a) >= ORDER.index(b) else b


def classify(kind: str, detail: Any = None) -> tuple[str, str]:
    """`(risk_class, why)` for one captured change event.

    `why` is returned rather than looked up later because it is what the review
    item says to a steward, and a class with no sentence attached is a number
    somebody has to interpret.
    """
    d = detail if isinstance(detail, dict) else {}
    change = str(d.get("change") or "")

    # ---- data ------------------------------------------------------------- #
    if kind == "row_change":
        return SAFE_REFRESH, (
            "Rows changed. The graph never held these values, so nothing it "
            "asserts can be wrong — only its aggregates need recomputing."
        )

    # ---- schema ----------------------------------------------------------- #
    if kind == "schema_change":
        # TWO VOCABULARIES, ON PURPOSE.
        #
        # The discovery route now diffs through `spi.diff_schema`, which speaks
        # per-column kinds — `column_added`, `column_removed`, `column_retyped`
        # — while older stored events carry aggregate `added` / `removed` lists.
        # Both are read here so a Pulse tab that already holds history keeps
        # classifying it, rather than every pre-existing event silently falling
        # through to the "shape unknown" branch.
        removed = [c for c in (d.get("removed") or []) if c]
        added = [c for c in (d.get("added") or []) if c]
        if change == "column_removed" and d.get("column"):
            removed = [d["column"]]
        if change == "column_added" and d.get("column"):
            added = [d["column"]]

        if change == "column_retyped":
            return REVIEW_REQUIRED, (
                f"Column {d.get('column', '?')} changed type from "
                f"{d.get('from', '?')} to {d.get('to', '?')}. A metric that "
                f"summed an integer now sums something else, and the query may "
                f"still succeed — which is what makes a retype more dangerous "
                f"than a drop."
            )

        if change == "content_changed":
            return REVIEW_REQUIRED, (
                "The source content changed while its structure did not. Every "
                "passage, quote and citation drawn from the old content is "
                "still in the graph and may no longer appear in the source."
            )

        if change == "object_removed" or d.get("object_removed"):
            return BLOCKED, (
                "The source object is gone. Every concept grounded in it now "
                "cites something that does not exist, and re-deriving would "
                "produce definitions with no evidence behind them."
            )
        if removed:
            return REVIEW_REQUIRED, (
                f"{len(removed)} column(s) removed ({', '.join(removed[:4])}). "
                f"A concept or metric may be grounded in one of them, and a "
                f"definition whose column vanished cannot be refreshed into "
                f"correctness."
            )
        if change == "object_added" or added:
            return PROPOSAL_ONLY, (
                f"{len(added) or len(d.get('columns') or [])} new column(s) or "
                f"object(s). New material may carry meaning no concept covers "
                f"yet — worth proposing, never worth applying unreviewed."
            )
        # A schema change we cannot read the shape of. The conservative answer,
        # because "we do not know what changed" is not evidence that it was
        # harmless.
        return REVIEW_REQUIRED, (
            "The schema changed and the event does not say how. Treated as "
            "review-required rather than assumed safe."
        )

    # ---- documents -------------------------------------------------------- #
    if kind == "doc_removed":
        return BLOCKED, (
            "A source document is gone. Any concept whose only citation was in "
            "it can no longer be supported by evidence."
        )
    if kind == "doc_modified":
        return REVIEW_REQUIRED, (
            "The text a definition was drawn from has been edited. The "
            "definition may no longer match its source, and only a reader can "
            "say whether it still does."
        )
    if kind == "doc_added":
        return PROPOSAL_ONLY, (
            "A new document may define concepts the lake does not have, or "
            "contradict ones it does. Both are proposals."
        )

    # An unrecognised kind. The CHECK constraint should make this unreachable;
    # if it is reached, the honest answer is the restrictive one — a kind
    # nobody has classified is not a kind anybody has cleared.
    return REVIEW_REQUIRED, (
        f"`{kind}` is not a classified change kind, so it was not assumed safe."
    )


def for_events(events: list[dict[str, Any]]) -> tuple[str, list[str]]:
    """The class for a whole debounced bucket, and the reasons behind it.

    MAXIMUM, not majority. Ten thousand row changes and one dropped column is a
    review-required batch: the one event that matters must not be outvoted by
    the ones that do not.
    """
    worst = SAFE_REFRESH
    reasons: list[str] = []
    for e in events:
        cls, why = classify(str(e.get("kind") or ""), e.get("detail"))
        if cls == worst and why in reasons:
            continue
        if ORDER.index(cls) > ORDER.index(worst):
            worst = cls
        if why not in reasons:
            reasons.append(why)
    # The reasons for the DECIDING class first — a steward reading a truncated
    # list must see why it stopped, not why most of it was fine.
    return worst, reasons[:6]
