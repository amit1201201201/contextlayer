"""Mediation — the surface where a person settles what two systems disagree about.

The reconciler proposes and measures; nothing here writes meaning until somebody
decides. These routes are the door to that decision, and the drawer they feed is
mounted in **two** places — the Atlas conflict queue and the Autopilot thread —
because the same decision arrives from two directions and building it twice is
how the two drift.

Four things this surface has to show, and they are the four a reviewer actually
needs:

* **The measured number, with the query that produced it.** *"99.4% of CRM phone
  values appear in the HIS patient table"* is checkable. A confidence score
  alone is not, and a reviewer who cannot check is being asked to rubber-stamp.
* **The exceptions.** The 0.6% that did not match is where the real modelling
  question usually lives — a number change, a duplicate, a genuine second person.
* **Both sides, side by side.** Two column lists a person can read, not two ids.
* **`park` at equal weight to the rest.** A steward who cannot say *"I don't know
  yet"* will say something else, and that something else becomes a fact.

`unmeasured` is never rendered as `0%`. Zero means we looked and they share
nothing; unmeasured means we could not look, and collapsing the two turns a
question we failed to answer into a hypothesis we appear to have refuted.
"""

from __future__ import annotations

import uuid
from typing import Any

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy import text as sqltext

from ..db.session import Principal, TenantSession
from ..errors import not_found
from ..graph import reconcile
from ..ledger import Actor
from .deps import get_principal, get_scoped, requires

router = APIRouter(prefix="/helix/api/v1", tags=["reconciliation"])


#: What each decision means, in the words a steward would use. Served with the
#: proposal rather than hardcoded in the frontend, so the vocabulary has exactly
#: one home — the same reason the edge-type registry is a table.
DECISION_HELP: dict[str, dict[str, str]] = {
    "map": {
        "label": "Same thing — merge",
        "detail": "Creates one canonical entity above both. The source records "
                  "survive underneath, so you can still ask which system said what.",
        "weight": "This is the least reversible decision in the product.",
    },
    "keep_distinct": {
        "label": "Different things — keep apart",
        "detail": "Records that these must NOT be merged. A later run will not "
                  "raise this pair again.",
        "weight": "",
    },
    "accept_synonym": {
        "label": "Two names, one meaning",
        "detail": "Links them as synonyms so search finds one by the other. No "
                  "canonical entity is created.",
        "weight": "",
    },
    "set_system_of_record": {
        "label": "Both real — one is authoritative",
        "detail": "Both hold the fact; this one wins for the attributes you "
                  "name. Registers a drift check automatically.",
        "weight": "",
    },
    "add_mapping_rule": {
        "label": "Related by a transformation",
        "detail": "Not identical, but one derives from the other by a rule you "
                  "state.",
        "weight": "",
    },
    "reject": {
        "label": "The hypothesis is wrong",
        "detail": "Records why, so the next compile does not re-raise it.",
        "weight": "",
    },
    "park": {
        "label": "Not decidable yet",
        "detail": "Blocks nothing, guesses nothing, keeps its owner. Leaves the "
                  "active queue and stays findable.",
        "weight": "Parking is a real answer, not a failure to answer.",
    },
}


def _side(scoped: TenantSession, concept_id: uuid.UUID) -> dict[str, Any]:
    """One side of the card: what the source actually says."""
    row = scoped.session.execute(
        sqltext(
            """
            SELECT c.id, c.title, c.namespace, c.path, c.description,
                   c.frontmatter->>'resource' AS resource, c.body_md
              FROM helix_concepts c
             WHERE c.org_id = :org AND c.id = :id AND c.recorded_to IS NULL
            """
        ),
        {"org": scoped.org_id, "id": concept_id},
    ).first()
    if row is None:
        return {"id": str(concept_id), "missing": True}

    resource = row.resource or ""
    columns: list[dict[str, str]] = []
    if ":" in resource and "." in resource:
        schema, _, table = resource.split(":", 1)[1].partition(".")
        obj = scoped.session.execute(
            sqltext(
                """
                SELECT o.columns FROM helix_discovered_objects o
                  JOIN helix_connections k
                    ON k.id = o.connection_id AND k.org_id = o.org_id
                 WHERE o.org_id = :org AND o.schema_name = :s
                   AND o.object_name = :t AND k.name = :cn
                 LIMIT 1
                """
            ),
            {"org": scoped.org_id, "s": schema, "t": table,
             "cn": resource.split(":", 1)[0]},
        ).scalar()
        columns = [
            {"name": c.get("name", ""), "type": c.get("type") or c.get("data_type") or "",
             "nullable": bool(c.get("nullable", True))}
            for c in (obj or [])
        ]

    return {
        "id": str(row.id), "title": row.title, "namespace": row.namespace,
        "path": row.path, "description": row.description,
        "resource": row.resource,
        "columns": columns,
    }


@router.get("/lakes/{lake_id}/reconciliation")
def list_proposals(
    lake_id: uuid.UUID,
    state: str | None = None,
    product_id: uuid.UUID | None = None,
    scoped: TenantSession = Depends(get_scoped),
) -> dict[str, Any]:
    """The conflict queue for one **layer**.

    Sorted by confidence, but the sort is not the point — the counts by state
    are, because a queue whose parked pile is growing faster than its decided
    pile is telling you something a ranked list hides.

    **`product_id` filters to the exact layer, and the overlay form would be
    wrong here.** A proposal is a work item owned by one compile layer, not
    overlay content: widening to `IS NULL OR = :pid` would show a product
    operator shared-layer rows that their own UNIFY neither blocks on nor
    applies — a queue that cannot be cleared by clearing it. Omitted, the
    predicate is `NULL IS NOT DISTINCT FROM NULL`, so the lake Atlas keeps
    exactly the shared-layer queue it had.

    This is the visibility half of the MEDIATE gate narrowing. Without it the
    server makes Product B's run resumable while the browser still counts
    Product A's conflicts and refuses to offer resume — so the gate fix looks
    like it did nothing.
    """
    rows = scoped.session.execute(
        sqltext(
            """
            SELECT p.id, p.conflict_type, p.state, p.confidence, p.measured_pct,
                   p.proposed_action, p.left_ref, p.right_ref, p.created_at,
                   p.decided_by, p.decision_reason,
                   p.evidence->>'measurement_error' AS measurement_error,
                   p.evidence->>'name_similarity'   AS name_similarity,
                   p.evidence->>'shape_similarity'  AS shape_similarity,
                   -- The measurement, so the question carries its evidence.
                   -- Both directions, because the asymmetry IS the finding:
                   -- "all 7 absence records match an employee, 7 of 16
                   -- employees appear" says which table points at which, and
                   -- one blended number does not.
                   p.evidence->>'left_column'    AS left_column,
                   p.evidence->>'right_column'   AS right_column,
                   p.evidence->>'left_in_right'  AS left_in_right,
                   p.evidence->>'right_in_left'  AS right_in_left,
                   p.evidence->>'shared_distinct' AS shared_distinct,
                   p.evidence->>'direction'      AS direction,
                   p.evidence->>'low_cardinality' AS low_cardinality,
                   -- HOW THE ANSWER WAS READ, carried beside the answer.
                   --
                   -- `decision_reason` holds the reviewer's words verbatim.
                   -- Without these two a later reviewer sees "ask Priya" next
                   -- to a parked proposal and cannot tell whether a person
                   -- parked it deliberately or a model read the sentence that
                   -- way. Being able to disagree with the reading without
                   -- losing the words is the whole reason the two are stored
                   -- separately.
                   d.payload->>'interpreted_as'  AS interpreted_as,
                   d.payload->>'interpretation'  AS interpretation
              FROM helix_graph_proposals p
              LEFT JOIN LATERAL (
                  SELECT payload FROM helix_reconciliation_decisions
                   WHERE proposal_id = p.id AND org_id = p.org_id
                   ORDER BY created_at DESC LIMIT 1
              ) d ON TRUE
             WHERE p.org_id = :org AND p.lake_id = :lake
               AND p.product_id IS NOT DISTINCT FROM :pid
               AND (CAST(:state AS text) IS NULL OR p.state = CAST(:state AS text))
             ORDER BY p.state = 'proposed' DESC, p.confidence DESC NULLS LAST
            """
        ),
        {"org": scoped.org_id, "lake": lake_id, "state": state, "pid": product_id},
    ).all()

    counts = scoped.session.execute(
        sqltext(
            "SELECT state, count(*) FROM helix_graph_proposals "
            " WHERE org_id = :org AND lake_id = :lake "
            "   AND product_id IS NOT DISTINCT FROM :pid "
            " GROUP BY state"
        ),
        {"org": scoped.org_id, "lake": lake_id, "pid": product_id},
    ).all()

    return {
        "proposals": [
            {
                "id": str(r.id), "conflict_type": r.conflict_type, "state": r.state,
                "confidence": float(r.confidence) if r.confidence is not None else None,
                # None, never 0. "We could not look" and "they share nothing"
                # are different answers and must not render the same.
                "measured_pct": float(r.measured_pct) if r.measured_pct is not None else None,
                "proposed_action": r.proposed_action,
                "left_ref": r.left_ref, "right_ref": r.right_ref,
                "created_at": r.created_at.isoformat() if r.created_at else None,
                "decided": r.decided_by is not None,
                "decision_reason": r.decision_reason,
                "left_column": r.left_column,
                "right_column": r.right_column,
                "left_in_right": r.left_in_right,
                "right_in_left": r.right_in_left,
                "shared_distinct": r.shared_distinct,
                "direction": r.direction,
                "low_cardinality": r.low_cardinality == "true",
                "interpreted_as": r.interpreted_as,
                "interpretation": r.interpretation,
                "measurement_error": r.measurement_error,
                "signals": {"name_similarity": r.name_similarity,
                            "shape_similarity": r.shape_similarity},
            }
            for r in rows
        ],
        "counts": {r.state: r[1] for r in counts},
        "open": sum(r[1] for r in counts if r.state == "proposed"),
    }


@router.get("/reconciliation/{proposal_id}")
def get_proposal(
    proposal_id: uuid.UUID, scoped: TenantSession = Depends(get_scoped)
) -> dict[str, Any]:
    """One conflict card: both sides, the evidence, and what may be done."""
    r = scoped.session.execute(
        sqltext(
            """
            SELECT p.id, p.lake_id, p.conflict_type, p.state, p.confidence,
                   p.measured_pct, p.measurement_sql, p.exceptions, p.evidence,
                   p.proposed_action, p.left_ref, p.right_ref,
                   p.left_concept_id, p.right_concept_id,
                   p.decided_by, p.decided_at, p.decision_reason
              FROM helix_graph_proposals p
             WHERE p.org_id = :org AND p.id = :id
            """
        ),
        {"org": scoped.org_id, "id": proposal_id},
    ).first()
    if r is None:
        raise not_found(message="No such reconciliation proposal.")

    evidence = r.evidence or {}
    exceptions = (r.exceptions or {}).get("items", [])

    return {
        "id": str(r.id), "lake_id": str(r.lake_id),
        "conflict_type": r.conflict_type, "state": r.state,
        "confidence": float(r.confidence) if r.confidence is not None else None,
        "measured_pct": float(r.measured_pct) if r.measured_pct is not None else None,
        # Verbatim. A reviewer who cannot re-run the query is trusting us, which
        # is the opposite of what this screen is for.
        "measurement_sql": r.measurement_sql,
        "exceptions": exceptions,
        "measurement_error": evidence.get("measurement_error"),
        "evidence": evidence,
        "proposed_action": r.proposed_action,
        "left": _side(scoped, r.left_concept_id),
        "right": _side(scoped, r.right_concept_id),
        "decided": r.decided_by is not None,
        "decided_at": r.decided_at.isoformat() if r.decided_at else None,
        "decision_reason": r.decision_reason,
        "decisions": [
            {"key": k, **DECISION_HELP[k]}
            for k in sorted(reconcile.DECISIONS, key=lambda x: (x != "park", x))
        ],
    }


class DecideBody(BaseModel):
    decision: str = Field(min_length=1, max_length=40)
    reason: str | None = Field(default=None, max_length=2000)
    #: For `set_system_of_record`: which attributes this side wins.
    attributes: list[str] = Field(default_factory=list)
    surface: str = Field(default="atlas", max_length=32)


@router.post("/reconciliation/{proposal_id}:decide", dependencies=[Depends(requires("proposal.decide"))])
def decide_proposal(
    proposal_id: uuid.UUID,
    body: DecideBody,
    scoped: TenantSession = Depends(get_scoped),
    principal: Principal = Depends(get_principal),
) -> dict[str, Any]:
    """Record the decision. Still writes no meaning.

    Deciding and applying are separate on purpose: UNIFY applies, and it refuses
    while any proposal on the SAME LAYER is still open. That refusal is the one
    safeguard that makes all the others matter, so nothing here reaches past it.

    Per layer, not per lake: `compile_stages.unify` filters
    `p.product_id IS NOT DISTINCT FROM :pid`, so one product's unanswered
    question has never blocked another product's UNIFY — only the MEDIATE gate
    ahead of it used to, and that has been corrected to agree.
    """
    decision_id = reconcile.decide(
        scoped, proposal_id=proposal_id, decision=body.decision,
        decided_by=principal.user_id, actor=Actor.user(principal.user_id),
        reason=body.reason, surface=body.surface,
        payload={"attributes": body.attributes} if body.attributes else None,
    )
    return {"decision_id": str(decision_id), "state": "decided",
            "concepts_written": 0,
            "note": "Recorded. Run UNIFY to apply approved decisions; it will "
                    "refuse while any proposal on this layer is still open."}


class AnswerBody(BaseModel):
    """A reviewer's own words, plus the question they were shown."""

    answer: str = Field(min_length=1, max_length=2000)
    question: str = Field(default="", max_length=4000)
    surface: str = Field(default="compose", max_length=32)


@router.post(
    "/reconciliation/{proposal_id}:answer",
    dependencies=[Depends(requires("proposal.decide"))],
)
def answer_proposal(
    proposal_id: uuid.UUID,
    body: AnswerBody,
    scoped: TenantSession = Depends(get_scoped),
    principal: Principal = Depends(get_principal),
) -> dict[str, Any]:
    """Answer an identity question in your own words.

    Accept and Reject cover the easy half. Everything a reviewer actually
    knows -- *"same person, but payroll is authoritative"*, *"only from 2024
    onwards"*, *"ask Priya, she owns this"* -- had nowhere to go, so it was
    flattened into whichever of the two buttons was nearest and the knowledge
    was lost at the exact moment someone volunteered it.

    The model maps the sentence onto one of the seven decisions. It does not
    get to invent an eighth, and it may answer `unclear`, which parks the
    question rather than guessing -- a reader that cannot say "this does not
    settle it" will always find something to settle.

    **The reviewer's words are stored verbatim either way**, as the decision's
    reason. The interpretation is stored beside them, never instead of them: a
    later reviewer must be able to see that a person wrote "ask Priya" and that
    the system read it as `park`, and to disagree with the second without
    losing the first.
    """
    # The proposal names its own scope, and the model binding is held per
    # lake AND product -- passing neither resolves no model at all.
    scope = scoped.session.execute(
        sqltext(
            "SELECT lake_id, product_id FROM helix_graph_proposals WHERE id = :id"
        ),
        {"id": proposal_id},
    ).first()
    if scope is None:
        raise not_found(message="No such proposal.")

    reading = reconcile.interpret(
        scoped, question=body.question or "", answer=body.answer,
        lake_id=scope.lake_id, product_id=scope.product_id,
    )

    decision_id = reconcile.decide(
        scoped,
        proposal_id=proposal_id,
        decision=reading["action"],
        decided_by=principal.user_id,
        actor=Actor.user(principal.user_id),
        # VERBATIM. Not the model's paraphrase.
        reason=body.answer,
        surface=body.surface,
        payload={
            "answered_in_own_words": True,
            "interpreted_as": reading["action"],
            "interpretation": reading["why"],
            "interpreted_by_model": reading["interpreted"],
        },
    )
    return {
        "decision_id": str(decision_id),
        "action": reading["action"],
        "why": reading["why"],
        "interpreted": reading["interpreted"],
        "state": "decided",
        "note": (
            "Read as a decision and recorded with your exact words. It appears "
            "in Proposals with both, so a reviewer can disagree with the "
            "reading without losing what you said."
        ),
    }


class BulkDecideBody(BaseModel):
    proposal_ids: list[uuid.UUID] = Field(default_factory=list, max_length=1000)
    decision: str = Field(min_length=1, max_length=40)
    reason: str | None = Field(default=None, max_length=2000)
    surface: str = Field(default="atlas", max_length=32)


@router.post("/lakes/{lake_id}/reconciliation:decide-many", dependencies=[Depends(requires("proposal.decide"))])
def decide_many(
    lake_id: uuid.UUID,
    body: BulkDecideBody,
    scoped: TenantSession = Depends(get_scoped),
    principal: Principal = Depends(get_principal),
) -> dict[str, Any]:
    """Settle a batch of identity questions that share one verdict.

    Twelve questions measured at 98% overlap with the same recommendation are
    not twelve judgments — they are one judgment about a bucket. Forcing them
    through twelve drawers does not add rigour, it adds fatigue, and a tired
    reviewer approves the thirteenth without reading it.

    What is *not* relaxed: each proposal is still recorded as its own decision,
    with this principal, this reason and this surface, so the ledger shows who
    settled what and why. Bulk is a transmission shape, not a weaker standard.
    Deciding still writes no meaning — UNIFY applies, and still refuses while
    anything in the lake is open.
    """
    settled: list[str] = []
    failed: list[dict[str, Any]] = []
    for pid in body.proposal_ids:
        try:
            decision_id = reconcile.decide(
                scoped, proposal_id=pid, decision=body.decision,
                decided_by=principal.user_id, actor=Actor.user(principal.user_id),
                reason=body.reason, surface=body.surface,
            )
            settled.append(str(decision_id))
        except Exception as exc:  # noqa: BLE001
            # A single already-decided or vanished row must not void the rest.
            failed.append({"proposal_id": str(pid),
                           "why": f"{type(exc).__name__}: {exc}"[:160]})

    # **The note must describe what happened, not what was attempted.**
    #
    # This returned "Each was recorded as its own decision under your name."
    # unconditionally -- including when `settled` was 0 and every proposal had
    # failed. The Compose Park button hits exactly that case (it sends no
    # `reason`, and park/reject require one), so a reviewer clicked Park, got
    # HTTP 200 and a sentence saying it was recorded, and nothing was. A
    # response that reports success for a no-op is worse than an error,
    # because the reviewer stops looking.
    if settled and not failed:
        note = ("Each was recorded as its own decision under your name. Run "
                "UNIFY to apply them; it still refuses while any proposal in "
                "this lake is open.")
    elif settled:
        note = (f"{len(settled)} recorded, {len(failed)} refused -- see `failed`. "
                "UNIFY will still refuse while any proposal in this lake is open.")
    else:
        note = ("Nothing was recorded. Every proposal was refused -- see "
                "`failed` for why.")

    return {
        "settled": len(settled), "failed": failed, "decision": body.decision,
        # `state` described the intent, not the outcome, and read as a claim
        # that the batch had been decided.
        "state": "decided" if settled and not failed
                 else ("partially_decided" if settled else "not_decided"),
        "concepts_written": 0,
        "note": note,
    }


@router.post("/lakes/{lake_id}/reconciliation:unify", dependencies=[Depends(requires("proposal.decide"))])
def unify_lake(
    lake_id: uuid.UUID,
    product_id: uuid.UUID | None = None,
    scoped: TenantSession = Depends(get_scoped),
    principal: Principal = Depends(get_principal),
) -> dict[str, Any]:
    """Apply every approved decision **on one layer**. Refuses while anything
    on that layer is unresolved.

    This route hard-coded `CompileScope(lake_id=...)`, and an audit correctly
    judged that harmless: no product route reached it, so it could only ever
    write the shared layer it was asked to write.

    **Mounting the conflict queue on the product Atlas changes that premise.**
    A product steward now has an Apply button, and without `product_id` it
    would take decisions made about that product's questions and write them
    into the lake-shared layer — where every other product inherits them. The
    refutation was true of the code as it stood and stops being true in the
    same change that adds the mount, so the parameter lands with it.
    """
    from ..graph.compile_stages import CompileScope, unify

    return unify(scoped, CompileScope(lake_id=lake_id, product_id=product_id),
                 actor=Actor.user(principal.user_id))
