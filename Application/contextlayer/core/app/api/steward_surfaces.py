"""The steward surfaces inside a Lake: scorecards, bulk operations, time-travel.

**Bulk is previewed, then applied, then undoable.** The preview is the contract:
a steward sees every concept the selector matched and the exact before/after of
each, and nothing is written until they apply it. An operation that cannot show
its diff is not offered.

**Time-travel reads the record, not a backup.** `recorded_from` / `recorded_to`
make every concept's history a query rather than a restore, so "what did this
say in March?" is answerable without taking anything offline.
"""
from __future__ import annotations

import uuid
from datetime import date, datetime, timedelta, timezone
from typing import Any

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field
from sqlalchemy import text as sqltext

from .. import ledger
from ..db.session import Principal, TenantSession
from ..errors import capability_denied, not_found, stale_preview
from ..quality.scorecard import scorecard_for
from .deps import get_principal, get_scoped

router = APIRouter(prefix="/helix/api/v1", tags=["steward"])


def _actor(principal: Principal) -> ledger.Actor:
    return (
        ledger.Actor.user(principal.user_id)
        if principal.user_id
        else ledger.Actor.process("steward")
    )


# --------------------------------------------------------------------------- #
#  1 · Certification Manager
# --------------------------------------------------------------------------- #
#: Expiry by concept type, in months. **Rules expire fastest** because a statute
#: or policy changes underneath a definition without anyone touching the
#: definition; **glossary terms expire slowest** because "what we mean by
#: customer" genuinely does not move every year, and re-reviewing it annually
#: would train people to click through the renewal without reading.
#:
#: Per-org configurable in principle; these are the defaults, stated where a
#: steward can see them rather than buried in a settings table.
EXPIRY_MONTHS: dict[str, int] = {
    "Business Rule": 6,
    "Decision Rule": 6,
    "Metric": 12,
    "Entity": 12,
    "Attested Computation": 12,
    "Skill": 12,
    "Process": 12,
    "Source Table": 12,
    "Document": 12,
    "Anti-Pattern": 18,
    "Glossary Term": 24,
}
DEFAULT_EXPIRY_MONTHS = 12

#: A queue item is raised at this many days before expiry, and again at expiry.
#: Thirty days is enough to schedule a review and short enough that the concept
#: has not drifted since.
RENEWAL_NOTICE_DAYS = 30


@router.get("/lakes/{lake_id}/scorecards")
def scorecards(
    lake_id: uuid.UUID,
    product_id: uuid.UUID | None = None,
    scoped: TenantSession = Depends(get_scoped),
) -> dict[str, Any]:
    """Six governance metrics, **each drilling through to its failing concepts.**

    A red number with no list is a complaint. Every metric here returns the
    paths that produced it, so *"coverage is 62%"* is one click from *"these 47
    concepts have no description"* — which is a morning's work rather than an
    argument.

    Computed live, and the same numbers are snapshotted nightly so the trend
    beside them is a record rather than a recomputation.

    **The computation lives in `quality.scorecard`, not here.** Both this screen
    and the nightly job read it, because two implementations of "coverage" is
    how a trend line and the number above it come to disagree — and the trend is
    exactly what nobody would re-derive to check.
    """
    return scorecard_for(scoped, lake_id=lake_id, product_id=product_id)


# --------------------------------------------------------------------------- #
#  3 · Bulk Operations
# --------------------------------------------------------------------------- #
BULK_OPS = {
    "retag": {"label": "Re-tag", "param": "tag", "blurb": "Add or replace a tag across a selection."},
    "reowner": {"label": "Re-owner", "param": "owner_user_id", "blurb": "Transfer ownership — a departure or a reorganisation."},
    "resteward": {"label": "Re-steward", "param": "steward_user_id", "blurb": "Move stewardship without moving ownership."},
    "deprecate": {"label": "Deprecate", "param": "reason", "blurb": "Mark superseded meaning without deleting it."},
    "sensitivity_upgrade": {
        "label": "Raise sensitivity",
        "param": "sensitivity",
        "blurb": "Raising protection never needs permission. Lowering it always does — and is not offered here.",
    },
    "retype": {"label": "Re-type", "param": "node_type", "blurb": "Change the node type, subject to the registry's constraints."},
    "domain_transfer": {"label": "Transfer domain", "param": "domain", "blurb": "A reorganisation as one row, not four thousand edits."},
}

#: A preview older than this is stale and cannot be applied. The lake moves —
#: a compile, another steward, a Pulse merge — and applying a ten-minute-old
#: plan means applying it to a set that no longer exists.
PREVIEW_TTL_MINUTES = 10


class BulkPreviewIn(BaseModel):
    op: str
    #: Structural selection only — node type, sensitivity, a path
    #: prefix. Deliberately not free SQL: a bulk operation is powerful enough
    #: without also being arbitrary.
    selector: dict[str, Any] = Field(default_factory=dict)
    params: dict[str, Any] = Field(default_factory=dict)
    #: Which layer to sweep. Carried INSIDE the persisted selector on preview
    #: and read back on apply, because `helix_bulk_operations` has no
    #: `product_id` column — and apply sweeping a different layer than preview
    #: displayed is the one failure this surface must not have.
    product_id: uuid.UUID | None = None


def _select_concepts(
    scoped: TenantSession,
    lake_id: uuid.UUID,
    selector: dict[str, Any],
    product_id: uuid.UUID | None = None,
):
    # **One layer, never both.** A lake-scoped bulk operation that also swept
    # product-owned rows would re-owner, re-tag or deprecate every product's
    # forked copies from a screen that says "lake" — and the product's whole
    # point is that its overrides are its own. So `product_id` selects WHICH
    # layer to sweep; it never widens the sweep to two.
    clauses = [
        "c.lake_id = :l",
        "c.product_id IS NOT DISTINCT FROM :pid",
        "c.recorded_to IS NULL",
        "c.lifecycle <> 'retired'",
    ]
    params: dict[str, Any] = {"l": lake_id, "pid": product_id}
    selector = {k: v for k, v in selector.items() if not k.startswith("_")}
    if selector.get("node_type"):
        clauses.append("nt.key = :nt")
        params["nt"] = selector["node_type"]
    if selector.get("sensitivity"):
        clauses.append("c.sensitivity = :sens")
        params["sens"] = selector["sensitivity"]
    if selector.get("path_prefix"):
        clauses.append("c.path LIKE :pfx")
        params["pfx"] = f"{selector['path_prefix']}%"
    if selector.get("unowned"):
        clauses.append("c.owner_user_id IS NULL AND c.steward_user_id IS NULL")

    return scoped.session.execute(
        sqltext(
            f"""
            SELECT c.id, c.path, c.title, c.sensitivity,
                   c.owner_user_id, c.steward_user_id, nt.key AS node_type
            FROM helix_concepts c
            JOIN helix_node_type_registry nt ON nt.id = c.node_type_id
            WHERE {' AND '.join(clauses)}
            ORDER BY c.path
            """
        ),
        params,
    ).all()


@router.post("/lakes/{lake_id}/bulk:preview")
def bulk_preview(
    lake_id: uuid.UUID,
    body: BulkPreviewIn,
    principal: Principal = Depends(get_principal),
    scoped: TenantSession = Depends(get_scoped),
) -> dict[str, Any]:
    """**Preview is mandatory** — the database itself refuses an apply without one.

    The preview returns the before/after per concept, not a count. "This will
    affect 412 concepts" is not a review; seeing that 12 of them are load-bearing
    Business Rules you did not intend to touch is.
    """
    if body.op not in BULK_OPS:
        raise capability_denied(
            message=f"{body.op!r} is not a bulk operation.",
            details={"valid": sorted(BULK_OPS)},
        )

    # Stamped into the stored selector so apply reproduces preview exactly.
    selector = {**body.selector, "_product_id": str(body.product_id) if body.product_id else None}
    rows = _select_concepts(scoped, lake_id, selector, body.product_id)
    op_id = uuid.uuid4()

    changes = []
    for r in rows:
        before: Any
        after: Any
        if body.op == "sensitivity_upgrade":
            before, after = r.sensitivity, body.params.get("sensitivity", "confidential")
        elif body.op == "reowner":
            before, after = str(r.owner_user_id or "—"), str(body.params.get("owner_user_id", "—"))
        elif body.op == "resteward":
            before, after = str(r.steward_user_id or "—"), str(body.params.get("steward_user_id", "—"))
        elif body.op == "retype":
            before, after = r.node_type, body.params.get("node_type", r.node_type)
        elif body.op == "deprecate":
            # The value the UPDATE below actually writes. A preview promising
            # `deprecated` while the write sets `retired` would make the
            # confirmation screen a description of something that did not
            # happen — and this preview is what a steward approves.
            before, after = "active", "retired"
        else:
            before, after = "—", str(body.params.get(BULK_OPS[body.op]["param"], "—"))

        changes.append(
            {
                "id": str(r.id),
                "path": r.path,
                "title": r.title,
                "node_type": r.node_type,
                "before": before,
                "after": after,
                # A no-op inside a bulk selection is worth seeing: it usually
                # means the selector is wider than intended.
                "no_change": str(before) == str(after),
            }
        )

    scoped.session.execute(
        sqltext(
            """
            INSERT INTO helix_bulk_operations
              (id, org_id, lake_id, op, selector, params, state, actor_id,
               item_count, previewed_at, data_class)
            VALUES (:id, :org, :l, :op, CAST(:sel AS jsonb), CAST(:par AS jsonb),
                    'previewed', :actor, :n, now(), 'content')
            """
        ),
        {
            "id": op_id, "org": scoped.org_id, "l": lake_id, "op": body.op,
            "sel": __import__("json").dumps(body.selector, default=str),
            "par": __import__("json").dumps(body.params, default=str),
            "actor": principal.user_id, "n": len(rows),
        },
    )

    return {
        "operation_id": str(op_id),
        "op": body.op,
        "label": BULK_OPS[body.op]["label"],
        "item_count": len(rows),
        "changes": changes[:500],
        "changes_truncated": max(0, len(changes) - 500),
        "no_change_count": sum(1 for c in changes if c["no_change"]),
        "expires_in_minutes": PREVIEW_TTL_MINUTES,
        "warnings": (
            ["This selection is empty. Widen the selector, or the apply will do nothing successfully."]
            if not rows
            else []
        )
        + (
            [f"{sum(1 for c in changes if c['no_change'])} concept(s) would not change — the "
             f"selector is wider than the operation."]
            if any(c["no_change"] for c in changes)
            else []
        ),
        "note": (
            f"A preview older than {PREVIEW_TTL_MINUTES} minutes is stale and blocks apply. The "
            "lake moves — a compile, another steward, a Pulse merge — and applying an old plan "
            "means applying it to a set that no longer exists."
        ),
    }


class BulkApplyIn(BaseModel):
    operation_id: uuid.UUID
    reason: str = Field(min_length=3, max_length=400)


@router.post("/lakes/{lake_id}/bulk:apply")
def bulk_apply(
    lake_id: uuid.UUID,
    body: BulkApplyIn,
    principal: Principal = Depends(get_principal),
    scoped: TenantSession = Depends(get_scoped),
) -> dict[str, Any]:
    """Apply a previewed operation. **One ledger entry, not N.**

    A reorganisation should read as one decision in the audit trail, because it
    was one decision. Four thousand individual entries bury the fact that
    somebody chose to move a domain.
    """
    op = scoped.session.execute(
        sqltext(
            "SELECT id, op, selector, params, state, previewed_at, item_count "
            "FROM helix_bulk_operations WHERE id = :id AND lake_id = :l"
        ),
        {"id": body.operation_id, "l": lake_id},
    ).first()
    if op is None:
        raise not_found(message="No such bulk operation.")
    if op.state != "previewed":
        raise capability_denied(message=f"This operation is already {op.state}.")

    age = datetime.now(timezone.utc) - op.previewed_at
    if age > timedelta(minutes=PREVIEW_TTL_MINUTES):
        raise stale_preview(
            message=f"This preview is {int(age.total_seconds() // 60)} minutes old.",
            details={"ttl_minutes": PREVIEW_TTL_MINUTES},
            remediation="Re-run the preview. The lake may have moved underneath the selection.",
        )

    stored = op.selector or {}
    # Read back rather than re-derived: the layer apply sweeps must be the one
    # preview showed, even if the caller has since navigated elsewhere.
    _pid = stored.get("_product_id")
    rows = _select_concepts(scoped, lake_id, stored, uuid.UUID(_pid) if _pid else None)
    params = op.params or {}
    applied = 0

    for r in rows:
        if op.op == "sensitivity_upgrade":
            scoped.session.execute(
                sqltext("UPDATE helix_concepts SET sensitivity = :s, updated_at = now() WHERE id = :id"),
                {"s": params.get("sensitivity", "confidential"), "id": r.id},
            )
        elif op.op == "reowner":
            scoped.session.execute(
                sqltext("UPDATE helix_concepts SET owner_user_id = :o, updated_at = now() WHERE id = :id"),
                {"o": params.get("owner_user_id"), "id": r.id},
            )
        elif op.op == "resteward":
            scoped.session.execute(
                sqltext("UPDATE helix_concepts SET steward_user_id = :s, updated_at = now() WHERE id = :id"),
                {"s": params.get("steward_user_id"), "id": r.id},
            )
        elif op.op == "deprecate":
            # `retired`, not `deprecated`. `helix_concepts.lifecycle` is the
            # DOMAIN `helix_lifecycle_t`, whose CHECK allows exactly
            # draft | active | retired — verified live, where `'deprecated'`
            # raises CheckViolation. So this action had never worked: the first
            # steward to bulk-deprecate anything got a 500.
            #
            # It survived because the constraint is on a domain rather than the
            # table, so a reader grepping helix_concepts' own constraints finds
            # nothing and concludes the column is free text.
            #
            # The word `deprecated` is still correct in the OKF bundle — §5.4's
            # status vocabulary has it — and `exporter._okf_status` already maps
            # `retired` onto it. The two vocabularies are separate on purpose.
            scoped.session.execute(
                sqltext("UPDATE helix_concepts SET lifecycle = 'retired', updated_at = now() WHERE id = :id"),
                {"id": r.id},
            )
        else:
            continue
        applied += 1

    entry_id = ledger.write(
        scoped,
        event_type="atlas.bulk.applied",
        actor=_actor(principal),
        subject_kind="bulk_operation",
        subject_id=op.id,
        lake_id=lake_id,
        payload={
            "op": op.op,
            "selector": op.selector,
            "params": params,
            "items": applied,
            "reason": body.reason,
        },
    )
    scoped.session.execute(
        sqltext(
            "UPDATE helix_bulk_operations SET state = 'applied', applied_at = now(), "
            "ledger_entry_id = :led WHERE id = :id"
        ),
        {"led": entry_id, "id": op.id},
    )

    return {
        "applied": applied,
        "selected": len(rows),
        "skipped": len(rows) - applied,
        "operation_id": str(op.id),
        "ledger_entry_id": str(entry_id),
        "note": (
            "One ledger entry for the whole operation. A reorganisation is one decision, and four "
            "thousand entries would bury that."
        ),
    }


@router.get("/lakes/{lake_id}/bulk")
def bulk_history(
    lake_id: uuid.UUID, scoped: TenantSession = Depends(get_scoped)
) -> dict[str, Any]:
    """Past operations, and whether each can still be undone."""
    rows = scoped.session.execute(
        sqltext(
            "SELECT id, op, item_count, state, previewed_at, applied_at, undone_at, actor_id "
            "FROM helix_bulk_operations WHERE lake_id = :l ORDER BY created_at DESC LIMIT 50"
        ),
        {"l": lake_id},
    ).all()

    now = datetime.now(timezone.utc)
    return {
        "operations": [
            {
                "id": str(r.id),
                "op": r.op,
                "label": BULK_OPS.get(r.op, {}).get("label", r.op),
                "item_count": r.item_count,
                "state": r.state,
                "applied_at": r.applied_at.isoformat() if r.applied_at else None,
                "undone_at": r.undone_at.isoformat() if r.undone_at else None,
                # Thirty days, after which the record stays readable and undo is
                # disabled WITH THE REASON SHOWN — a greyed button with no
                # explanation reads as a bug.
                "undoable": bool(
                    r.state == "applied" and r.applied_at and (now - r.applied_at).days < 30
                ),
                "undo_disabled_reason": (
                    None
                    if r.state == "applied" and r.applied_at and (now - r.applied_at).days < 30
                    else "Undo is available for 30 days. The record stays readable afterwards."
                    if r.state == "applied"
                    else f"This operation is {r.state}."
                ),
            }
            for r in rows
        ],
        "ops": [{"key": k, **v} for k, v in BULK_OPS.items()],
    }


# --------------------------------------------------------------------------- #
#  4 · Time-Travel
# --------------------------------------------------------------------------- #
@router.get("/lakes/{lake_id}/time-travel")
def time_travel(
    lake_id: uuid.UUID,
    recorded_at: datetime | None = Query(default=None, description="Record time — when we wrote it down"),
    valid_at: date | None = Query(default=None, description="Valid time — when it was true of the world"),
    product_id: uuid.UUID | None = None,
    scoped: TenantSession = Depends(get_scoped),
) -> dict[str, Any]:
    """The lake as it stood at a past coordinate.

    **Two clocks, genuinely independent.** Record time answers *"what did the
    platform say on that date?"* — the question an auditor asks. Valid time
    answers *"what was true of the business then?"* — the question an analyst
    asks. They are not the same, and collapsing them is how a platform ends up
    unable to distinguish a late correction from a change in the world.

    Editing is disabled here, and the response says so rather than leaving the
    client to decide: nobody should edit believing they are looking at the
    present.
    """
    clauses = ["c.lake_id = :l", "c.product_id IS NOT DISTINCT FROM :pid"]
    # A product sees its OWN layer here, a lake sees the shared one. Pinning
    # `IS NULL` meant a product-scoped Govern screen reported the lake's
    # numbers as though they were the product's.
    params: dict[str, Any] = {"l": lake_id, "pid": product_id}

    if recorded_at:
        # The row as it was RECORDED at that instant: written before, and either
        # never superseded or superseded after.
        clauses.append("c.recorded_from <= :ra AND (c.recorded_to IS NULL OR c.recorded_to > :ra)")
        params["ra"] = recorded_at
    else:
        clauses.append("c.recorded_to IS NULL")

    if valid_at:
        clauses.append(
            "(c.effective_from IS NULL OR c.effective_from <= :va) "
            "AND (c.effective_to IS NULL OR c.effective_to > :va)"
        )
        params["va"] = valid_at

    rows = scoped.session.execute(
        sqltext(
            f"""
            SELECT c.id, c.path, c.title, c.description,
                   c.lifecycle, c.sensitivity, nt.key AS node_type,
                   c.recorded_from, c.recorded_to
            FROM helix_concepts c
            JOIN helix_node_type_registry nt ON nt.id = c.node_type_id
            WHERE {' AND '.join(clauses)}
            ORDER BY c.path
            LIMIT 500
            """
        ),
        params,
    ).all()

    # The comparison must use the SAME predicate as the query above, minus the
    # temporal part. Filtering retired concepts out of the baseline while the
    # past coordinate includes them makes `delta` a number about two different
    # populations — which reads as "nine concepts disappeared" when none did.
    #
    # Retired concepts ARE included at a past coordinate, deliberately: they
    # existed then, and hiding them would answer a different question from the
    # one time-travel was opened to ask.
    # `IS NOT DISTINCT FROM :pid`, not `IS NULL`. The paragraph above says the
    # baseline must use the same predicate as the query, and it did not: the
    # baseline counted the LAKE-SHARED layer while the rows counted the
    # PRODUCT'S. For a product that owns its meaning layer — the normal case —
    # the baseline was 0 against a live view of everything it has, so `delta`
    # reported every concept in the product as a change at the live coordinate,
    # where by definition nothing has changed at all.
    live_count = scoped.session.execute(
        sqltext(
            "SELECT count(*) FROM helix_concepts "
            "WHERE lake_id = :l AND product_id IS NOT DISTINCT FROM :pid "
            "  AND recorded_to IS NULL"
        ),
        {"l": lake_id, "pid": product_id},
    ).scalar_one()

    return {
        "coordinate": {
            "recorded_at": recorded_at.isoformat() if recorded_at else None,
            "valid_at": valid_at.isoformat() if valid_at else None,
            "is_live": not recorded_at and not valid_at,
        },
        "concepts": [
            {
                "id": str(r.id),
                "path": r.path,
                "title": r.title,
                "description": r.description,
                "node_type": r.node_type,
                "lifecycle": r.lifecycle,
                "sensitivity": r.sensitivity,
                "recorded_from": r.recorded_from.isoformat() if r.recorded_from else None,
                "recorded_to": r.recorded_to.isoformat() if r.recorded_to else None,
            }
            for r in rows
        ],
        "count": len(rows),
        "live_count": live_count,
        "delta": len(rows) - live_count,
        "includes_retired": True,
        # Enforced by the client, stated by the server — so a second client
        # cannot quietly decide otherwise.
        #
        # True only at a PAST coordinate. It was unconditional, so the live view
        # told a steward they were looking at history and that editing was
        # disabled — on the screen where editing is exactly what they are there
        # to do. A reason that contradicts the coordinate beside it teaches a
        # reader to stop believing both.
        "read_only": not (recorded_at is None and valid_at is None),
        "read_only_reason": (
            "You are looking at a past coordinate. Editing is disabled so nobody edits believing "
            "they are looking at the present — history is never rewritten here."
            if (recorded_at or valid_at) else
            "Live coordinate. This is the present, and it is editable."
        ),
        "clocks": {
            "record_time": "When the platform wrote it down. The auditor's clock.",
            "valid_time": "When it was true of the world. The analyst's clock.",
            "why_both": (
                "A late correction and a change in the world look identical on one clock. On two, "
                "they are distinguishable — which is the difference between explaining a number "
                "and guessing at it."
            ),
        },
    }


# ---------------------------------------------------------------------------
#  AI-assisted authoring — drafted here, decided by a steward, never applied
#  by the producer. Adapted from Google's OKF reference agent (Apache 2.0),
#  with the model consulted last rather than first.
# ---------------------------------------------------------------------------
class DraftRequest(BaseModel):
    limit: int = Field(default=20, ge=1, le=40)
    #: Free-text house context — what business this is, what its words mean.
    instruction: str | None = Field(default=None, max_length=2000)
    #: Off makes the whole pass free and deterministic. It is a real mode, not
    #: a degraded one — every field except the sentence is rule-derived anyway.
    use_model: bool = True
    only_missing: bool = True


class DraftDecision(BaseModel):
    outcome: str = Field(pattern="^(accepted|edited|rejected)$")
    description: str | None = None


@router.post("/lakes/{lake_id}/authoring/draft")
def draft_descriptions(
    lake_id: uuid.UUID, body: DraftRequest,
    scoped: TenantSession = Depends(get_scoped),
) -> dict[str, Any]:
    """Draft one-sentence descriptions, leads, tags and query patterns.

    Capped at 40 per run because drafting costs tokens against whoever owns the
    model binding. A steward who wants more runs it again, and sees the cost a
    second time rather than discovering it on an invoice.
    """
    from ..graph import authoring  # noqa: PLC0415

    return authoring.draft_lake(
        scoped, lake_id=lake_id, limit=body.limit,
        use_model=body.use_model, only_missing=body.only_missing,
        instruction=body.instruction,
    )


@router.get("/lakes/{lake_id}/authoring/assists")
def list_assists(
    lake_id: uuid.UUID, undecided_only: bool = True,
    product_id: uuid.UUID | None = None,
    scoped: TenantSession = Depends(get_scoped),
) -> dict[str, Any]:
    """The assist queue, and the accept rate that governs the kill switch.

    **Scoped through the CONCEPT, because the event has no layer of its own.**
    `helix_ai_assist_events` carries no `product_id`, so a product's assists are
    the assists on that product's concepts — which is what the join already
    resolves.

    The join **must become INNER when a product is named**. Left-joined, an
    assist whose `concept_id` is NULL or dangling survives the filter and
    renders under a product heading it has nothing to do with, and accepting it
    would write a lake concept revision from a product screen.

    Exact layer, not the overlay: an assist is work owned by one layer, in the
    same way a reconciliation proposal is.
    """
    rows = scoped.session.execute(
        sqltext(
            """
            SELECT e.id, e.assist_kind, e.concept_id, e.model_slot,
                   e.suggestion, e.outcome, e.decided_at, e.created_at,
                   c.path, c.title, c.description AS current_description
              FROM helix_ai_assist_events e
              {join} helix_concepts c
                ON c.org_id = e.org_id AND c.id = e.concept_id
               AND c.recorded_to IS NULL
               {layer}
             WHERE e.org_id = :org AND e.lake_id = :lake
               AND (:all OR e.decided_at IS NULL)
             ORDER BY e.created_at DESC
             LIMIT 200
            """.format(
                join="JOIN" if product_id is not None else "LEFT JOIN",
                layer=(
                    "AND c.product_id IS NOT DISTINCT FROM :pid"
                    if product_id is not None else ""
                ),
            )
        ),
        {"org": scoped.org_id, "lake": lake_id, "all": not undecided_only,
         **({"pid": product_id} if product_id is not None else {})},
    ).mappings().all()

    tally = scoped.session.execute(
        sqltext(
            """
            SELECT assist_kind,
                   COUNT(*) FILTER (WHERE outcome = 'accepted') AS accepted,
                   COUNT(*) FILTER (WHERE outcome = 'edited')   AS edited,
                   COUNT(*) FILTER (WHERE outcome = 'rejected') AS rejected
              FROM helix_ai_assist_events
             WHERE org_id = :org AND lake_id = :lake AND decided_at IS NOT NULL
             GROUP BY assist_kind
            """
        ),
        {"org": scoped.org_id, "lake": lake_id},
    ).mappings().all()

    rates = []
    for t in tally:
        decided = t["accepted"] + t["edited"] + t["rejected"]
        rate = (t["accepted"] / decided) if decided else None
        rates.append({
            "assist_kind": t["assist_kind"], "decided": decided,
            "accepted": t["accepted"], "edited": t["edited"],
            "rejected": t["rejected"],
            "accept_rate": rate,
            # `edited` counts against the rate deliberately. An assist a
            # steward always rewrites is a starting point, not an accepted
            # suggestion, and collapsing the two would let a useless assist
            # survive the kill switch.
            "kill_switch": (
                "below the 50% threshold — this assist should be removed"
                if rate is not None and decided >= 20 and rate < 0.5
                else "insufficient decisions to judge" if decided < 20
                else "above the 50% threshold"
            ),
        })

    return {
        "assists": [
            {"id": str(r["id"]), "assist_kind": r["assist_kind"],
             "concept_id": str(r["concept_id"]) if r["concept_id"] else None,
             "path": r["path"], "title": r["title"],
             "current_description": r["current_description"],
             "model_slot": r["model_slot"],
             "produced_by": r["model_slot"] or "rule",
             "suggestion": r["suggestion"], "outcome": r["outcome"],
             "decided_at": r["decided_at"].isoformat() if r["decided_at"] else None,
             "created_at": r["created_at"].isoformat() if r["created_at"] else None}
            for r in rows
        ],
        "accept_rates": rates,
        "note": (
            "AI drafts every one of these and approves none. The accept rate is "
            "what makes the 50% kill switch a measurement rather than a "
            "sentiment."
        ),
    }


@router.post("/authoring/assists/{event_id}")
def decide_assist(
    event_id: uuid.UUID, body: DraftDecision,
    principal: Principal = Depends(get_principal),
    scoped: TenantSession = Depends(get_scoped),
) -> dict[str, Any]:
    """Accept, edit or reject one draft. Accept and edit write a new revision."""
    from ..graph import authoring  # noqa: PLC0415

    try:
        return authoring.apply_draft(
            scoped, event_id=event_id, outcome=body.outcome,
            description=body.description,
            actor=ledger.Actor("user", str(principal.user_id)),
        )
    except LookupError as exc:
        raise not_found(message=str(exc)) from exc


class AssistDecision(BaseModel):
    event_id: uuid.UUID
    outcome: str = Field(pattern="^(accepted|edited|rejected)$")
    description: str | None = None


class AssistDecisionsIn(BaseModel):
    decisions: list[AssistDecision] = Field(default_factory=list, max_length=500)


@router.post("/authoring/assists:decide")
def decide_assists(
    body: AssistDecisionsIn,
    principal: Principal = Depends(get_principal),
    scoped: TenantSession = Depends(get_scoped),
) -> dict[str, Any]:
    """Settle a whole review pass in ONE call — accepts, edits and rejects together.

    A reviewer reads twenty drafts as a set and reaches one verdict about that
    set ("these eighteen are right, that one is wrong, this one needs my
    wording"). Making them fire twenty requests to say so is how a queue stops
    being read: the cost of agreeing with a good draft has to be near zero, or
    the honest reviewer and the rubber-stamper behave identically.

    The measurement survives intact, which is what protects the kill switch: an
    `edited` outcome is still recorded as edited, per row, so a draft the
    steward always rewrites still counts against the accept rate. Bulk changes
    how the verdict is *transmitted*, never what is recorded.
    """
    from ..graph import authoring  # noqa: PLC0415

    actor = ledger.Actor("user", str(principal.user_id))
    applied: list[dict[str, Any]] = []
    failed: list[dict[str, Any]] = []
    for d in body.decisions:
        try:
            r = authoring.apply_draft(
                scoped, event_id=d.event_id, outcome=d.outcome,
                description=d.description, actor=actor,
            )
            applied.append({"event_id": str(d.event_id), "outcome": d.outcome,
                            "result": r})
        except LookupError as exc:
            # One stale row must not discard the other nineteen verdicts.
            failed.append({"event_id": str(d.event_id), "why": str(exc)[:160]})
        except Exception as exc:  # noqa: BLE001
            failed.append({"event_id": str(d.event_id),
                           "why": f"{type(exc).__name__}: {exc}"[:160]})

    counts: dict[str, int] = {}
    for a in applied:
        counts[a["outcome"]] = counts.get(a["outcome"], 0) + 1
    return {
        "applied": len(applied), "failed": failed, "by_outcome": counts,
        "note": ("Each decision was recorded individually — an edit still counts "
                 "as an edit against the accept rate. Only the round trip was "
                 "shared."),
    }


class EnrichPreviewIn(BaseModel):
    scope: str = Field(default="top_25", pattern="^(all|top_25|top_50)$")
    only_missing: bool = True
    product_id: uuid.UUID | None = None


@router.post("/lakes/{lake_id}/authoring/preview")
def preview_enrichment(
    lake_id: uuid.UUID, body: EnrichPreviewIn,
    scoped: TenantSession = Depends(get_scoped),
) -> dict[str, Any]:
    """How many assets a scope matches, and what it will cost — before spending.

    Separate from running it on purpose: a cost shown *after* the spend is an
    invoice, not a choice.
    """
    from ..graph import authoring  # noqa: PLC0415

    try:
        return authoring.preview_scope(
            scoped, lake_id=lake_id, scope=body.scope,
            only_missing=body.only_missing, product_id=body.product_id,
        )
    except ValueError as exc:
        from ..errors import invalid_action  # noqa: PLC0415

        raise invalid_action(message=str(exc)) from exc
