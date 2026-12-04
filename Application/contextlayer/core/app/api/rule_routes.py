"""Decision rules — asking a Business Rule what it says about *these* values.

Two questions, and the second is the one that matters:

* *"What does the room-rent policy say?"* — retrieval already answers this, and
  the caller then does the arithmetic, which means a model does the arithmetic.
* *"Evaluate this rule against these values"* — answered here, in Python, with
  the action, the band that matched, every exception checked and the authority
  chain. No model is involved and there is no code path by which one could be.

`:preview` and `:evaluate` are separate routes for one reason: the preview does
not write an evaluation row. A rule builder that recorded a receipt on every
keystroke would fill the audit log with drafts and make the real evaluations
impossible to find.
"""

from __future__ import annotations

import json
import uuid
from datetime import date
from typing import Any

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy import text as sqltext

from .. import ledger
from ..db.session import Principal, TenantSession
from ..errors import not_found, sweep_refused
from ..graph import decision_rules, rule_sweep
from .deps import get_principal, get_scoped, requires

router = APIRouter(prefix="/helix/api/v1", tags=["rules"])


@router.get("/rules/operators")
def operators() -> dict[str, Any]:
    """The comparisons a condition may use.

    Served so the rule builder offers exactly what the evaluator implements. A
    frontend holding its own list drifts, and the drift shows up as a rule that
    saves cleanly and refuses at evaluation.
    """
    return {
        "operators": sorted(decision_rules.OPS),
        "input_reference_prefix": decision_rules.INPUT_REF,
        "note": (
            f"A condition's value may be a literal, or "
            f"'{decision_rules.INPUT_REF}other_input' to compare against another "
            f"supplied value — which is what real rules do: room rent against "
            f"the cap, not against a constant."
        ),
    }


@router.get("/lakes/{lake_id}/rules")
def list_rules(
    lake_id: uuid.UUID,
    product_id: uuid.UUID | None = None,
    scoped: TenantSession = Depends(get_scoped),
) -> dict[str, Any]:
    """Decision rules, resolved as the same two-layer overlay as concepts.

    `helix_decision_rules` has carried `product_id` since the overlay landed;
    only this route never accepted one, so Rules was reachable at lake level
    alone. A creator who had chosen product-scoped meaning was still sent to the
    lake to author a rule, and the rule they wrote applied to every product in
    it — the opposite of what product-owned meaning means.

    **Without `product_id` this returns the shared layer only.** Returning
    every product's rules to a lake-level caller would show a Finance override
    to an HR steward as though the lake had adopted it.
    """
    rows = scoped.session.execute(
        sqltext(
            """
            SELECT r.id, r.key, r.title, r.description, r.state,
                   r.effective_from, r.effective_to, r.product_id,
                   jsonb_array_length(r.tiers) AS tier_count,
                   jsonb_array_length(r.exceptions) AS exception_count,
                   r.authority, c.path AS concept_path,
                   (r.sweep IS NOT NULL) AS has_sweep,
                   (SELECT count(*) FROM helix_decision_evaluations e
                     WHERE e.org_id = r.org_id AND e.rule_id = r.id) AS evaluations,
                   (SELECT count(*) FROM helix_rule_violations v
                     WHERE v.org_id = r.org_id AND v.rule_id = r.id
                       AND v.cleared_at IS NULL
                       AND v.status IN ('open', 'real_issue')) AS open_violations
              FROM helix_decision_rules r
              LEFT JOIN helix_concepts c
                ON c.id = r.concept_id AND c.org_id = r.org_id
               AND c.recorded_to IS NULL
             WHERE r.org_id = :org AND r.lake_id = :lake
               AND (r.product_id IS NULL OR r.product_id = :pid)
             ORDER BY r.state, r.title
            """
        ),
        {"org": scoped.org_id, "lake": lake_id, "pid": product_id},
    ).all()

    # Product wins over shared on the same key — the same resolution concepts
    # use, applied here so a product that deliberately disagrees about a
    # threshold sees ONE rule rather than its own beside the lake's.
    resolved: dict[str, Any] = {}
    for r in rows:
        seen = resolved.get(r.key)
        if seen is None or (r.product_id is not None and seen.product_id is None):
            resolved[r.key] = r

    return {
        "rules": [
            {
                "id": str(r.id), "key": r.key, "title": r.title,
                "description": r.description, "state": r.state,
                "effective_from": r.effective_from.isoformat(),
                "effective_to": r.effective_to.isoformat() if r.effective_to else None,
                "tier_count": r.tier_count, "exception_count": r.exception_count,
                "authority": r.authority or {}, "concept_path": r.concept_path,
                "evaluations": r.evaluations,
                "has_sweep": bool(r.has_sweep),
                "open_violations": r.open_violations,
                # Which layer this came from, so a steward can tell an inherited
                # rule from one this product owns before they edit it.
                "scope": "product" if r.product_id else "lake",
            }
            for r in sorted(resolved.values(), key=lambda x: (x.state, x.title))
        ],
        "overlay": {
            "product_id": str(product_id) if product_id else None,
            "owned": sum(1 for r in resolved.values() if r.product_id is not None),
            "inherited": sum(1 for r in resolved.values() if r.product_id is None),
        },
    }


class RuleBody(BaseModel):
    key: str = Field(min_length=1, max_length=120)
    title: str = Field(min_length=1, max_length=300)
    concept_path: str = Field(min_length=1)
    description: str | None = None
    trigger: dict[str, Any] = Field(default_factory=dict)
    tiers: list[dict[str, Any]] = Field(default_factory=list)
    exceptions: list[dict[str, Any]] = Field(default_factory=list)
    authority: dict[str, Any] = Field(default_factory=dict)
    invokes: list[Any] = Field(default_factory=list)
    overridden_by: list[Any] = Field(default_factory=list)
    effective_from: date | None = None
    effective_to: date | None = None
    #: Draft by default. A rule that goes live on save is a rule nobody read.
    state: str = "draft"
    #: The patrol binding (sources, joins, input mapping, breach actions).
    #: Optional — a rule without one answers only when asked.
    sweep: dict[str, Any] | None = None


@router.put("/lakes/{lake_id}/rules/{key}", dependencies=[Depends(requires("rule.manage"))])
def upsert_rule(
    lake_id: uuid.UUID,
    key: str,
    body: RuleBody,
    product_id: uuid.UUID | None = None,
    scoped: TenantSession = Depends(get_scoped),
    principal: Principal = Depends(get_principal),
) -> dict[str, Any]:
    """Create or replace a rule. Draft unless explicitly activated.

    With `product_id`, the rule is written into that product's own layer and
    overrides the lake's rule of the same key for that product alone. Without
    it, the rule is shared and every product inherits it.
    """
    # The rule's concept resolves through the overlay too — a product-scoped
    # rule may attach to a concept the product owns and the lake has never seen.
    concept_id = scoped.session.execute(
        sqltext(
            "SELECT id FROM helix_concepts WHERE org_id = :org AND lake_id = :lake "
            "  AND path = :p AND recorded_to IS NULL "
            "  AND (product_id IS NULL OR product_id = :pid) "
            # Product layer first, so an overridden concept binds to the
            # product's own version rather than the lake's.
            "ORDER BY product_id NULLS LAST LIMIT 1"
        ),
        {"org": scoped.org_id, "lake": lake_id, "p": body.concept_path, "pid": product_id},
    ).scalar()
    if concept_id is None:
        # A rule with no concept is an orphan calculation nobody can find,
        # cite or certify — so it is refused rather than stored unattached.
        raise not_found(
            message=f"No concept at {body.concept_path!r} in this lake. A "
                    f"decision rule must make a Business Rule concept executable."
        )

    rule_id = scoped.session.execute(
        sqltext("SELECT id FROM helix_decision_rules "
                " WHERE org_id = :org AND lake_id = :lake AND key = :k"
                "   AND product_id IS NOT DISTINCT FROM :pid"),
        {"org": scoped.org_id, "lake": lake_id, "k": key, "pid": product_id},
    ).scalar() or uuid.uuid4()

    params = {
        "id": rule_id, "org": scoped.org_id, "lake": lake_id, "c": concept_id,
        "pid": product_id,
        "k": key, "t": body.title, "d": body.description,
        "tr": json.dumps(body.trigger), "ti": json.dumps(body.tiers),
        "ex": json.dumps(body.exceptions), "au": json.dumps(body.authority),
        "iv": json.dumps(body.invokes), "ob": json.dumps(body.overridden_by),
        "ef": body.effective_from or date.today(), "et": body.effective_to,
        "st": body.state, "by": principal.user_id,
        "sw": json.dumps(body.sweep) if body.sweep is not None else None,
    }
    # A malformed binding is refused at save, not discovered at patrol time.
    if body.sweep is not None:
        rule_sweep.SweepSpec.parse(body.sweep)
    scoped.session.execute(
        sqltext(
            """
            INSERT INTO helix_decision_rules
                (id, org_id, lake_id, product_id, concept_id, key, title, description,
                 trigger, tiers, exceptions, authority, invokes, overridden_by,
                 effective_from, effective_to, state, created_by, sweep)
            VALUES (:id, :org, :lake, :pid, :c, :k, :t, :d,
                    CAST(:tr AS jsonb), CAST(:ti AS jsonb), CAST(:ex AS jsonb),
                    CAST(:au AS jsonb), CAST(:iv AS jsonb), CAST(:ob AS jsonb),
                    :ef, :et, :st, :by, CAST(:sw AS jsonb))
            -- Matches uq_helix_decision_rules_key, which is NULLS NOT DISTINCT
            -- so a lake-level upsert still collides with itself rather than
            -- inserting a second shared rule at the same key.
            ON CONFLICT (org_id, lake_id, product_id, key) DO UPDATE SET
                title = EXCLUDED.title, description = EXCLUDED.description,
                trigger = EXCLUDED.trigger, tiers = EXCLUDED.tiers,
                exceptions = EXCLUDED.exceptions, authority = EXCLUDED.authority,
                invokes = EXCLUDED.invokes, overridden_by = EXCLUDED.overridden_by,
                effective_from = EXCLUDED.effective_from,
                effective_to = EXCLUDED.effective_to,
                state = EXCLUDED.state, sweep = EXCLUDED.sweep,
                updated_at = now()
            """
        ),
        params,
    )
    return {
        "id": str(rule_id),
        "key": key,
        "state": body.state,
        "scope": "product" if product_id else "lake",
    }


class EvaluateBody(BaseModel):
    inputs: dict[str, Any] = Field(default_factory=dict)
    valid_at: date | None = None


@router.post("/rules/{rule_id}:evaluate", dependencies=[Depends(requires("rule.manage"))])
def evaluate_rule(
    rule_id: uuid.UUID,
    body: EvaluateBody,
    scoped: TenantSession = Depends(get_scoped),
    principal: Principal = Depends(get_principal),
) -> dict[str, Any]:
    """Evaluate and record. The result is citable and re-checkable."""
    ev = decision_rules.evaluate(
        scoped, rule_id=rule_id, inputs=body.inputs, valid_at=body.valid_at,
        record=True, evaluated_by=principal.user_id,
    )
    return ev.as_dict()


@router.post("/rules/{rule_id}:preview", dependencies=[Depends(requires("rule.manage"))])
def preview_rule(
    rule_id: uuid.UUID,
    body: EvaluateBody,
    scoped: TenantSession = Depends(get_scoped),
) -> dict[str, Any]:
    """Evaluate WITHOUT recording — for the builder's live preview."""
    ev = decision_rules.evaluate(
        scoped, rule_id=rule_id, inputs=body.inputs, valid_at=body.valid_at,
        record=False,
    )
    out = ev.as_dict()
    out["recorded"] = False
    return out


@router.get("/rules/{rule_id}/evaluations")
def rule_evaluations(
    rule_id: uuid.UUID, limit: int = 25, scoped: TenantSession = Depends(get_scoped)
) -> dict[str, Any]:
    """The history, with the inputs each evaluation actually read.

    Stored values rather than references: a source row changes and a receipt
    must not, or *"why did it say that in March?"* becomes unanswerable.
    """
    rows = scoped.session.execute(
        sqltext(
            """
            SELECT id, inputs, valid_at, matched_tier, action, outcome,
                   exceptions_checked, explanation, created_at
              FROM helix_decision_evaluations
             WHERE org_id = :org AND rule_id = :r
             ORDER BY created_at DESC
             LIMIT :lim
            """
        ),
        {"org": scoped.org_id, "r": rule_id, "lim": min(limit, 200)},
    ).all()
    return {
        "evaluations": [
            {
                "id": str(r.id), "inputs": r.inputs, "valid_at": r.valid_at.isoformat(),
                "matched_tier": r.matched_tier, "action": r.action,
                "outcome": r.outcome, "explanation": r.explanation,
                "exceptions_checked": r.exceptions_checked,
                "at": r.created_at.isoformat() if r.created_at else None,
            }
            for r in rows
        ]
    }


# --------------------------------------------------------------------------- #
#  Sweeps — the rule patrols the sources instead of waiting to be asked
# --------------------------------------------------------------------------- #
@router.post("/rules/{rule_id}:sweep", dependencies=[Depends(requires("rule.manage"))])
def sweep_rule(
    rule_id: uuid.UUID,
    scoped: TenantSession = Depends(get_scoped),
    principal: Principal = Depends(get_principal),
) -> dict[str, Any]:
    """Run the rule against its bound sources and reconcile the violation list.

    Reads are bounded and read-only; the join across sources happens in
    process on declared keys; rows that cannot be evaluated are counted and
    sampled, never dropped. The result is a receipt in `helix_rule_sweeps`,
    breaches in `helix_rule_violations`, and a ledger entry.
    """
    return rule_sweep.run_sweep(
        scoped, rule_id=rule_id, record=True, triggered_by=principal.user_id,
    )


@router.post("/rules/{rule_id}:sweep-preview", dependencies=[Depends(requires("rule.manage"))])
def sweep_preview(
    rule_id: uuid.UUID,
    scoped: TenantSession = Depends(get_scoped),
) -> dict[str, Any]:
    """The same patrol, persisting nothing — consequences before certification."""
    return rule_sweep.run_sweep(scoped, rule_id=rule_id, record=False)


@router.get("/rules/{rule_id}/sweeps")
def sweep_history(
    rule_id: uuid.UUID, limit: int = 20,
    scoped: TenantSession = Depends(get_scoped),
) -> dict[str, Any]:
    rows = scoped.session.execute(
        sqltext(
            """
            SELECT id, started_at, finished_at, candidates, evaluated,
                   matched_ok, violations_found, violations_new,
                   violations_cleared, unevaluable, unevaluable_samples,
                   sources, outcome, detail
              FROM helix_rule_sweeps
             WHERE org_id = :org AND rule_id = :r
             ORDER BY started_at DESC
             LIMIT :lim
            """
        ),
        {"org": scoped.org_id, "r": rule_id, "lim": min(limit, 100)},
    ).all()
    return {
        "sweeps": [
            {
                "id": str(r.id),
                "started_at": r.started_at.isoformat() if r.started_at else None,
                "finished_at": r.finished_at.isoformat() if r.finished_at else None,
                "candidates": r.candidates, "evaluated": r.evaluated,
                "matched_ok": r.matched_ok,
                "violations_found": r.violations_found,
                "violations_new": r.violations_new,
                "violations_cleared": r.violations_cleared,
                "unevaluable": r.unevaluable,
                "unevaluable_samples": r.unevaluable_samples,
                "sources": r.sources, "outcome": r.outcome, "detail": r.detail,
            }
            for r in rows
        ]
    }


@router.get("/lakes/{lake_id}/violations")
def list_violations(
    lake_id: uuid.UUID,
    product_id: uuid.UUID | None = None,
    rule_id: uuid.UUID | None = None,
    status: str | None = None,
    include_cleared: bool = False,
    limit: int = 200,
    scoped: TenantSession = Depends(get_scoped),
) -> dict[str, Any]:
    """Current breaches, resolved through the same overlay as the rules.

    Without `product_id`, shared-layer breaches only; with it, the product's
    own plus inherited — the list a product steward is answerable for.
    """
    rows = scoped.session.execute(
        sqltext(
            """
            SELECT v.id, v.rule_id, v.dedup_key, v.inputs, v.evidence,
                   v.matched_tier, v.action, v.severity, v.explanation,
                   v.status, v.adjudicated_by, v.adjudicated_at,
                   v.adjudication_note, v.first_seen_at, v.last_seen_at,
                   v.cleared_at, r.key AS rule_key, r.title AS rule_title,
                   c.path AS concept_path
              FROM helix_rule_violations v
              JOIN helix_decision_rules r
                ON r.org_id = v.org_id AND r.id = v.rule_id
              LEFT JOIN helix_concepts c
                ON c.org_id = r.org_id AND c.id = r.concept_id
               AND c.recorded_to IS NULL
             WHERE v.org_id = :org AND v.lake_id = :lake
               AND (v.product_id IS NULL OR v.product_id = :pid)
               AND (CAST(:rid AS uuid) IS NULL OR v.rule_id = CAST(:rid AS uuid))
               AND (CAST(:status AS text) IS NULL OR v.status = CAST(:status AS text))
               AND (CAST(:cleared AS boolean) OR v.cleared_at IS NULL)
             ORDER BY v.severity DESC, v.last_seen_at DESC
             LIMIT :lim
            """
        ),
        {
            "org": scoped.org_id, "lake": lake_id, "pid": product_id,
            "rid": rule_id, "status": status, "cleared": include_cleared,
            "lim": min(limit, 1000),
        },
    ).all()

    by_status: dict[str, int] = {}
    by_rule: dict[str, int] = {}
    for r in rows:
        if r.cleared_at is None:
            by_status[r.status] = by_status.get(r.status, 0) + 1
            by_rule[r.rule_key] = by_rule.get(r.rule_key, 0) + 1

    return {
        "violations": [
            {
                "id": str(r.id), "rule_id": str(r.rule_id),
                "rule_key": r.rule_key, "rule_title": r.rule_title,
                "concept_path": r.concept_path,
                "dedup_key": r.dedup_key, "inputs": r.inputs,
                "evidence": r.evidence, "matched_tier": r.matched_tier,
                "action": r.action, "severity": r.severity,
                "explanation": r.explanation, "status": r.status,
                "adjudication_note": r.adjudication_note,
                "adjudicated_at": r.adjudicated_at.isoformat() if r.adjudicated_at else None,
                "first_seen_at": r.first_seen_at.isoformat() if r.first_seen_at else None,
                "last_seen_at": r.last_seen_at.isoformat() if r.last_seen_at else None,
                "cleared_at": r.cleared_at.isoformat() if r.cleared_at else None,
            }
            for r in rows
        ],
        "facets": {"by_status": by_status, "by_rule": by_rule},
    }


class AdjudicateBody(BaseModel):
    #: The words belong to humans; the machine only ever writes `open`.
    status: str = Field(pattern="^(real_issue|data_error|accepted_exception|resolved)$")
    note: str | None = Field(default=None, max_length=2000)


@router.post("/violations/{violation_id}:adjudicate", dependencies=[Depends(requires("proposal.decide"))])
def adjudicate_violation(
    violation_id: uuid.UUID,
    body: AdjudicateBody,
    scoped: TenantSession = Depends(get_scoped),
    principal: Principal = Depends(get_principal),
) -> dict[str, Any]:
    """A human dispositions a breach. Every disposition is a ledger event."""
    if body.status == "accepted_exception" and not (body.note or "").strip():
        raise sweep_refused(
            message="An accepted exception needs a rationale. An exception "
                    "with no note is indistinguishable from looking away.",
            reason_code="ADJUDICATION_NOTE_REQUIRED",
        )
    row = scoped.session.execute(
        sqltext(
            """
            UPDATE helix_rule_violations
               SET status = :status, adjudication_note = :note,
                   adjudicated_by = :by, adjudicated_at = now(),
                   updated_at = now()
             WHERE id = :id
             RETURNING id, rule_id, lake_id, dedup_key
            """
        ),
        {"status": body.status, "note": body.note, "by": principal.user_id,
         "id": violation_id},
    ).first()
    if row is None:
        raise not_found(message="No such violation.")

    ledger.write(
        scoped,
        event_type="rules.violation.adjudicated",
        actor=ledger.Actor.user(principal.user_id) if principal.user_id
        else ledger.Actor.process("rules"),
        subject_kind="rule_violation",
        subject_id=row.id,
        lake_id=row.lake_id,
        payload={"status": body.status, "note": body.note,
                 "dedup_key": row.dedup_key, "rule_id": str(row.rule_id)},
    )
    return {"id": str(row.id), "status": body.status}


@router.get("/lakes/{lake_id}/rule-coverage")
def rule_coverage(
    lake_id: uuid.UUID,
    product_id: uuid.UUID | None = None,
    scoped: TenantSession = Depends(get_scoped),
) -> dict[str, Any]:
    """What the rules can and cannot prove, said plainly.

    Three honest tiers: rules that patrol (sweep-bound, with their last run and
    open breach count), rules that answer only when asked, and Business Rule
    concepts that are not executable at all yet. Telling a customer what their
    data cannot prove is a product feature, not an admission.
    """
    rules = scoped.session.execute(
        sqltext(
            """
            SELECT r.id, r.key, r.title, r.state,
                   (r.sweep IS NOT NULL) AS has_sweep,
                   s.finished_at AS last_sweep_at,
                   s.outcome AS last_sweep_outcome,
                   s.candidates AS last_candidates,
                   s.unevaluable AS last_unevaluable,
                   (SELECT count(*) FROM helix_rule_violations v
                     WHERE v.org_id = r.org_id AND v.rule_id = r.id
                       AND v.cleared_at IS NULL
                       AND v.status IN ('open','real_issue')) AS open_violations
              FROM helix_decision_rules r
              LEFT JOIN LATERAL (
                    SELECT finished_at, outcome, candidates, unevaluable
                      FROM helix_rule_sweeps s
                     WHERE s.org_id = r.org_id AND s.rule_id = r.id
                     ORDER BY started_at DESC LIMIT 1
                   ) s ON true
             WHERE r.org_id = :org AND r.lake_id = :lake
               AND (r.product_id IS NULL OR r.product_id = :pid)
             ORDER BY r.title
            """
        ),
        {"org": scoped.org_id, "lake": lake_id, "pid": product_id},
    ).all()

    # Business Rule concepts with no evaluator at all — stated, not hidden.
    unexecutable = scoped.session.execute(
        sqltext(
            """
            SELECT c.path, c.title
              FROM helix_concepts c
              JOIN helix_node_type_registry t ON t.id = c.node_type_id
             WHERE c.org_id = :org AND c.lake_id = :lake
               AND c.recorded_to IS NULL AND t.key = 'Business Rule'
               AND (c.product_id IS NULL OR c.product_id = :pid)
               AND NOT EXISTS (SELECT 1 FROM helix_decision_rules r
                                WHERE r.org_id = c.org_id
                                  AND r.concept_id = c.id)
             ORDER BY c.title
            """
        ),
        {"org": scoped.org_id, "lake": lake_id, "pid": product_id},
    ).all()

    patrolling = [r for r in rules if r.has_sweep and r.state == "active"]
    return {
        "rules": [
            {
                "id": str(r.id), "key": r.key, "title": r.title,
                "state": r.state, "has_sweep": bool(r.has_sweep),
                "last_sweep_at": r.last_sweep_at.isoformat() if r.last_sweep_at else None,
                "last_sweep_outcome": r.last_sweep_outcome,
                "last_candidates": r.last_candidates,
                "last_unevaluable": r.last_unevaluable,
                "open_violations": r.open_violations,
            }
            for r in rules
        ],
        "not_executable": [
            {"path": r.path, "title": r.title} for r in unexecutable
        ],
        "summary": {
            "executable": len(rules),
            "patrolling": len(patrolling),
            "answer_only": len(rules) - len(patrolling),
            "not_executable": len(unexecutable),
            "open_violations": sum(r.open_violations for r in rules),
        },
    }
