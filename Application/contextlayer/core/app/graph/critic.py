"""
The critic loop — a bounded revise-until-good-enough pass over machine-authored
concepts.

Adapted from **OntoCast** (Apache License 2.0, growgraph) — specifically
``ontocast/agent/criticise_ontology.py`` and ``ontocast/prompt/criticise_ontology.py``.
What is taken is the *shape* of the loop and its criteria, not the code: OntoCast
is built on LangChain and a LangGraph state machine, and its transitive
dependency closure downgrades this project's torch, which breaks document
conversion. The pattern is worth more than the package.

**Where this runs, and where it must not.** A critic belongs on concepts a
machine wrote from a customer's documents, where nobody has yet read the output.
It has no business anywhere near an installed ontology pack: FIBO, Schema.org
and PROV-O are authored and balloted by standards bodies, and a model invited to
"improve" them will happily do so. That would be the most embarrassing possible
behaviour in a governance product, so the entry point takes extracted drafts and
there is no code path from a pack to this module.

Four properties carried over from OntoCast, each earning its place:

* **Bounded iteration.** ``max_rounds`` with a visit count, because a critic loop
  that cannot terminate is worse than no critic at all — it converts a slow
  extraction into a hung one.
* **Severity-graded fixes carrying evidence.** ``critical`` / ``important`` /
  ``minor``, each quoting the source text. A critique with no quote is an
  opinion, and a steward cannot check it.
* **A score threshold as the gate**, satisfied by the critic's own ``success``
  flag *or* a score above the bar — the disjunction matters, since a critic that
  finds nothing wrong should not be forced to invent a number.
* **A systemic summary kept apart from the individual fixes**, so the output
  names a pattern rather than repeating itself twenty times.

And two properties that are ours, because this is a governed platform rather
than a pipeline:

* **The deterministic checks run first and always**, with no model involved. They
  cost nothing, they cannot hallucinate, and they catch the errors that actually
  recur. A model is asked only about what a rule cannot decide.
* **The loop proposes; it never writes.** Its output is a report attached to a
  review-queue item. Propose-only is not a phase here either.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

#: Severity vocabulary, from OntoCast. Ordered, because a report is read from
#: the top and the ordering is the triage.
SEVERITIES = ("critical", "important", "minor")

#: The bar a draft must clear. OntoCast uses 90; kept, because the number is
#: only meaningful relative to the criteria it scores against and those came
#: with it.
PASS_SCORE = 90


@dataclass
class Fix:
    """One actionable change, with the evidence that justifies it."""

    severity: str
    subject: str
    problem: str
    suggestion: str
    #: A quote from the source text. Required for a model-authored fix and
    #: empty for a deterministic one, where the rule IS the evidence.
    evidence: str = ""

    def __post_init__(self) -> None:
        if self.severity not in SEVERITIES:
            raise ValueError(
                f"{self.severity!r} is not a severity. Use one of {SEVERITIES}.")


@dataclass
class Critique:
    """What a round of criticism concluded."""

    score: int
    success: bool
    strengths: list[str] = field(default_factory=list)
    fixes: list[Fix] = field(default_factory=list)
    summary: str = ""
    rounds: int = 1
    #: True when the model was never consulted -- because none is bound, or
    #: because the deterministic pass already found blocking problems. Surfaced
    #: rather than inferred: a report a steward reads as model-reviewed when it
    #: was not is worse than no report.
    deterministic_only: bool = True

    @property
    def passed(self) -> bool:
        # OntoCast's disjunction: `success or score > 90`. A critic finding
        # nothing wrong should not have to invent a number to say so.
        return self.success or self.score > PASS_SCORE

    @property
    def blocking(self) -> list[Fix]:
        return [f for f in self.fixes if f.severity == "critical"]

    def as_dict(self) -> dict[str, Any]:
        return {
            "score": self.score, "passed": self.passed, "rounds": self.rounds,
            "deterministic_only": self.deterministic_only,
            "summary": self.summary, "strengths": self.strengths,
            "fixes": [f.__dict__ for f in self.fixes],
        }


# ---------------------------------------------------------------------------
#  The deterministic pass — no model, always runs
# ---------------------------------------------------------------------------
#: A concept whose description merely restates its title carries no meaning. It
#: is the most common failure of machine extraction and the one a model is least
#: likely to flag, because the text is locally fluent.
_FILLER = re.compile(
    r"^(a|an|the)?\s*\{?title\}?\s*(is|refers to|means|represents)?\s*"
    r"(a|an|the)?\s*(concept|entity|thing|item|object)?\.?$",
    re.I,
)

#: A name that identifies ONE thing rather than a kind.
#:
#: The signal is position, not the presence of a digit. In an instance name the
#: number IS the identifier and comes last — "Patient 4471", "Order 998877",
#: "INV-2025". In a kind, a number is qualifying and something follows it —
#: "ISO 9001 Certification", "Tier 1 Capital", "Basel III Ratio".
#:
#: Position rather than a list of known standards, because a list of standard
#: prefixes is exactly the hardcoded vocabulary this platform exists to stop
#: shipping: it works for the standards someone thought of and silently
#: mis-fires on every other industry's.
_INSTANCE_NAME = re.compile(r"(?:\d{4,}|#\s*\d+|[A-Z]{2,}-\d+)\s*$")


def deterministic_pass(concepts: list[dict], edges: list[dict]) -> list[Fix]:
    """Every check that a rule can decide, so no model is asked to.

    OntoCast's criteria map onto these: *Abstraction* becomes the instance
    check, *Structure* the orphan check, *Completeness* the description checks,
    *Correctness* the self-loop and duplicate checks.
    """
    fixes: list[Fix] = []
    by_path = {c["path"]: c for c in concepts}

    for c in concepts:
        title = (c.get("title") or "").strip()
        desc = (c.get("description") or "").strip()

        if not title:
            fixes.append(Fix("critical", c["path"], "The concept has no title.",
                             "Give it the name a domain expert would use."))
        if not desc:
            fixes.append(Fix("important", c["path"], "The concept has no description.",
                             "State what it means and, where it helps, what it is NOT."))
        # Case-INSENSITIVE substitution. "Patient" / "A patient." is the exact
        # shape this check exists to catch, and a case-sensitive replace misses
        # it — the check passed its own test suite while never firing on the
        # example in its own docstring.
        elif desc.lower() == title.lower() or _FILLER.match(
                re.sub(re.escape(title), "{title}", desc, flags=re.I) if title else desc):
            # "Patient — A patient." is fluent, locally plausible, and empty.
            fixes.append(Fix(
                "important", c["path"],
                "The description restates the title and adds no meaning.",
                "Say what distinguishes this concept from its neighbours — a "
                "definition a reader could apply to decide a borderline case."))
        elif len(desc) < 25:
            fixes.append(Fix("minor", c["path"],
                             f"The description is {len(desc)} characters.",
                             "A definition shorter than a sentence rarely settles anything."))

        # Abstraction, from OntoCast's criteria: an ontology models KINDS. A
        # concept named for one instance ("Patient 4471", "Order 998877") means
        # the extractor confused data for meaning, and every fact loaded against
        # it afterwards inherits the mistake.
        if title and _INSTANCE_NAME.search(title):
            fixes.append(Fix(
                "critical", c["path"],
                f"{title!r} names a specific instance rather than a kind.",
                "Model the kind and let the instance be data. An ontology that "
                "contains its own rows cannot be reused for the next period."))

    seen_titles: dict[str, str] = {}
    for c in concepts:
        key = (c.get("title") or "").strip().lower()
        if not key:
            continue
        if key in seen_titles:
            fixes.append(Fix(
                "important", c["path"],
                f"Shares a title with {seen_titles[key]}.",
                "Merge them, or make each title say how the two differ. Two "
                "concepts with one name is a question nobody can answer later."))
        else:
            seen_titles[key] = c["path"]

    linked = {e["from_path"] for e in edges} | {e["to_path"] for e in edges}
    for c in concepts:
        if c["path"] not in linked and len(concepts) > 1:
            fixes.append(Fix(
                "minor", c["path"], "Nothing connects to this concept.",
                "Relate it to something, or drop it. An unconnected concept is "
                "retrievable by name only, which is what a glossary already does."))

    for e in edges:
        if e["from_path"] == e["to_path"]:
            fixes.append(Fix("critical", e["from_path"],
                             f"A {e['edge_type']!r} edge points at itself.",
                             "Remove it, or correct the endpoint."))
        for end in ("from_path", "to_path"):
            if e[end] not in by_path:
                fixes.append(Fix(
                    "critical", e[end],
                    f"A {e['edge_type']!r} edge names a concept that does not exist.",
                    "Add the concept or drop the relationship."))

    return fixes


def _score(fixes: list[Fix], concepts: int) -> int:
    """A score from the fixes, weighted by severity and scaled to size.

    Deliberately arithmetic. A model-assigned score is a number with no units
    that drifts between runs and between models, and OntoCast's own thresholds
    only mean something against a stable scale.
    """
    if not concepts:
        return 0
    weight = {"critical": 12, "important": 4, "minor": 1}
    penalty = sum(weight[f.severity] for f in fixes)
    # Normalised per concept so a 300-concept pack is not punished for being
    # large, then capped: a draft with one critical fault is not 99% correct.
    scaled = penalty / max(1, concepts) * 10
    score = max(0, min(100, round(100 - scaled)))
    if any(f.severity == "critical" for f in fixes):
        score = min(score, PASS_SCORE - 1)
    return score


# ---------------------------------------------------------------------------
#  The loop
# ---------------------------------------------------------------------------
def criticise(
    concepts: list[dict],
    edges: list[dict],
    *,
    source_text: str | None = None,
    ask_model: Callable[[list[dict], list[dict], str, list[Fix]], Critique] | None = None,
    max_rounds: int = 3,
    revise: Callable[[list[dict], list[dict], list[Fix]], tuple[list[dict], list[dict]]]
    | None = None,
) -> tuple[list[dict], list[dict], Critique]:
    """Criticise a draft, optionally revising it, and return the report.

    ``ask_model`` and ``revise`` are injected rather than imported so this
    module has no dependency on a model binding, no network access in tests, and
    no opinion about which slot the caller resolves. With neither supplied the
    function is a pure deterministic audit, which is the correct behaviour when
    no model is bound — not an error, and not a silent pass.

    ``max_rounds`` is the OntoCast visit cap. Without it a critic that keeps
    finding the same fault and a reviser that keeps not fixing it will run until
    something else times out, and the failure will be reported as a timeout
    rather than as a disagreement between two components.
    """
    if max_rounds < 1:
        raise ValueError("max_rounds must be at least 1; zero rounds is not a critic.")

    critique = Critique(score=0, success=False)
    for round_no in range(1, max_rounds + 1):
        fixes = deterministic_pass(concepts, edges)
        score = _score(fixes, len(concepts))
        critique = Critique(
            score=score,
            success=not fixes,
            fixes=fixes,
            rounds=round_no,
            deterministic_only=True,
            summary=_summarise(fixes),
        )

        # The model is asked only about what a rule cannot decide, and only once
        # the mechanical faults are gone -- asking it to review a draft with a
        # dangling edge wastes a call on something a regex already found.
        if ask_model is not None and not critique.blocking:
            judged = ask_model(concepts, edges, source_text or "", fixes)
            judged.rounds = round_no
            judged.deterministic_only = False
            judged.fixes = fixes + judged.fixes
            judged.score = min(judged.score, _score(judged.fixes, len(concepts)))
            critique = judged

        if critique.passed or revise is None or round_no == max_rounds:
            break
        concepts, edges = revise(concepts, edges, critique.fixes)

    return concepts, edges, critique


def _summarise(fixes: list[Fix]) -> str:
    """The systemic pattern, not a restatement of the list.

    OntoCast is explicit that the summary must identify patterns rather than
    repeat individual fixes, and it is right: twenty lines of "missing
    description" is a fact about the extractor, and saying so once is what tells
    somebody where to look.
    """
    if not fixes:
        return "No faults found by the deterministic checks."
    counts: dict[str, int] = {}
    for f in fixes:
        counts[f.problem.split(".")[0]] = counts.get(f.problem.split(".")[0], 0) + 1
    ranked = sorted(counts.items(), key=lambda kv: -kv[1])
    lead = ranked[0]
    if lead[1] >= 3:
        return (f"{lead[1]} concepts share one fault — {lead[0].lower()} — which points at "
                f"the extraction step rather than at individual concepts.")
    return f"{len(fixes)} unrelated faults across {len(set(f.subject for f in fixes))} concepts."
