"""The Composition Plan — **an artefact, not a chat scroll**.

The product differentiator, and it works because of four small decisions:

* it has **versions** and a state machine, so "the plan revised" is a fact
  rather than a feeling;
* ``will_not_do`` is a **first-class column at equal visual weight**, not a
  paragraph someone might scroll past;
* every item carries a **``deterministic``** flag deciding whether it is applied
  mechanically or woven into an authoring prompt — which is precisely what stops
  the model re-litigating a decision the human already settled;
* the diff is keyed on **``(kind, name)`` not ordinal**, so re-ordering does not
  read as a rewrite.

A reviewer reads it, comments, the plan revises, and only *then* does anything
execute.
"""
from __future__ import annotations

import json
import uuid
from typing import Any, Sequence

from sqlalchemy import text as sqltext

from .. import ledger
from ..db.session import TenantSession
from ..errors import not_found, plan_empty, plan_not_approved, plan_stale
from ..models.autopilot import DETERMINISTIC_KINDS, PLAN_ITEM_KINDS


def is_deterministic(kind: str) -> bool:
    """Set **by kind, from data** — never by an ``if`` chain at the call site.

    A per-call decision drifts: one path marks a join rule deterministic, another
    does not, and the compile behaves differently depending on which door the
    item came through.
    """
    return kind in DETERMINISTIC_KINDS


def draft(
    scoped: TenantSession,
    *,
    thread_id: uuid.UUID,
    lake_id: uuid.UUID,
    items: Sequence[dict[str, Any]],
    actor: ledger.Actor,
    will_not_do: Sequence[str] = (),
    open_questions: Sequence[dict[str, Any]] = (),
    reconciliation_findings: Sequence[dict[str, Any]] = (),
    compile_scope: str = "lake",
    target_product_id: uuid.UUID | None = None,
    summary: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Draft version ``max+1``, superseding any live plan in one transaction."""
    version = scoped.session.execute(
        sqltext(
            "SELECT COALESCE(MAX(version), 0) + 1 FROM helix_composition_plans "
            "WHERE thread_id = :t"
        ),
        {"t": thread_id},
    ).scalar_one()

    # Supersede in the SAME transaction as the insert, so there is never an
    # instant with two live plans -- which the partial unique index would reject
    # anyway, but failing there would surface as a constraint error rather than
    # as the intended behaviour.
    scoped.session.execute(
        sqltext(
            """
            UPDATE helix_composition_plans SET state = 'superseded'
            WHERE thread_id = :t AND state IN ('draft','revised','approved')
            """
        ),
        {"t": thread_id},
    )

    plan_id = uuid.uuid4()
    scoped.session.execute(
        sqltext(
            """
            INSERT INTO helix_composition_plans
              (id, org_id, thread_id, version, state, target_product_id,
               compile_scope, summary, will_not_do, open_questions,
               reconciliation_findings, data_class)
            VALUES (:id, :org, :t, :v, 'draft', :prod, :scope,
                    CAST(:sum AS jsonb), CAST(:wnd AS jsonb), CAST(:oq AS jsonb),
                    CAST(:rf AS jsonb), 'content')
            """
        ),
        {
            "id": plan_id, "org": scoped.org_id, "t": thread_id, "v": version,
            "prod": target_product_id, "scope": compile_scope,
            "sum": json.dumps(summary or {}, default=str),
            # `will_not_do` is jsonb, so it must be serialised like every other
            # jsonb column here. Passing the Python list raw made psycopg adapt
            # it to a Postgres ARRAY literal, which Postgres then tried to read
            # as JSON. An EMPTY list adapted to `{}` -- valid JSON, an empty
            # object -- so the bug was invisible until the Autopilot actually
            # declined something, which is exactly when this panel matters.
            "wnd": json.dumps(list(will_not_do), default=str),
            "oq": json.dumps(list(open_questions), default=str),
            # Copied from the cheap pass WITH evidence and confidence intact, so
            # the plan shows "these two share 94% of email values" -- the number,
            # not a hedge.
            "rf": json.dumps(list(reconciliation_findings), default=str),
        },
    )

    for ordinal, item in enumerate(items, start=1):
        kind = item.get("kind")
        if kind not in PLAN_ITEM_KINDS:
            # The CHECK is the contract with the execution engine. A twelfth
            # kind needs a migration, not a keyword argument.
            raise ValueError(
                f"unknown plan item kind {kind!r}. Adding one requires a "
                "migration: the CHECK constraint is the contract the execution "
                "engine relies on."
            )
        scoped.session.execute(
            sqltext(
                """
                INSERT INTO helix_plan_items
                  (id, org_id, plan_id, ordinal, kind, spec, deterministic,
                   state, data_class)
                VALUES (:id, :org, :p, :ord, :kind, CAST(:spec AS jsonb), :det,
                        'planned', 'content')
                """
            ),
            {
                "id": uuid.uuid4(), "org": scoped.org_id, "p": plan_id,
                "ord": ordinal, "kind": kind,
                "spec": json.dumps(item.get("spec") or {}, default=str),
                "det": is_deterministic(kind),
            },
        )

    ledger.write(
        scoped, event_type="lake.plan.drafted", actor=actor,
        subject_kind="composition_plan", subject_id=plan_id, lake_id=lake_id,
        payload={"version": version, "items": len(items),
                 "will_not_do": len(will_not_do), "scope": compile_scope},
    )

    return read(scoped, plan_id=plan_id)


def read(scoped: TenantSession, *, plan_id: uuid.UUID) -> dict[str, Any]:
    row = scoped.session.execute(
        sqltext(
            """
            SELECT id, thread_id, version, state, target_product_id, compile_scope,
                   summary, will_not_do, open_questions, reconciliation_findings,
                   approved_by, approved_at, created_at
            FROM helix_composition_plans WHERE id = :id
            """
        ),
        {"id": plan_id},
    ).first()
    if row is None:
        raise not_found(message="No such composition plan.")

    items = scoped.session.execute(
        sqltext(
            """
            SELECT id, ordinal, kind, spec, deterministic, state, error
            FROM helix_plan_items WHERE plan_id = :p ORDER BY ordinal
            """
        ),
        {"p": plan_id},
    ).all()

    will_not_do = list(row.will_not_do or [])

    return {
        "id": str(row.id), "thread_id": str(row.thread_id), "version": row.version,
        "state": row.state, "compile_scope": row.compile_scope,
        "target_product_id": str(row.target_product_id) if row.target_product_id else None,
        "summary": row.summary or {},
        "will_not_do": will_not_do,
        # An EMPTY will_not_do renders a warning, never a blank panel. A plan
        # that excluded nothing usually means the brief stated no boundaries,
        # and a blank panel hides that.
        "will_not_do_warning": (
            None if will_not_do else
            "The Autopilot did not exclude anything. Check that your brief stated "
            "boundaries — an empty exclusion list is more often a missing "
            "instruction than a complete plan."
        ),
        "open_questions": row.open_questions or [],
        "reconciliation_findings": row.reconciliation_findings or [],
        "approved_by": str(row.approved_by) if row.approved_by else None,
        "approved_at": row.approved_at.isoformat() if row.approved_at else None,
        "items": [
            {
                "id": str(i.id), "ordinal": i.ordinal, "kind": i.kind,
                "spec": i.spec, "deterministic": i.deterministic,
                "state": i.state, "error": i.error,
                "explain": (
                    "Applied mechanically." if i.deterministic
                    else "Woven into the authoring prompt as intent."
                ),
            }
            for i in items
        ],
    }


def diff(
    scoped: TenantSession, *, plan_id: uuid.UUID, against_version: int
) -> dict[str, Any]:
    """Item-level change-set, keyed on ``(kind, spec.name)`` — **not ordinal**.

    Keying on ordinal makes a re-order look like a wholesale rewrite, and a
    reviewer who sees "37 items changed" when nothing changed stops reading
    diffs.
    """
    current = read(scoped, plan_id=plan_id)
    previous_row = scoped.session.execute(
        sqltext(
            "SELECT id FROM helix_composition_plans "
            "WHERE thread_id = :t AND version = :v"
        ),
        {"t": current["thread_id"], "v": against_version},
    ).first()
    if previous_row is None:
        raise not_found(message=f"No version {against_version} of this plan.")

    previous = read(scoped, plan_id=previous_row.id)

    def key(item: dict[str, Any]) -> tuple[str, str]:
        return (item["kind"], str((item.get("spec") or {}).get("name", "")))

    cur = {key(i): i for i in current["items"]}
    prev = {key(i): i for i in previous["items"]}

    added = [cur[k] for k in cur.keys() - prev.keys()]
    removed = [prev[k] for k in prev.keys() - cur.keys()]
    changed = [
        {"before": prev[k], "after": cur[k]}
        for k in cur.keys() & prev.keys()
        if cur[k]["spec"] != prev[k]["spec"]
    ]
    reordered = [
        {"item": cur[k], "from": prev[k]["ordinal"], "to": cur[k]["ordinal"]}
        for k in cur.keys() & prev.keys()
        if cur[k]["ordinal"] != prev[k]["ordinal"] and cur[k]["spec"] == prev[k]["spec"]
    ]

    return {
        "from_version": against_version, "to_version": current["version"],
        "added": added, "removed": removed, "changed": changed,
        # Reported SEPARATELY from changes, so a re-order reads as a re-order.
        "reordered": reordered,
        "will_not_do_added": [
            w for w in current["will_not_do"] if w not in previous["will_not_do"]
        ],
        "will_not_do_removed": [
            w for w in previous["will_not_do"] if w not in current["will_not_do"]
        ],
    }


def strike(
    scoped: TenantSession,
    *,
    plan_id: uuid.UUID,
    lake_id: uuid.UUID,
    item_ids: Sequence[uuid.UUID],
    reason: str,
    actor: ledger.Actor,
    expected_version: int,
) -> dict[str, Any]:
    """Remove items from a plan by **revising it into a new version**.

    Every item's rationale ends *"strike it out if it is not part of this
    lake"*, and until now no code made that true — the plan proposed an entity
    for every base table and the compile modelled all of them regardless. With
    EXTRACT now honouring the plan, this is the control that decides what gets
    built, which makes it a governance surface rather than a convenience.

    Three properties, each deliberate:

    * **A strike is a revision, not a delete.** The struck items stay readable
      on the superseded version, so *"why is that table missing?"* is answerable
      six months later against the record rather than from memory.
    * **The reason is required**, and it lands in `will_not_do` on the new
      version. That is exactly what `will_not_do` is for: what the plan
      deliberately declines, at equal weight to what it proposes.
    * **An approved plan cannot be struck.** Revise before approving; approval
      is the moment the contract closes. Silently editing an approved plan is
      the failure this whole gate exists to prevent.
    """
    current = read(scoped, plan_id=plan_id)

    if current["version"] != expected_version:
        raise plan_stale(
            details={"expected": expected_version, "actual": current["version"]},
            remediation=f"Reload the plan to see version {current['version']}.",
        )
    if current["state"] == "approved":
        raise plan_not_approved(
            details={"state": current["state"]},
            message="This plan is already approved and can no longer be revised.",
            remediation=(
                "Draft a new plan to change what will be compiled. An approved plan is "
                "the contract the compile executes against, so it does not move underneath it."
            ),
        )

    striking = {str(i) for i in item_ids}
    kept = [i for i in current["items"] if i["id"] not in striking]
    struck = [i for i in current["items"] if i["id"] in striking]

    if not struck:
        raise plan_stale(
            details={"item_ids": sorted(striking)},
            message="None of those items are on this plan.",
            remediation="Reload the plan — it may have been revised since you read it.",
        )
    if not kept:
        # Striking everything leaves a plan that compiles nothing successfully,
        # which is the worst available outcome because it looks like a pass.
        raise plan_empty(
            details={"plan_id": str(plan_id), "struck": len(struck)},
            message="That would strike every item, leaving nothing to compile.",
        )

    ledger.write(
        scoped, event_type="lake.plan.revised", actor=actor,
        subject_kind="composition_plan", subject_id=plan_id, lake_id=lake_id,
        payload={
            "from_version": current["version"],
            "struck": [
                {"kind": i["kind"], "name": (i["spec"] or {}).get("name")
                 or (i["spec"] or {}).get("entity") or (i["spec"] or {}).get("object")}
                for i in struck
            ],
            "reason": reason,
        },
    )

    return draft(
        scoped,
        thread_id=uuid.UUID(current["thread_id"]),
        lake_id=lake_id,
        items=[{"kind": i["kind"], "spec": i["spec"]} for i in kept],
        actor=actor,
        will_not_do=list(current["will_not_do"]) + [
            f"Struck from the plan by a reviewer: "
            f"{', '.join(sorted({(i['spec'] or {}).get('name') or (i['spec'] or {}).get('entity') or (i['spec'] or {}).get('object') or i['kind'] for i in struck}))}"
            f" — {reason}"
        ],
        open_questions=current["open_questions"],
        reconciliation_findings=current["reconciliation_findings"],
        compile_scope=current["compile_scope"],
        target_product_id=(
            uuid.UUID(current["target_product_id"]) if current["target_product_id"] else None
        ),
        summary={**(current["summary"] or {}), "revised_from_version": current["version"]},
    )


def approve(
    scoped: TenantSession,
    *,
    plan_id: uuid.UUID,
    approving_user_id: uuid.UUID,
    expected_version: int,
    actor: ledger.Actor,
    lake_id: uuid.UUID,
) -> dict[str, Any]:
    """Approve a plan.

    **This deliberately does NOT enter the approval engine, and that is not an
    oversight.**

    Work inside the Dev lake is ungated, so plan approval is *the operator's own
    approval of their own working compile*. Routing it through the engine would
    put it under ``CHECK (approver_user_id <> actor_user_id)`` — which would
    refuse **every plan approval in the product**, because the person approving
    the plan is always the person who asked for it.

    ``tests/autopilot/test_plan_self_approval.py`` asserts self-approval
    **succeeds**, precisely so the next engineer who reads that CHECK and spots
    the "inconsistency" finds a failing test rather than shipping the fix.
    """
    current = read(scoped, plan_id=plan_id)

    if current["version"] != expected_version:
        # Optimistic concurrency, never a silent overwrite: approving a plan you
        # have not read is how a reviewer approves someone else's revision.
        raise plan_stale(
            details={"expected": expected_version, "actual": current["version"]},
            remediation=f"Reload the plan to see version {current['version']}.",
        )

    if not current["items"]:
        # Compiling nothing SUCCESSFULLY is the worst available outcome, because
        # it looks like a pass and produces an empty lake nobody questions.
        raise plan_empty(details={"plan_id": str(plan_id)})

    entry_id = ledger.write(
        scoped, event_type="lake.plan.approved", actor=actor,
        subject_kind="composition_plan", subject_id=plan_id, lake_id=lake_id,
        payload={
            "version": current["version"],
            "approved_by": str(approving_user_id),
            "items": len(current["items"]),
            "will_not_do": current["will_not_do"],
            "note": (
                "Operator approval of their own plan against an ungated Dev lake. "
                "Deliberately not routed through the approval engine."
            ),
        },
    )

    scoped.session.execute(
        sqltext(
            """
            UPDATE helix_composition_plans
            SET state = 'approved', approved_by = :by, approved_at = now(),
                ledger_entry_id = :ledger
            WHERE id = :id
            """
        ),
        {"by": approving_user_id, "ledger": entry_id, "id": plan_id},
    )
    scoped.session.execute(
        sqltext(
            "UPDATE helix_autopilot_threads SET state = 'executing' WHERE id = :t"
        ),
        {"t": current["thread_id"]},
    )

    return read(scoped, plan_id=plan_id)


def require_approved(scoped: TenantSession, *, plan_id: uuid.UUID) -> dict[str, Any]:
    """Guard on execute. A draft plan never runs."""
    current = read(scoped, plan_id=plan_id)
    if current["state"] != "approved":
        raise plan_not_approved(
            details={"state": current["state"]},
            message=f"This plan is {current['state']}, not approved.",
        )
    return current
