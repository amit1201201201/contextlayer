"""
The evaluator — what turns a Business Rule from prose into an answer.

A consumer asking *"what does the room-rent policy say?"* gets a paragraph and
must do the arithmetic itself, which in practice means a model does the
arithmetic. This lets them ask the other question — *"evaluate this rule against
these values"* — and get back the action, the band that matched, every exception
that was checked, and the authority chain, all citable.

**No arithmetic is ever done by a model.** Conditions are evaluated here, in
Python, over values the caller supplied. That is the no-LLM-math law made
operational rather than merely stated.

Five things the evaluator has to get right, each of which the obvious
implementation gets wrong:

**Tiers are ordered and the first match wins.** Evaluating all of them and
taking the "best" makes overlapping bands ambiguous, and overlapping bands are
what a real policy looks like.

**Exceptions are checked before tiers, and every check is recorded** — including
the ones that did not fire. *"Which exceptions were considered?"* is the first
question an auditor asks, and a list of only the exceptions that fired cannot
answer it.

**A rule outside its effective dates returns `out_of_effect`, never `no_match`.**
They mean opposite things: one says the rule does not apply to this case, the
other says the rule was not in force. Collapsing them makes a historical
evaluation unauditable.

**A missing input refuses.** Treating an absent value as zero or false produces
a confident wrong answer, which is worse than no answer — and in a claims or
compensation context, materially worse.

**Composition is explicit.** `overridden_by` is checked before this rule
evaluates at all; `invokes` runs the named rules and carries their results
through. Two rules that contradict each other must not both quietly return an
answer.
"""

from __future__ import annotations

import json
import operator
import re
import uuid
from dataclasses import dataclass, field
from datetime import date
from typing import TYPE_CHECKING, Any

from sqlalchemy import text as sqltext

if TYPE_CHECKING:  # pragma: no cover
    from ..db.session import TenantSession

#: The comparisons a condition may use. A closed set, evaluated by lookup —
#: never `eval`, never a parsed expression string. A rule engine that evaluates
#: arbitrary expressions from the database is a remote code execution surface
#: wearing a business-rules hat.
OPS: dict[str, Any] = {
    "==": operator.eq, "!=": operator.ne,
    "<": operator.lt, "<=": operator.le,
    ">": operator.gt, ">=": operator.ge,
    "in": lambda a, b: a in b,
    "not_in": lambda a, b: a not in b,
    "between": lambda a, b: b[0] <= a <= b[1],
    "contains": lambda a, b: b in a,
    "matches": lambda a, b: re.search(str(b), str(a)) is not None,
}


class RuleRefused(Exception):
    """The rule could not be evaluated, and saying so is the correct answer."""


@dataclass
class Evaluation:
    """One evaluation, with everything needed to defend it later."""

    rule_key: str
    rule_title: str
    outcome: str                       # matched|no_match|overridden|out_of_effect|refused
    action: str | None = None
    matched_tier: int | None = None
    inputs: dict[str, Any] = field(default_factory=dict)
    exceptions_checked: list[dict[str, Any]] = field(default_factory=list)
    authority_chain: list[dict[str, Any]] = field(default_factory=list)
    invoked: list[dict[str, Any]] = field(default_factory=list)
    explanation: str = ""
    valid_at: date | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "rule_key": self.rule_key, "rule_title": self.rule_title,
            "outcome": self.outcome, "action": self.action,
            "matched_tier": self.matched_tier, "inputs": self.inputs,
            "exceptions_checked": self.exceptions_checked,
            "authority_chain": self.authority_chain,
            "invoked": [i for i in self.invoked],
            "explanation": self.explanation,
            "valid_at": self.valid_at.isoformat() if self.valid_at else None,
        }


def _resolve(inputs: dict[str, Any], name: str) -> Any:
    """Read one named input, refusing if it is absent.

    Refusing rather than defaulting is the whole point. `inputs.get(name)`
    returning None makes `None > 5` a TypeError at best and a silent False at
    worst, and a rule that quietly answers 'no' because a value was missing is
    how a claim gets wrongly rejected.
    """
    if name not in inputs:
        raise RuleRefused(
            f"The rule needs {name!r} and it was not supplied. Refusing rather "
            f"than assuming a value — a rule answered on a missing input is "
            f"confidently wrong."
        )
    return inputs[name]


def _test(condition: dict[str, Any], inputs: dict[str, Any]) -> bool:
    """Evaluate one condition. Pure, closed-vocabulary, no expression parsing."""
    op_key = str(condition.get("op", "=="))
    fn = OPS.get(op_key)
    if fn is None:
        raise RuleRefused(
            f"{op_key!r} is not a supported comparison. Valid: "
            f"{', '.join(sorted(OPS))}."
        )
    left = _resolve(inputs, str(condition.get("input", "")))
    right = _rhs(condition.get("value"), inputs)
    try:
        return bool(fn(left, right))
    except TypeError as exc:
        raise RuleRefused(
            f"Cannot compare {left!r} with {right!r} using {op_key!r}: {exc}. "
            f"This usually means an input arrived as text where a number was "
            f"expected."
        ) from exc


#: A value prefixed with `@` names another input rather than being a literal.
#:
#: Real rules compare two values — room rent against *the cap*, salary against
#: *the band ceiling* — and a right-hand side that can only be a constant forces
#: the caller to pre-compute the comparison, which puts the arithmetic back
#: outside the evaluator and defeats the point.
INPUT_REF = "@"


def _rhs(value: Any, inputs: dict[str, Any]) -> Any:
    """Resolve a condition's right-hand side: a literal, or another input."""
    if isinstance(value, str) and value.startswith(INPUT_REF) and len(value) > 1:
        return _resolve(inputs, value[1:])
    if isinstance(value, list):
        # `in` and `between` take lists, whose members may themselves be refs.
        return [_rhs(v, inputs) for v in value]
    return value


def _all_hold(conditions: list[dict], inputs: dict[str, Any]) -> bool:
    return all(_test(c, inputs) for c in conditions or [])


def evaluate(
    scoped: "TenantSession",
    *,
    rule_id: uuid.UUID,
    inputs: dict[str, Any],
    valid_at: date | None = None,
    record: bool = True,
    evaluated_by: uuid.UUID | None = None,
    _depth: int = 0,
) -> Evaluation:
    """Evaluate one rule against supplied values.

    ``record=False`` runs it without writing an evaluation row — for the
    "what would this say?" preview in the rule builder, where writing a receipt
    for every keystroke would make the audit log useless.
    """
    when = valid_at or date.today()

    row = scoped.session.execute(
        sqltext(
            """
            SELECT id, lake_id, key, title, trigger, tiers, exceptions,
                   authority, invokes, overridden_by, effective_from,
                   effective_to, state
              FROM helix_decision_rules
             WHERE org_id = :org AND id = :id
            """
        ),
        {"org": scoped.org_id, "id": rule_id},
    ).first()
    if row is None:
        from ..errors import not_found

        raise not_found(message="No such decision rule.")

    ev = Evaluation(rule_key=row.key, rule_title=row.title, outcome="refused",
                    inputs=dict(inputs), valid_at=when)

    def finish(e: Evaluation) -> Evaluation:
        if record:
            _record(scoped, rule_id=rule_id, lake_id=row.lake_id, ev=e,
                    evaluated_by=evaluated_by)
        return e

    # ---- 1 · in force? ---------------------------------------------------
    if row.state != "active":
        ev.outcome = "out_of_effect"
        ev.explanation = (f"The rule is {row.state}, not active. A draft or "
                          f"suspended rule is not in force.")
        return finish(ev)
    if when < row.effective_from or (row.effective_to and when > row.effective_to):
        # NOT `no_match`. "The rule did not apply to this case" and "the rule
        # was not in force on this date" are opposite findings.
        ev.outcome = "out_of_effect"
        ev.explanation = (
            f"On {when.isoformat()} this rule was not in force "
            f"(effective {row.effective_from.isoformat()}"
            f"{' to ' + row.effective_to.isoformat() if row.effective_to else ' onwards'})."
        )
        return finish(ev)

    ev.authority_chain = _authority(row.authority or {})

    # ---- 2 · does another rule override it? ------------------------------
    for ref in row.overridden_by or []:
        other = scoped.session.execute(
            sqltext("SELECT id, key, title FROM helix_decision_rules "
                    " WHERE org_id = :org AND key = :k AND state = 'active'"),
            {"org": scoped.org_id, "k": ref.get("rule_key", ref) if isinstance(ref, dict) else ref},
        ).first()
        if other is None:
            continue
        if _depth >= 4:
            raise RuleRefused("Rule composition nested too deeply; refusing "
                              "rather than looping.")
        sub = evaluate(scoped, rule_id=other.id, inputs=inputs, valid_at=when,
                       record=False, _depth=_depth + 1)
        if sub.outcome == "matched":
            ev.outcome = "overridden"
            ev.action = sub.action
            ev.explanation = (
                f"{other.title!r} overrides this rule and it matched, so its "
                f"action applies instead."
            )
            ev.invoked.append(sub.as_dict())
            return finish(ev)

    try:
        # ---- 3 · exceptions, ALL of them, recorded either way -------------
        for exc in row.exceptions or []:
            holds = _all_hold(exc.get("when", []), inputs)
            ev.exceptions_checked.append({
                "key": exc.get("key"), "title": exc.get("title"),
                "concept_path": exc.get("concept_path"),
                "fired": holds,
                "reason": exc.get("reason", ""),
            })
            if holds:
                ev.outcome = "matched"
                ev.action = exc.get("action")
                ev.explanation = (
                    f"Exception {exc.get('title') or exc.get('key')!r} applies: "
                    f"{exc.get('reason', 'stated on the rule')}."
                )
                return finish(ev)

        # ---- 4 · trigger, then the ordered tiers -------------------------
        trigger = row.trigger or {}
        if trigger.get("when") and not _all_hold(trigger["when"], inputs):
            ev.outcome = "no_match"
            ev.explanation = "The rule's trigger conditions were not met."
            return finish(ev)

        # First match wins. Evaluating every band and picking a "best" makes
        # overlapping bands ambiguous, and real policies overlap.
        for i, tier in enumerate(row.tiers or []):
            if _all_hold(tier.get("when", []), inputs):
                ev.outcome = "matched"
                ev.matched_tier = i
                ev.action = tier.get("action")
                ev.explanation = tier.get("explanation") or (
                    f"Band {i + 1} of {len(row.tiers)} matched: "
                    f"{_describe(tier.get('when', []))}."
                )
                for ref in row.invokes or []:
                    other = scoped.session.execute(
                        sqltext("SELECT id FROM helix_decision_rules "
                                " WHERE org_id=:org AND key=:k AND state='active'"),
                        {"org": scoped.org_id,
                         "k": ref.get("rule_key") if isinstance(ref, dict) else ref},
                    ).scalar()
                    if other and _depth < 4:
                        ev.invoked.append(evaluate(
                            scoped, rule_id=other, inputs=inputs, valid_at=when,
                            record=False, _depth=_depth + 1).as_dict())
                return finish(ev)

        ev.outcome = "no_match"
        ev.explanation = (
            f"None of the {len(row.tiers or [])} condition band(s) matched these "
            f"values."
        )
        return finish(ev)

    except RuleRefused as exc:
        # A refusal is a real outcome with a reason, not an exception that
        # escapes to a 500 and tells the caller nothing.
        ev.outcome = "refused"
        ev.explanation = str(exc)
        return finish(ev)


def _describe(conditions: list[dict]) -> str:
    return " and ".join(
        f"{c.get('input')} {c.get('op', '==')} "
        f"{str(c.get('value')).lstrip(INPUT_REF) if isinstance(c.get('value'), str) and str(c.get('value')).startswith(INPUT_REF) else repr(c.get('value'))}"
        for c in conditions
    ) or "no conditions"


def _authority(authority: dict[str, Any]) -> list[dict[str, Any]]:
    out = []
    for role in ("proposer", "approver", "owner"):
        if authority.get(role):
            out.append({"role": role, "who": authority[role]})
    return out


def _record(
    scoped: "TenantSession", *, rule_id: uuid.UUID, lake_id: uuid.UUID,
    ev: Evaluation, evaluated_by: uuid.UUID | None,
) -> None:
    scoped.session.execute(
        sqltext(
            """
            INSERT INTO helix_decision_evaluations
                (id, org_id, lake_id, rule_id, inputs, valid_at, matched_tier,
                 action, outcome, exceptions_checked, authority_chain, invoked,
                 explanation, evaluated_by)
            VALUES (:id, :org, :lake, :rule, CAST(:inputs AS jsonb), :when,
                    :tier, :action, :outcome, CAST(:exc AS jsonb),
                    CAST(:auth AS jsonb), CAST(:inv AS jsonb), :why, :by)
            """
        ),
        {
            "id": uuid.uuid4(), "org": scoped.org_id, "lake": lake_id,
            "rule": rule_id,
            "inputs": json.dumps(ev.inputs, default=str),
            "when": ev.valid_at, "tier": ev.matched_tier, "action": ev.action,
            "outcome": ev.outcome,
            "exc": json.dumps(ev.exceptions_checked, default=str),
            "auth": json.dumps(ev.authority_chain, default=str),
            "inv": json.dumps(ev.invoked, default=str),
            "why": ev.explanation, "by": evaluated_by,
        },
    )
