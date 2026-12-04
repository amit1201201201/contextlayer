"""One context artifact, and the vocabulary of kinds.

An artifact is an INSTRUCTION TO THE RUNTIME, not a statement about the world.
That distinction decides everything else in this module: a statement is judged
by whether it is true, an instruction by whether it fires when it should. A
policy that never matches is not a harmless inaccuracy — it is a control that
silently is not there, which looks exactly like permission.
"""
from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import date
from typing import Any

#: The kinds, and what each one is FOR at runtime.
#:
#: Deliberately closed, and mirrored by a CHECK constraint. The resolver
#: dispatches on this value, so an unknown kind is one it ignores — and an
#: ignored access policy is indistinguishable from an absent one.
KINDS: dict[str, str] = {
    # --- the ones that can refuse ------------------------------------------
    "guardrail": (
        "What must never happen, whoever asks. Evaluated first and cannot be "
        "overridden by scope or priority."
    ),
    "policy": (
        "Who may do what, under which conditions. The ordinary access rule, "
        "and the kind precedence exists to arbitrate."
    ),
    "authority": (
        "What a role is entitled to — an approval limit, a class of data it "
        "may read. The half a policy refers to but does not itself define."
    ),
    "exception": (
        "A carve-out from a policy that would otherwise refuse. Beats the "
        "policy it names, and only that one."
    ),
    "approval": (
        "Who else must agree before an action completes. Does not refuse; "
        "adds a required party."
    ),
    # --- the ones that inform rather than refuse ---------------------------
    "procedure": "The steps, and who performs them.",
    "terminology": (
        "Aliases and acronyms. HRBP = HR Business Partner. Feeds entity "
        "resolution, so a question phrased in house language still lands."
    ),
    "temporal": "When something takes effect, expires, or is due.",
    "anti_pattern": "What has gone wrong before and should not be repeated.",
}

#: Kinds whose failure mode is a DISCLOSURE rather than a worse answer. These
#: are never auto-approved, whatever the extractor's confidence, and the review
#: surface sorts them first.
ENFORCING: frozenset[str] = frozenset({"guardrail", "policy", "authority", "exception"})

#: Scope tiers, least specific first. Position IS the precedence — a more
#: specific instruction beats a more general one, which is what people mean
#: when they say "the India policy overrides the global one".
SCOPES: tuple[str, ...] = ("global", "jurisdiction", "department", "role", "product")

#: Which side of an instruction a mention plays. The DB enforces this exact set
#: — an out-of-vocabulary role is a CHECK violation, and a CHECK violation in the
#: middle of an authoring run rolls back every artifact extracted before it.
#:
#: That is not hypothetical. A run over three documents died on one binding whose
#: role came back as `department`, which is a SCOPE tier, not a role — and the two
#: vocabularies sit four lines apart in the extraction contract, one of them
#: containing the literal word `role`. The model confusing them is predictable,
#: so the platform normalises at the boundary rather than trusting the prompt and
#: discovering the answer from Postgres.
ROLES: frozenset[str] = frozenset({
    "subject",    # who the instruction is ABOUT
    "object",     # what is accessed or acted on
    "attribute",  # the specific field at stake
    "actor",      # who performs or approves
    "resource",   # the system or scope it applies in
})

#: The confusions worth keeping information from. Everything else falls back to
#: `subject` — the dataclass default, and the reading that neither narrows an
#: artifact's scope nor invents an actor for it.
_ROLE_SYNONYMS: dict[str, str] = {
    # scope tiers and other "who" words the extractor reaches for
    "department": "subject", "team": "subject", "group": "subject",
    "org": "subject", "organisation": "subject", "organization": "subject",
    "grade": "subject", "tier": "subject", "person": "subject",
    "employee": "subject", "colleague": "subject", "who": "subject",
    # the field at stake
    "field": "attribute", "column": "attribute", "property": "attribute",
    "value": "attribute", "data": "attribute", "datum": "attribute",
    # who performs or approves
    "approver": "actor", "owner": "actor", "performer": "actor",
    "authority": "actor", "committee": "actor", "signatory": "actor",
    # where it applies
    "system": "resource", "scope": "resource", "region": "resource",
    "jurisdiction": "resource", "entity": "resource", "location": "resource",
    # what is acted on
    "target": "object", "record": "object", "dataset": "object",
    "table": "object", "document": "object", "report": "object",
}


def normalise_role(raw: object) -> tuple[str, str | None]:
    """Coerce an extractor's role into the vocabulary the CHECK allows.

    Returns `(role, corrected_from)` — the second is None when the model was
    already in vocabulary, and the original string when it was not, so the
    caller can say what it changed instead of changing it quietly.

    A bad role is COERCED, never a reason to drop the artifact. The mention
    still names the right concept and the statement still says the right thing;
    only which side it plays is defaulted. Losing a whole policy over one word
    would be a worse answer than a policy whose mention reads `subject`.
    """
    text = str(raw or "").strip().lower()
    if text in ROLES:
        return text, None
    if not text:
        return "subject", None
    return _ROLE_SYNONYMS.get(text, "subject"), str(raw).strip()


def sanitise(art: "Artifact") -> list[str]:
    """Make an artifact WRITEABLE, and say what had to change to get there.

    Four columns on `helix_context_artifacts` carry CHECK constraints, and every
    one of them is reachable from model output: `kind`, `scope`, `state`, and
    `effective_to >= effective_from`. A violation fires mid-INSERT, inside the
    transaction holding every artifact extracted before it, so ONE bad value
    from ONE sentence discards the whole run and reaches the user as
    `internal.unhandled` — a defect, for a document that was fine.

    That is not a hypothetical either. A run over three documents died on

        Effective from 2026-04-01. Supersedes version 3.8, which expires
        2026-03-31.

    where the extractor read the SUPERSEDED version's expiry as this one's, and
    handed Postgres an artifact that ended before it began.

    So the values are corrected here and the corrections are returned rather
    than swallowed. Everything written by this path lands `proposed`, so the
    note reaches a reviewer who can read the sentence and set the real date —
    which is the right person to decide it, and was never the transaction.

    The direction of each correction is deliberate. An artifact kept IN FORCE
    too widely can only refuse, mask or ask for approval where it need not have;
    an artifact dropped or expired stops refusing entirely, and that failure is
    a disclosure. Where the two conflict, this keeps the control.
    """
    notes: list[str] = []

    if art.scope not in SCOPES:
        notes.append(f"scope {art.scope!r} is not one of {list(SCOPES)} — read as 'global'")
        art.scope = "global"

    if art.kind not in KINDS:
        notes.append(f"kind {art.kind!r} is not a known kind — read as 'policy'")
        art.kind = "policy"

    # AN END BEFORE ITS START is almost always the extractor attaching a
    # superseded version's expiry to the current one. The end date goes, the
    # artifact stays in force, and the note carries the discarded date so a
    # reviewer can restore it if it was right.
    if (art.effective_from is not None and art.effective_to is not None
            and art.effective_to < art.effective_from):
        notes.append(
            f"effective_to {art.effective_to} is before effective_from "
            f"{art.effective_from} — the end date was dropped, and this stays "
            f"in force until a reviewer sets one"
        )
        art.effective_to = None

    return notes


#: What an artifact can do to a request.
EFFECTS: frozenset[str] = frozenset({
    "deny",          # refuse outright
    "allow",         # permit explicitly — how an exception beats a policy
    "mask",          # answer, without the protected value
    "require_approval",
    "inform",        # carries no verdict; reaches the model as context
})


@dataclass
class Binding:
    """One concept an artifact talks about, and which side it plays.

    `concept_id` is None when the extractor named something this product does
    not model. That is kept, not dropped: an artifact about `TravelRequest` in a
    product with no such concept would never match at runtime, and reporting it
    as unbound is the difference between a visible gap and a silent one.
    """

    mention: str
    role: str = "subject"           # subject | object | attribute | actor | resource
    concept_id: uuid.UUID | None = None

    @property
    def resolved(self) -> bool:
        return self.concept_id is not None


@dataclass
class Artifact:
    """A draft instruction, before a human has agreed to it."""

    kind: str
    title: str
    statement: str

    condition: dict[str, Any] = field(default_factory=dict)
    effect: dict[str, Any] = field(default_factory=dict)
    bindings: list[Binding] = field(default_factory=list)

    scope: str = "global"
    jurisdiction: str | None = None
    priority: int = 0
    authority: str | None = None

    effective_from: date | None = None
    effective_to: date | None = None

    source_document: str | None = None
    source_passage_id: uuid.UUID | None = None
    quote: str | None = None
    extracted_by: str | None = None
    confidence: float | None = None

    # ------------------------------------------------------------------ #
    @property
    def enforcing(self) -> bool:
        return self.kind in ENFORCING

    @property
    def unbound(self) -> list[Binding]:
        return [b for b in self.bindings if not b.resolved]

    def precedence(self) -> tuple[int, int, int]:
        """How this artifact sorts against another that also matched.

        Three keys, most significant first, and each is there for a reason a
        two-key version got wrong:

        1. **Guardrails outrank everything.** A guardrail that could be beaten
           by a higher-priority policy is not a guardrail.
        2. **Explicit priority**, so one artifact can be promoted without
           inventing a scope tier for it.
        3. **Specificity** — a role-scoped instruction beats a global one. This
           is last, not first, because "more specific" is a good default and a
           bad override: an emergency exception has to be able to win without
           being reclassified as role-scoped.
        """
        try:
            specificity = SCOPES.index(self.scope)
        except ValueError:          # pragma: no cover - CHECK forbids it
            specificity = 0
        return (1 if self.kind == "guardrail" else 0, self.priority, specificity)

    def in_force(self, on: date) -> bool:
        """Whether this is IN FORCE on a given day.

        Asked with the date of the decision, never `today`, so a decision can be
        explained months later with the policy that actually applied at the
        time rather than the one that applies now.
        """
        if self.effective_from and on < self.effective_from:
            return False
        if self.effective_to and on > self.effective_to:
            return False
        return True
