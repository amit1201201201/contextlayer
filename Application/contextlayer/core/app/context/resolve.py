"""The runtime: which of the enterprise's knowledge matters for THIS request.

The ordering is the design, and it is worth stating before any code:

    Fetch the salary, then ask a model whether it should have been fetched, and
    the value is already in the model's working context. Every refusal after
    that point is a request that it please forget.

So authorisation here is **deterministic and happens first**. No model call sits
on this path. A language model is excellent at deciding what a question means
and hopeless as a load-bearing control, because its answer is a probability and
a control has to be a fact. The split this module keeps:

    model      → what does this question mean, who is it about
    THIS CODE  → is it allowed
    model      → say it well

WHAT AN UNEVALUABLE CONDITION DOES
----------------------------------
An extracted condition can name a field this engine does not know. Neither
default is safe: denying on it refuses people for a rule nobody can check, and
allowing on it silently drops a control somebody approved. So it does NEITHER —
the artifact is recorded in `considered` with the reason, counted in
`inconclusive`, and the caller can see that a matching rule could not be
evaluated. Silence is the one outcome that is definitely wrong.
"""
from __future__ import annotations

import re

import json
import logging
import uuid
from dataclasses import dataclass, field
from datetime import date
from typing import Any

from sqlalchemy import text as sqltext

log = logging.getLogger(__name__)

#: Seniority, least to most. Used only when a policy names a threshold rather
#: than an exact role ("G7 and above"). Ordering roles is a customer decision;
#: this is the fallback the shipped artifacts assume, and an `authority`
#: artifact naming an explicit role always beats it.
DEFAULT_RANK: tuple[str, ...] = (
    "intern", "analyst", "associate", "consultant", "senior associate",
    "manager", "senior manager", "director", "partner", "chairperson",
)


@dataclass
class Resolution:
    """The verdict, and everything needed to defend it."""

    decision: str = "allow"                 # allow | deny | allow_masked
    reason: str = ""
    considered: list[dict[str, Any]] = field(default_factory=list)
    applied: list[dict[str, Any]] = field(default_factory=list)
    #: Matched, but the engine could not evaluate the condition. Surfaced
    #: rather than resolved either way — see the module docstring.
    inconclusive: list[dict[str, Any]] = field(default_factory=list)
    mask: list[str] = field(default_factory=list)
    requires_approval: list[str] = field(default_factory=list)
    #: Non-enforcing artifacts that reached the answer as context.
    informs: list[dict[str, Any]] = field(default_factory=list)
    #: WHICH ARTIFACT SET `decision`. `applied` is every artifact that fired, in
    #: precedence order, and its first entry is not necessarily the one that
    #: decided — an `inform` can fire first and be named as the reason a value
    #: was withheld, which points a steward at the wrong sentence to fix.
    decided_by: dict[str, Any] | None = None

    @property
    def allowed(self) -> bool:
        return self.decision != "deny"


def _rank(role: str | None) -> int | None:
    key = str(role or "").strip().lower()
    return DEFAULT_RANK.index(key) if key in DEFAULT_RANK else None


def _alternatives(want: Any) -> set[str]:
    """The values a condition will accept, lowercased.

    Policies are written in sentences, and sentences name alternatives:
    "a colleague at G4 or G5", "permanent or fixed_term". The extractor records
    what the sentence said, so the condition arrives as the STRING `G4 or G5` —
    and an equality test against an actor whose role is `G5` fails. The control
    is approved, bound to the right concepts, in force, and inert.

    Splitting is deliberately conservative. ` or ` and `/` are explicit
    disjunction markers and are always split. A COMMA IS NOT: `London, United
    Kingdom` is one place, and splitting it would let an actor in London satisfy
    a condition meant for the whole country — which on an `allow` artifact is an
    over-permission invented out of punctuation. Commas are split only inside a
    string that already contains ` or `, where the list reading is what the
    sentence means: `G4, G5 or G6`.

    A JSON list is taken as-is, which is what the extraction contract now asks
    for; this parsing is the fallback for when the model writes prose anyway.
    """
    if isinstance(want, (list, tuple, set)):
        return {str(v).strip().lower() for v in want if str(v).strip()}

    text = str(want).strip().lower()
    if not text:
        return set()

    parts = re.split(r"\s+or\s+|/", text)
    if len(parts) > 1:
        expanded: list[str] = []
        for part in parts:
            expanded.extend(part.split(","))
        parts = expanded
    return {p.strip() for p in parts if p.strip()}


def _matches(artifact: dict[str, Any], *, actor: dict[str, Any],
             subject_ids: set[str], attribute: str | None,
             scope_satisfied: bool = False,
             ) -> tuple[bool, str | None, str | None]:
    """Does this artifact apply? Returns (applies, unevaluable_why, skipped_why).

    An artifact applies when it TALKS ABOUT something the request touches and
    its condition holds of the actor. Both halves are required: a policy about
    Compensation is irrelevant to a headcount question, and a policy about
    Associates is irrelevant when a Director asks.

    `skipped_why` is set when the artifact WAS about the subject and still did
    not apply. It is not an error — it is the sentence that answers "there is a
    policy about exactly this, so why did nothing happen?", and the absence of
    it is what made a silently disarmed control look identical to one that had
    nothing to say.
    """
    bindings = artifact.get("bindings") or []
    bound = {str(b["concept_id"]) for b in bindings if b.get("concept_id")}
    # `scope_satisfied` means the CALLER already established that this artifact
    # is about the thing being asked, through a relationship the artifact's own
    # sentence cannot carry — an approved `constrains` edge from the policy's
    # concept to a source table. Re-testing the sentence's own bindings on top
    # of that rejects every artifact: a policy about *compensation* is bound to
    # *compensation*, never to `payslips`, so the intersection is always empty
    # and twenty in-scope artifacts resolve to nothing considered. Subjects
    # still narrow further whenever the caller passes any.
    if bound and not (bound & subject_ids):
        if not scope_satisfied or subject_ids:
            return False, None, None

    # ---- ATTRIBUTE SCOPE: REINFORCES, NEVER OVERTURNS -----------------------
    #
    # An approved CONCEPT BINDING is the authoritative scope. A person chose the
    # concept and approved it. An attribute `mention` is free text a model
    # extracted from a sentence, and it is routinely not an attribute at all —
    # the run that exposed this tagged "another employee" as one.
    #
    # Letting that free text EXCLUDE a concept-bound artifact means a model's
    # mislabel silently disarms an approved control, and the request is allowed
    # with `considered` empty: no error, no trace, nothing to argue with. That is
    # the exact failure this module's docstring says it will not have.
    #
    # So attribute narrowing applies only where it is the artifact's ONLY scope,
    # and it matches loosely — "rating" against "performance review rating" is
    # the same attribute described at two lengths, and the strict reading of that
    # mismatch is a dropped control.
    attrs = {str(b["mention"]).strip().lower() for b in bindings
             if b.get("role") == "attribute" and str(b.get("mention") or "").strip()}
    if attrs and attribute and not bound:
        want = attribute.strip().lower()
        if not any(want == a or want in a or a in want for a in attrs):
            return False, None, (
                f"scoped to {sorted(attrs)[0]!r}, and this request is about "
                f"{want!r}"
            )

    condition = artifact.get("condition") or {}
    if not isinstance(condition, dict) or not condition:
        return True, None, None

    actor_role = str(actor.get("role") or "").strip().lower()
    for key, want in condition.items():
        field_name = str(key).strip().lower()
        wanted = str(want).strip().lower()
        allowed = _alternatives(want)

        if field_name in ("role", "subject.role", "actor.role", "requester_role"):
            if actor_role not in allowed:
                return False, None, (
                    f"applies to {want}, and this request is from "
                    f"{actor_role or 'somebody with no resolved role'}"
                )

        elif field_name in ("min_role", "role_at_least", "grade_at_least"):
            have, need = _rank(actor_role), _rank(str(want))
            if have is None or need is None:
                return False, f"cannot rank {actor_role!r} against {want!r}", None
            if have < need:
                return False, None, f"applies to {want} and above"

        elif field_name in ("target_role", "subject_role", "resource.role"):
            if str(actor.get("target_role") or "").strip().lower() not in allowed:
                return False, None, f"applies when the request is about a {want}"

        elif field_name in ("classification", "sensitivity", "resource.classification"):
            if str(actor.get("classification") or "").strip().lower() not in allowed:
                return False, None, f"applies to {want} data"

        elif field_name in ("jurisdiction", "geography", "country"):
            if str(actor.get("geography") or "").strip().lower() not in allowed:
                return False, None, f"applies in {want}"

        elif field_name in ("self", "is_self", "own_record"):
            # WHOSE RECORD. `target_id` is set when the question named somebody
            # or asked about the asker; unset it stays different from the
            # asker's own id, so "about somebody else" is the reading a question
            # with no named subject gets. That is the safe direction: a general
            # question about a protected attribute is treated as being about
            # other people, not as being about oneself.
            same = str(actor.get("employee_id") or "") == str(actor.get("target_id") or "")
            if bool(want) is not same:
                return False, None, (
                    "applies only to your own record" if want
                    else "applies only to somebody else's record"
                )

        else:
            # UNKNOWN FIELD. Not a match and not a miss — the caller is told.
            return False, f"condition field {field_name!r} is not evaluable here", None

    return True, None, None


def resolve(
    scoped,
    *,
    product_id: uuid.UUID | None,
    lake_id: uuid.UUID,
    actor: dict[str, Any],
    subject_concept_ids: set[str] | None = None,
    attribute: str | None = None,
    question: str | None = None,
    intent: dict[str, Any] | None = None,
    on: date | None = None,
    only_artifact_ids: set[str] | None = None,
    record: bool = True,
) -> Resolution:
    """Decide, from approved policy alone, before any protected value is read.

    `on` is the day the decision is ABOUT — defaulting to today, but passed
    explicitly when replaying, so "which policy applied in August" is answerable
    with the policy that applied in August rather than the one in force now.

    `only_artifact_ids` narrows WHICH ARTIFACTS ARE ABOUT THIS AT ALL, for
    callers that already know from an approved relationship the artifact's own
    sentence cannot express. An artifact reading "an Associate may not view the
    compensation of another employee" is bound to *Associate* and
    *compensation* — never to `payslips` — so a question about a change to
    `payslips` cannot reach it through `subject_concept_ids`. The graph holds
    that link, as an approved `constrains` edge from the policy's own concept to
    the table's, and a caller passing it here is supplying scope, not an
    outcome: every condition, every precedence rule and every guardrail below
    is still evaluated exactly as it would be.

    Omitted, nothing changes. `None` is not an empty set — an empty set means
    "the caller found no artifact about this", and the honest answer to that is
    that nothing was considered rather than that everything was.
    """
    day = on or date.today()
    subjects = {str(s) for s in (subject_concept_ids or set())}

    rows = scoped.session.execute(
        sqltext(
            """
            SELECT a.id, a.kind, a.title, a.statement, a.condition, a.effect,
                   a.scope, a.priority, a.jurisdiction, a.authority,
                   a.effective_from, a.effective_to, a.source_document, a.quote,
                   coalesce(
                     (SELECT jsonb_agg(jsonb_build_object(
                                'mention', b.mention, 'role', b.role,
                                'concept_id', b.concept_id))
                        FROM helix_context_bindings b
                       WHERE b.artifact_id = a.id),
                     '[]'::jsonb) AS bindings
              FROM helix_context_artifacts a
             WHERE a.lake_id = :lake
               AND a.product_id IS NOT DISTINCT FROM :pid
               AND a.recorded_to IS NULL
               AND a.state = 'approved'
               AND (a.effective_from IS NULL OR a.effective_from <= :day)
               AND (a.effective_to   IS NULL OR a.effective_to   >= :day)
            """
        ),
        {"lake": lake_id, "pid": product_id, "day": day},
    ).mappings().all()

    if only_artifact_ids is not None:
        keep = {str(a) for a in only_artifact_ids}
        rows = [r for r in rows if str(r["id"]) in keep]

    out = Resolution()
    matched: list[dict[str, Any]] = []

    for r in rows:
        art = dict(r)
        applies, why, skipped = _matches(art, actor=actor, subject_ids=subjects,
                                         attribute=attribute,
                                         scope_satisfied=only_artifact_ids is not None)
        summary = {
            "id": str(art["id"]), "kind": art["kind"], "title": art["title"],
            "scope": art["scope"], "priority": art["priority"],
            "source": art["source_document"], "quote": art["quote"],
        }
        if why:
            out.inconclusive.append({**summary, "why": why})
            out.considered.append({**summary, "applied": False, "why": why})
            continue
        if not applies:
            # RECORDED, NOT DISCARDED. This artifact is about the very thing
            # that was asked and still did not fire. Left silent, the only
            # evidence of an approved control that stopped working is an answer
            # that arrives — which reads exactly like permission.
            if skipped:
                out.considered.append({**summary, "applied": False, "why": skipped})
            continue
        matched.append(art)
        out.considered.append({**summary, "applied": True})

    # PRECEDENCE. Guardrails first and unbeatable, then explicit priority, then
    # specificity. Sorted rather than short-circuited so `applied` records the
    # whole ordering and "was the exception considered?" has an answer.
    scopes = ("global", "jurisdiction", "department", "role", "product")

    def key(a: dict[str, Any]) -> tuple[int, int, int]:
        try:
            spec = scopes.index(str(a.get("scope") or "global"))
        except ValueError:
            spec = 0
        return (1 if a["kind"] == "guardrail" else 0, int(a.get("priority") or 0), spec)

    matched.sort(key=key, reverse=True)

    for art in matched:
        effect = art.get("effect") or {}
        action = str(effect.get("action") or "inform").strip().lower()
        entry = {"id": str(art["id"]), "kind": art["kind"], "title": art["title"],
                 "action": action, "statement": art["statement"],
                 "quote": art["quote"], "source": art["source_document"]}

        if action == "deny":
            out.decision = "deny"
            out.decided_by = entry
            out.reason = art["statement"]
            out.applied.append(entry)
            # A guardrail ends it. Nothing below may reverse an absolute
            # prohibition, which is the only thing that makes it absolute.
            if art["kind"] == "guardrail":
                break
        elif action == "allow":
            # An explicit allow beats a deny of LOWER precedence only — the
            # sort already guaranteed that, so reaching here means this one won.
            if out.decision == "deny":
                out.decision = "allow"
                out.reason = art["statement"]
                out.decided_by = entry
            out.applied.append(entry)
        elif action == "mask":
            if out.decision != "deny":
                out.decision = "allow_masked"
                out.decided_by = entry
            detail = str(effect.get("detail") or "").strip()
            if detail:
                out.mask.append(detail)
            out.applied.append(entry)
        elif action == "require_approval":
            out.requires_approval.append(str(effect.get("detail") or art["statement"]))
            out.applied.append(entry)
        else:
            out.informs.append(entry)

    if out.decision == "allow" and not out.reason:
        out.reason = "No approved policy refuses this request."

    if record:
        scoped.session.execute(
            sqltext(
                """
                INSERT INTO helix_context_resolutions
                    (org_id, product_id, actor, question, intent, subjects,
                     considered, applied, decision, reason, valid_at)
                VALUES (helix_current_org(), :pid, CAST(:actor AS jsonb), :q,
                        CAST(:intent AS jsonb), CAST(:subjects AS jsonb),
                        CAST(:considered AS jsonb), CAST(:applied AS jsonb),
                        :decision, :reason, now())
                """
            ),
            {
                "pid": product_id, "actor": json.dumps(actor), "q": question,
                "intent": json.dumps(intent or {}),
                "subjects": json.dumps(sorted(subjects)),
                "considered": json.dumps(out.considered),
                "applied": json.dumps(out.applied),
                "decision": out.decision, "reason": out.reason,
            },
        )

    return out
