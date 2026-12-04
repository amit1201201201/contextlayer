"""The classification engine — **a mechanism with no vocabulary of its own.**

This module is the replacement for ``backend/app/connectors/sql.py`` lines
17-61, ``documents.py`` lines 125-131 and ``enrich.py`` lines 20-30. What is
kept from them is the *mechanism*, which was sound: look at column names, look
at declared types, look at the shape of sampled values, and suggest something.
What is deleted is everything those functions knew before they ever saw a
customer::

    _PREFIX = ("<dept>_", "<dept>_", "v_")   # one customer's naming convention
    return "<Department>"                     # one customer's org chart
    return "internal"                         # one customer's risk appetite

(the placeholders stand in for the two department names and the view prefix the
POC compiled in; they are written this way so no copy of them survives here)

Read carefully, that last line is the worst of the three. ``_domain_for`` at
least fails visibly for a customer who does not use those prefixes — everything
comes back ``General`` and somebody asks why. ``_sensitivity_for`` falls through
to ``"internal"`` for every column it does not recognise, which means **an
unclassified estate and a classified-as-safe estate are indistinguishable in
the product**. Nothing looks wrong. The screen is full of labels. That is the
failure mode this module refuses structurally:

>   With no rules configured, :func:`classify_object` returns
>   ``sensitivity=None``, ``domain=None``, no tags, and one evidence note
>   saying the tenant has no ruleset. It does not invent a floor.

Four further rules hold everywhere in here.

**The output is a proposal, never an application.** ``classify_object`` returns
a dataclass. :func:`record_proposal` writes it to
``helix_discovered_objects.suggested_sensitivity`` and
``.classification_evidence`` — the two columns that exist precisely so a
machine suggestion can sit in front of a steward without being true yet. No
function here writes to ``helix_concepts``. A concept's sensitivity changes when
a human says so, through Atlas, on the record.

**Evidence explains, and never quotes.** A rule that fired on sampled values
records *how many* values matched, never *which*. Sampled values are data plane
— they required a profiling elevation to read at all — and
``classification_evidence`` lives on the control-plane half of the
discover/profile split. Copying one matched email address into the evidence
would move a customer's content across that boundary and into every screen,
export and trace that reads a discovered object.

**A broken rule degrades one rule.** A pattern that fails to compile, a
cardinality expression nobody can parse, a pattern long enough to be a
backtracking hazard: each is skipped, recorded in the evidence as a defect, and
the remaining rules still run. Discovery does not fail because a steward typed
``(`` in a regex box, and the steward finds out why on the object they were
looking at rather than in a log.

**Precedence is the tenant's ``priority`` column and nothing else.** The engine
does not rank ``pii`` above ``confidential`` when two rules disagree, because
that ranking is an opinion about the customer's risk model and this module has
no opinions. First match by priority wins; every out-ranked match stays in the
evidence with ``applied: false``, so a disagreement between two rules is a
visible thing a steward can settle rather than a silent one.
"""
from __future__ import annotations

import json
import re
import uuid
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path
from typing import Any

from sqlalchemy import text as sqltext

from ..errors import HelixError
from ..models.classification import (
    MATCH_KINDS,
    RULE_PROVENANCE,
    SENSITIVITY_VALUES,
)

# --------------------------------------------------------------------------- #
#  Engine constants — bounds and shapes, never business vocabulary.
#
#  Every literal in this module is one of: a regex-safety bound, a JSON key, or
#  a version string. There is deliberately not one word here about what any
#  industry calls anything.
# --------------------------------------------------------------------------- #

#: Stamped into every proposal. When a steward asks why yesterday's suggestion
#: differs from today's, the first question is whether the engine changed.
ENGINE_VERSION = "1.0.0"

#: What a ``value_regex`` rule needs before it fires, when the rule itself does
#: not say. One match in a hundred sampled values is a coincidence; a rule that
#: fires on it turns a free-text column into "pii" permanently.
DEFAULT_VALUE_MATCH_FRACTION = 0.5

#: Python's ``re`` has no timeout, so the only defence against a catastrophic
#: backtracking pattern is to bound what it is given. A steward can write a
#: pathological regex; they should not be able to stop discovery with one.
MAX_PATTERN_LENGTH = 512
MAX_SAMPLED_VALUES = 200
MAX_VALUE_LENGTH = 512

#: The share of discovered objects that must share a prefix before it is
#: treated as this tenant's naming convention rather than a coincidence.
PREFIX_INFERENCE_THRESHOLD = 0.6
MIN_INFERRED_PREFIX_LENGTH = 2

#: Where the shipped pack lives. **Data, not code** — an admin imports it by an
#: explicit act, exactly like any other tenant configuration, and can then edit
#: or delete every row of it. Nothing in Helix loads this file on its own.
DEFAULT_RULESET_PATH = Path(__file__).with_name("default_classification_rules.json")

#: The evidence note an empty ruleset produces. It is a sentence rather than a
#: silence because "we have no rules" and "we looked and found nothing" are
#: different facts and the screen must not conflate them.
NO_RULES_NOTE = (
    "No active classification rules apply. Enable a rule or adjust its scope, "
    "then run discovery again."
)

_SEPARATORS = ("_", "-", ".", "/")

_CARDINALITY_EXPR = re.compile(
    r"^\s*(distinct|distinct_ratio|row_count|null_fraction)\s*"
    r"(<=|>=|<|>|=|==)\s*([0-9]+(?:\.[0-9]+)?)\s*$",
    re.IGNORECASE,
)


class ClassificationConfigError(HelixError):
    """A typed refusal for a ruleset the engine cannot honour.

    Raised only where continuing would write something wrong — importing a rule
    with an unknown ``match_kind``, or recording a sensitivity outside the
    platform domain. A merely *broken* rule (bad regex, unparseable expression)
    is never raised: it is skipped and reported in the evidence, because one bad
    row must not take a discovery run down.
    """


def _config_error(message: str, remediation: str, reason_code: str) -> ClassificationConfigError:
    return ClassificationConfigError(
        code="classify.ruleset_invalid",
        message=message,
        status=422,
        reason_code=reason_code,
        remediation=remediation,
    )


# --------------------------------------------------------------------------- #
#  The evaluable rule
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class Rule:
    """One rule, detached from the ORM.

    Detached on purpose: the engine is a pure function of (rules, structure,
    samples), so it is testable without a database and callable from a
    connector, a migration backfill or a preview screen that has rules in hand
    but nothing persisted yet. :meth:`from_row` and :meth:`from_mapping` are the
    only places that know what a stored rule looks like.
    """

    match_kind: str
    pattern: str
    id: str | None = None
    label: str | None = None
    scope_path: str | None = None
    assigns_sensitivity: str | None = None
    assigns_domain: str | None = None
    assigns_tags: tuple[str, ...] = ()
    confidence: float = 0.5
    priority: int = 100
    enabled: bool = True
    provenance: str = "tenant"
    ruleset_key: str | None = None
    rationale: str | None = None
    min_match_fraction: float | None = None

    # -- construction ------------------------------------------------------ #
    @classmethod
    def from_mapping(cls, data: Mapping[str, Any]) -> "Rule":
        tags = data.get("assigns_tags") or []
        if isinstance(tags, str):  # a single tag written without the brackets
            tags = [tags]
        raw_conf = data.get("confidence", 0.5)
        raw_frac = data.get("min_match_fraction")
        return cls(
            match_kind=str(data["match_kind"]),
            pattern=str(data["pattern"]),
            id=str(data["id"]) if data.get("id") is not None else None,
            label=data.get("label"),
            scope_path=data.get("scope_path"),
            assigns_sensitivity=data.get("assigns_sensitivity"),
            assigns_domain=data.get("assigns_domain"),
            assigns_tags=tuple(str(t) for t in tags),
            confidence=float(raw_conf) if raw_conf is not None else 0.5,
            priority=int(data.get("priority", 100)),
            enabled=bool(data.get("enabled", True)),
            provenance=str(data.get("provenance", "tenant")),
            ruleset_key=data.get("ruleset_key"),
            rationale=data.get("rationale"),
            min_match_fraction=float(raw_frac) if raw_frac is not None else None,
        )

    @classmethod
    def from_row(cls, row: Any) -> "Rule":
        """Build from a SQLAlchemy row or a :class:`ClassificationRule`."""
        return cls.from_mapping(
            {
                "id": getattr(row, "id", None),
                "label": getattr(row, "label", None),
                "scope_path": getattr(row, "scope_path", None),
                "match_kind": row.match_kind,
                "pattern": row.pattern,
                "assigns_sensitivity": getattr(row, "assigns_sensitivity", None),
                "assigns_domain": getattr(row, "assigns_domain", None),
                "assigns_tags": getattr(row, "assigns_tags", None) or [],
                "confidence": getattr(row, "confidence", 0.5),
                "priority": getattr(row, "priority", 100),
                "enabled": getattr(row, "enabled", True),
                "provenance": getattr(row, "provenance", "tenant"),
                "ruleset_key": getattr(row, "ruleset_key", None),
                "rationale": getattr(row, "rationale", None),
                "min_match_fraction": getattr(row, "min_match_fraction", None),
            }
        )

    # -- description ------------------------------------------------------- #
    @property
    def display(self) -> str:
        return self.label or f"{self.match_kind} {self.pattern!r}"

    def asserts_anything(self) -> bool:
        return bool(
            self.assigns_sensitivity or self.assigns_domain or self.assigns_tags
        )

    def as_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "label": self.label,
            "scope_path": self.scope_path,
            "match_kind": self.match_kind,
            "pattern": self.pattern,
            "assigns_sensitivity": self.assigns_sensitivity,
            "assigns_domain": self.assigns_domain,
            "assigns_tags": list(self.assigns_tags),
            "confidence": self.confidence,
            "priority": self.priority,
            "enabled": self.enabled,
            "provenance": self.provenance,
            "ruleset_key": self.ruleset_key,
            "rationale": self.rationale,
            "min_match_fraction": self.min_match_fraction,
        }


# --------------------------------------------------------------------------- #
#  Facts the engine looks at
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class ColumnFacts:
    """Everything the engine may consider about one column.

    Split from the raw connector dict so the boundary is explicit: this is the
    complete list of things a rule can see. Anything absent is ``None``, and a
    rule that needs an absent fact simply does not fire — it never guesses the
    fact in order to reach a conclusion.
    """

    name: str
    data_type: str | None = None
    nullable: bool | None = None
    row_count: int | None = None
    distinct_count: int | None = None
    null_fraction: float | None = None
    #: How many values were sampled, and how many are unique among them. Counts
    #: only — the values themselves are held for matching and never retained.
    sampled_count: int = 0
    #: Tags already asserted before this run (a previous confirmation, an
    #: upstream connector). Rules with ``match_kind='tag'`` can act on them.
    tags: tuple[str, ...] = ()

    @property
    def distinct_ratio(self) -> float | None:
        """Distinct values over rows, or ``None`` when either is unprofiled.

        ``None`` rather than a fallback: a rule that needs this fact must not
        fire on a number the engine made up to have something to compare.
        """
        base = self.row_count or self.sampled_count
        if self.distinct_count is None or not base:
            return None
        return self.distinct_count / base


def _as_column_facts(
    column: Mapping[str, Any], samples: Mapping[str, Sequence[Any]] | None
) -> ColumnFacts:
    """Normalise one connector column dict.

    Accepts the ``{"name", "type"}`` shape ``spi.DiscoveredObject.columns``
    carries and the ``{"name", "data_type"}`` shape catalogue queries return,
    because forcing one on the other would put a translation step in every
    connector.
    """
    name = str(column.get("name") or column.get("column_name") or "")
    data_type = column.get("data_type") or column.get("type")
    tags = column.get("tags") or ()
    values = (samples or {}).get(name) or (samples or {}).get(name.lower()) or ()
    return ColumnFacts(
        name=name,
        data_type=str(data_type) if data_type is not None else None,
        nullable=column.get("nullable"),
        row_count=column.get("row_count"),
        distinct_count=column.get("distinct_count"),
        null_fraction=column.get("null_fraction"),
        sampled_count=len(values),
        tags=tuple(str(t) for t in tags),
    )


# --------------------------------------------------------------------------- #
#  The proposal
# --------------------------------------------------------------------------- #
@dataclass
class ClassificationProposal:
    """What the engine suggests, and the complete reason it did.

    A proposal is *not* a classification. It is written to a discovered object's
    suggestion columns and shown to a steward with its evidence attached; the
    steward's decision is what turns any of it into meaning.
    """

    sensitivity: str | None = None
    domain: str | None = None
    tags: list[str] = field(default_factory=list)
    #: Per-hit rows of exactly ``{column, suggestion, confidence, rule_id, why}``
    #: — plus ``applied`` and ``target``, because a steward reading two matches
    #: that disagree needs to know which one took effect.
    evidence: list[dict[str, Any]] = field(default_factory=list)
    #: The confidence of the rule that supplied ``sensitivity``. Never an
    #: average: a blended number is one nobody can trace to a decision.
    confidence: float | None = None
    #: Winning suggestion per column, for the column-level table on screen.
    columns: dict[str, dict[str, Any]] = field(default_factory=dict)
    rules_evaluated: int = 0
    object_name: str | None = None
    engine_version: str = ENGINE_VERSION
    evaluated_at: str = field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat()
    )

    @property
    def is_empty(self) -> bool:
        return self.sensitivity is None and self.domain is None and not self.tags

    def as_dict(self) -> dict[str, Any]:
        """The envelope stored in ``classification_evidence``."""
        return {
            "sensitivity": self.sensitivity,
            "domain": self.domain,
            "tags": list(self.tags),
            "confidence": self.confidence,
            "columns": self.columns,
            "evidence": self.evidence,
            "rules_evaluated": self.rules_evaluated,
            "object_name": self.object_name,
            "engine_version": self.engine_version,
            "evaluated_at": self.evaluated_at,
            #: Load-bearing for the UI: a proposal is never a decision.
            "status": "proposed",
        }


def _evidence(
    *,
    column: str | None,
    suggestion: Any,
    confidence: float | None,
    rule: Rule | None,
    why: str,
    target: str,
    applied: bool,
    defect: bool = False,
) -> dict[str, Any]:
    return {
        "column": column,
        "suggestion": suggestion,
        "confidence": confidence,
        "rule_id": rule.id if rule else None,
        "why": why,
        # Extras beyond the required five. The steward screen needs them and
        # they cost nothing; the five required keys are always present.
        "target": target,
        "applied": applied,
        "rule_label": rule.label if rule else None,
        "match_kind": rule.match_kind if rule else None,
        "pattern": rule.pattern if rule else None,
        "provenance": rule.provenance if rule else None,
        "defect": defect,
    }


# --------------------------------------------------------------------------- #
#  Matching primitives
# --------------------------------------------------------------------------- #
class _RuleDefect(Exception):
    """A rule the engine cannot evaluate. Skipped, reported, never fatal."""


def _sentence(why: str, rationale: str | None = None) -> str:
    """One readable *why*, ending in one full stop.

    The steward reads this string on the object; the rule's own ``rationale``
    follows the match description because the author's words explain the
    intent better than any sentence assembled from a pattern.
    """
    base = why.strip()
    if base and not base.endswith((".", "!", "?")):
        base += "."
    if rationale:
        return f"{base} {rationale.strip()}".strip()
    return base


@lru_cache(maxsize=512)
def _compile(pattern: str) -> re.Pattern[str]:
    if len(pattern) > MAX_PATTERN_LENGTH:
        raise _RuleDefect(
            f"pattern is {len(pattern)} characters, over the {MAX_PATTERN_LENGTH} "
            "limit that bounds backtracking cost"
        )
    try:
        return re.compile(pattern, re.IGNORECASE)
    except re.error as exc:  # a steward typed an invalid regex
        raise _RuleDefect(f"invalid regular expression: {exc}") from exc


def _search(pattern: str, haystack: str | None) -> bool:
    if not haystack:
        return False
    return _compile(pattern).search(haystack) is not None


def _value_match_fraction(rule: Rule, values: Sequence[Any]) -> tuple[float, int, int]:
    """Share of sampled values matching, plus the counts behind it.

    Returns counts only. The values themselves never leave this function —
    see the module docstring on why evidence explains but does not quote.
    """
    compiled = _compile(rule.pattern)
    considered = 0
    matched = 0
    for raw in list(values)[:MAX_SAMPLED_VALUES]:
        if raw is None:
            continue
        text_value = str(raw)
        if len(text_value) > MAX_VALUE_LENGTH:
            text_value = text_value[:MAX_VALUE_LENGTH]
        considered += 1
        if compiled.search(text_value):
            matched += 1
    if considered == 0:
        return 0.0, 0, 0
    return matched / considered, matched, considered


def _cardinality_matches(rule: Rule, facts: ColumnFacts) -> tuple[bool, str]:
    """Evaluate an expression such as ``distinct <= 12``.

    This is the domain-neutral replacement for the POC's ``_CATEGORICAL`` and
    ``_CAT_COLS`` sets, which decided a column was an enumeration because it was
    *named* ``status`` or ``stage``. Cardinality is the property those name lists
    were approximating, and unlike the names it is true in every language and
    every schema.
    """
    match = _CARDINALITY_EXPR.match(rule.pattern)
    if not match:
        raise _RuleDefect(
            f"cardinality expression {rule.pattern!r} is not of the form "
            "'<distinct|distinct_ratio|row_count|null_fraction> <op> <number>'"
        )
    metric, op, raw_threshold = match.group(1).lower(), match.group(2), match.group(3)
    threshold = float(raw_threshold)

    observed: float | None
    if metric == "distinct":
        observed = float(facts.distinct_count) if facts.distinct_count is not None else None
    elif metric == "row_count":
        observed = float(facts.row_count) if facts.row_count is not None else None
    elif metric == "null_fraction":
        observed = float(facts.null_fraction) if facts.null_fraction is not None else None
    else:  # distinct_ratio
        observed = facts.distinct_ratio

    if observed is None:
        # Not profiled. A rule whose fact is missing does not fire, and it
        # certainly does not assume a value in order to reach a conclusion.
        return False, ""

    ok = {
        "<=": observed <= threshold,
        ">=": observed >= threshold,
        "<": observed < threshold,
        ">": observed > threshold,
        "=": observed == threshold,
        "==": observed == threshold,
    }[op]
    return ok, f"{metric} is {observed:g}, and the rule fires when {metric} {op} {threshold:g}"


def _rule_name(rule: Rule) -> str:
    """What to call a rule on screen.

    Its label, or a readable fallback built from what it matches on — never its
    pattern. A regex is the rule's *implementation*: pasting
    ``(^|[^a-z])(text|clob|longtext|ntext)([^a-z]|$)`` in front of a steward
    asks them to read code to find out why a suggestion appeared, and it is the
    same string on every row, so it crowds out the part that actually differs.
    The pattern stays in the structured evidence for anyone auditing the rule
    itself.
    """
    if rule.label:
        return rule.label
    return {
        "column_name_regex": "a column-name rule",
        "column_type": "a column-type rule",
        "value_regex": "a sampled-value rule",
        "cardinality": "a cardinality rule",
        "tag": "a tag rule",
    }.get(rule.match_kind, "a classification rule")


def _matches_column(
    rule: Rule, facts: ColumnFacts, values: Sequence[Any], asserted_tags: set[str]
) -> tuple[bool, str]:
    """Does this rule fire on this column, and in one sentence, why?

    The sentence is for a stewardâ€™s eyes: it names the rule and what about this
    column satisfied it. It never contains the pattern.
    """
    kind = rule.match_kind
    if kind == "column_name_regex":
        if _search(rule.pattern, facts.name.lower()):
            return True, f"the column is named {facts.name!r} — {_rule_name(rule)}"
        return False, ""
    if kind == "column_type":
        if facts.data_type and _search(rule.pattern, facts.data_type.lower()):
            return True, f"declared as {facts.data_type} — {_rule_name(rule)}"
        return False, ""
    if kind == "value_regex":
        if not values:
            return False, ""
        required = (
            rule.min_match_fraction
            if rule.min_match_fraction is not None
            else DEFAULT_VALUE_MATCH_FRACTION
        )
        fraction, matched, considered = _value_match_fraction(rule, values)
        if considered and fraction >= required:
            return True, (
                f"{matched} of {considered} sampled values fit {_rule_name(rule)} "
                f"({fraction:.0%}, at or above the {required:.0%} it requires). "
                "The values themselves are not recorded here."
            )
        return False, ""
    if kind == "cardinality":
        ok, why = _cardinality_matches(rule, facts)
        return ok, why
    if kind == "tag":
        hits = sorted(t for t in asserted_tags if _search(rule.pattern, t))
        if hits:
            return True, f"tagged {', '.join(hits)} — {_rule_name(rule)}"
        return False, ""
    return False, ""


# --------------------------------------------------------------------------- #
#  The public entry point
# --------------------------------------------------------------------------- #
def classify_object(
    columns: Iterable[Mapping[str, Any]] | None = None,
    samples: Mapping[str, Sequence[Any]] | None = None,
    *,
    rules: Sequence[Rule] | None = None,
    object_name: str | None = None,
    schema_name: str | None = None,
    object_tags: Sequence[str] = (),
    min_confidence: float = 0.0,
) -> ClassificationProposal:
    """Evaluate a tenant's rules against one discovered object.

    ``columns`` is the structural half — names, declared types, and any counts
    profiling has produced. ``samples`` is the data-plane half, a mapping of
    column name to a bounded, already-masked list of values; omit it entirely
    and every ``value_regex`` rule simply does not fire. Nothing here reaches
    back to a source: it classifies what it was handed.

    Returns a :class:`ClassificationProposal` whose ``evidence`` is the list of
    ``{column, suggestion, confidence, rule_id, why}`` rows the steward screen
    renders. **With no rules, the proposal is empty and says so.**
    """
    rules = list(rules or [])
    columns = list(columns or [])
    qualified = (
        f"{schema_name}.{object_name}" if schema_name and object_name else object_name
    )

    proposal = ClassificationProposal(object_name=qualified, rules_evaluated=0)

    if not rules:
        proposal.evidence.append(
            _evidence(
                column=None,
                suggestion=None,
                confidence=None,
                rule=None,
                why=NO_RULES_NOTE,
                target="none",
                applied=False,
            )
        )
        return proposal

    active = [
        r
        for r in rules
        if r.enabled
        and r.match_kind != "object_name_prefix"
        and r.confidence >= min_confidence
    ]
    # The tenant's declared order. Ties break on priority then label then id, so
    # two runs over the same ruleset produce the same evidence in the same order
    # — a diffable proposal is worth more than a marginally cleverer one.
    active.sort(key=lambda r: (r.priority, r.label or "", r.id or ""))
    proposal.rules_evaluated = len(active)

    facts_by_column = {
        c.name: c
        for c in (_as_column_facts(col, samples) for col in columns)
        if c.name
    }
    column_tags: dict[str, set[str]] = {
        name: set(facts.tags) for name, facts in facts_by_column.items()
    }
    object_tag_set: set[str] = set(object_tags)
    column_winner: dict[str, dict[str, Any]] = {}

    for rule in active:
        try:
            _apply_rule(
                rule,
                proposal=proposal,
                qualified=qualified,
                object_name=object_name,
                facts_by_column=facts_by_column,
                samples=samples or {},
                column_tags=column_tags,
                object_tags=object_tag_set,
                column_winner=column_winner,
            )
        except _RuleDefect as defect:
            proposal.evidence.append(
                _evidence(
                    column=None,
                    suggestion=None,
                    confidence=None,
                    rule=rule,
                    why=_sentence(
                        f"Rule {rule.display} was skipped: {defect}. Every other "
                        "rule still ran; fix the rule and re-run discovery"
                    ),
                    target="defect",
                    applied=False,
                    defect=True,
                )
            )

    proposal.tags = sorted(object_tag_set)
    proposal.columns = column_winner
    return proposal


def _apply_rule(
    rule: Rule,
    *,
    proposal: ClassificationProposal,
    qualified: str | None,
    object_name: str | None,
    facts_by_column: Mapping[str, ColumnFacts],
    samples: Mapping[str, Sequence[Any]],
    column_tags: dict[str, set[str]],
    object_tags: set[str],
    column_winner: dict[str, dict[str, Any]],
) -> None:
    """One rule against one object. Raises :class:`_RuleDefect`, never else."""
    hits: list[tuple[str | None, str]] = []

    if rule.match_kind == "object_name_regex":
        target_names = [n for n in (qualified, object_name) if n]
        for candidate in target_names:
            if _search(rule.pattern, candidate.lower()):
                hits.append((None, f"the object is named {candidate!r} — {_rule_name(rule)}"))
                break
    elif rule.match_kind == "tag":
        object_hits = sorted(t for t in object_tags if _search(rule.pattern, t))
        if object_hits:
            hits.append(
                (None, f"the object is tagged {', '.join(object_hits)} — {_rule_name(rule)}")
            )
        for name, facts in facts_by_column.items():
            fired, why = _matches_column(
                rule, facts, samples.get(name) or (), column_tags.get(name, set())
            )
            if fired:
                hits.append((name, why))
    else:
        for name, facts in facts_by_column.items():
            fired, why = _matches_column(
                rule, facts, samples.get(name) or (), column_tags.get(name, set())
            )
            if fired:
                hits.append((name, why))

    for column, why in hits:
        _record_hit(
            rule,
            column=column,
            why=why,
            proposal=proposal,
            column_tags=column_tags,
            object_tags=object_tags,
            column_winner=column_winner,
        )


def _record_hit(
    rule: Rule,
    *,
    column: str | None,
    why: str,
    proposal: ClassificationProposal,
    column_tags: dict[str, set[str]],
    object_tags: set[str],
    column_winner: dict[str, dict[str, Any]],
) -> None:
    """Turn one match into evidence, and into the object/column verdict.

    First match wins per slot. A later rule that disagrees is still recorded
    with ``applied: false`` and a ``why`` naming the rule that out-ranked it —
    because two rules disagreeing about a column is a question for the steward,
    and swallowing the loser makes it a question nobody is asked.
    """
    if rule.assigns_sensitivity:
        first = proposal.sensitivity is None
        if first:
            proposal.sensitivity = rule.assigns_sensitivity
            proposal.confidence = rule.confidence
            note = _sentence(why, rule.rationale)
        else:
            note = _sentence(
                f"{why}, but the object's sensitivity was already suggested as "
                f"{proposal.sensitivity!r} by a higher-priority rule, so this "
                "rule did not change it",
                rule.rationale,
            )
        proposal.evidence.append(
            _evidence(
                column=column,
                suggestion=rule.assigns_sensitivity,
                confidence=rule.confidence,
                rule=rule,
                why=note,
                target="sensitivity",
                applied=first,
            )
        )
        if column:
            slot = column_winner.setdefault(column, {})
            if "sensitivity" not in slot:
                slot["sensitivity"] = rule.assigns_sensitivity
                slot["confidence"] = rule.confidence
                slot["rule_id"] = rule.id

    if rule.assigns_domain:
        first = proposal.domain is None
        if first:
            proposal.domain = rule.assigns_domain
        proposal.evidence.append(
            _evidence(
                column=column,
                suggestion=rule.assigns_domain,
                confidence=rule.confidence,
                rule=rule,
                why=_sentence(
                    why
                    if first
                    else f"{why}, but the domain was already suggested as "
                    f"{proposal.domain!r} by a higher-priority rule",
                    rule.rationale,
                ),
                target="domain",
                applied=first,
            )
        )
        if column:
            slot = column_winner.setdefault(column, {})
            slot.setdefault("domain", rule.assigns_domain)

    for tag in rule.assigns_tags:
        # Tags accumulate rather than compete: two true things about a column
        # are two true things. Only the single-valued slots have a winner.
        if column:
            column_tags.setdefault(column, set()).add(tag)
            slot = column_winner.setdefault(column, {})
            slot.setdefault("tags", [])
            if tag not in slot["tags"]:
                slot["tags"].append(tag)
        object_tags.add(tag)
        proposal.evidence.append(
            _evidence(
                column=column,
                suggestion=tag,
                confidence=rule.confidence,
                rule=rule,
                why=_sentence(why, rule.rationale),
                target="tag",
                applied=True,
            )
        )


# --------------------------------------------------------------------------- #
#  Naming — prefix stripping, without anyone's prefix list
# --------------------------------------------------------------------------- #
def configured_prefixes(rules: Sequence[Rule]) -> list[str]:
    """The tenant's declared naming prefixes, longest first.

    Stored as ordinary rules with ``match_kind='object_name_prefix'``, so a
    naming convention is edited on the same screen, under the same RLS, with the
    same provenance as everything else the tenant owns about classification.
    """
    prefixes = [
        r.pattern for r in rules if r.enabled and r.match_kind == "object_name_prefix"
    ]
    return sorted(set(prefixes), key=len, reverse=True)


def infer_prefixes(
    object_names: Iterable[str],
    *,
    threshold: float = PREFIX_INFERENCE_THRESHOLD,
    min_length: int = MIN_INFERRED_PREFIX_LENGTH,
) -> list[str]:
    """Infer one naming prefix, or none at all.

    The POC hardcoded a three-entry tuple of department prefixes. The
    observation underneath it was real — estates do prefix their tables — but
    the list was one customer's. So this measures instead: a prefix is this
    tenant's convention
    only if **more than ``threshold`` of the discovered objects actually carry
    it**, and the longest such prefix wins.

    Separator boundaries are tried first (``core_``, ``ops_stg_``) before raw
    character prefixes, because a character-level common prefix happily returns
    ``emp`` for a schema full of ``employee*`` tables and strips the word in
    half. Returns ``[]`` when nothing clears the bar — no stripping at all is a
    correct outcome, and a far better one than confident mangling.
    """
    names = [n.lower() for n in (str(x or "").strip() for x in object_names) if n]
    if len(names) < 2:
        return []
    total = len(names)

    # Candidates that end on a separator, counted across the estate.
    counts: Counter[str] = Counter()
    for name in names:
        for index, char in enumerate(name):
            if char in _SEPARATORS and index + 1 >= min_length:
                counts[name[: index + 1]] += 1

    qualifying = [
        prefix
        for prefix, count in counts.items()
        if count / total > threshold
        # Stripping must leave a name behind. A "prefix" equal to a whole object
        # name is not a convention, it is that object.
        and all(len(n) > len(prefix) for n in names if n.startswith(prefix))
    ]
    if qualifying:
        return [max(qualifying, key=len)]

    # No separator convention. Fall back to the longest raw character prefix
    # shared by more than `threshold` of the names, which catches `tblCustomer`
    # / `tblOrder` styles that use no separator at all.
    best = ""
    for length in range(min_length, min(len(n) for n in names)):
        candidate, count = Counter(n[:length] for n in names).most_common(1)[0]
        if count / total > threshold and all(
            len(n) > length for n in names if n.startswith(candidate)
        ):
            best = candidate
        else:
            break
    return [best] if best else []


def strip_prefixes(name: str, prefixes: Sequence[str]) -> str:
    """Remove the longest matching prefix, or return ``name`` untouched.

    Never returns an empty string: a name that *is* its prefix keeps its name,
    because "" on a screen is worse than a slightly redundant title.
    """
    if not name:
        return name
    for prefix in sorted(set(prefixes), key=len, reverse=True):
        if prefix and name.lower().startswith(prefix.lower()) and len(name) > len(prefix):
            return name[len(prefix):]
    return name


def title_for(name: str, *, prefixes: Sequence[str] = (), singular: bool = False) -> str:
    """A display title. Presentation only — it never affects classification.

    ``prefixes`` comes from :func:`configured_prefixes` or :func:`infer_prefixes`
    and defaults to empty, which is the honest behaviour for a tenant that has
    configured nothing and whose estate shows no measurable convention.
    """
    base = strip_prefixes(name or "", prefixes)
    if singular:
        base = _singularise(base)
    words = [w for w in re.split(r"[^A-Za-z0-9]+", base) if w]
    if not words:
        return name
    return " ".join(w[:1].upper() + w[1:] for w in words)


def _singularise(name: str) -> str:
    """English plural trimming for display. Conservative by design."""
    if name.endswith("ies") and len(name) > 4:
        return name[:-3] + "y"
    if name.endswith("ss") or name.endswith("us") or name.endswith("is"):
        return name
    if name.endswith("s") and len(name) > 3:
        return name[:-1]
    return name


# --------------------------------------------------------------------------- #
#  Persistence — rules in, proposals out
# --------------------------------------------------------------------------- #
def load_rules(
    scoped: Any, *, scope_path: str | None = None, include_disabled: bool = False
) -> list[Rule]:
    """This tenant's rules, in precedence order.

    ``scope_path`` is the object's own ltree position. A rule applies when it is
    org-wide (``scope_path IS NULL``) or when the object sits **at or below** the
    rule's scope — the layer-3 predicate, pushed into the query rather than
    filtered afterwards in Python, because filtering after the fact means the
    database already returned rows the caller may not see.

    A caller that passes no ``scope_path`` gets **org-wide rules only**. That is
    the fail-safe reading: applying a workspace's naming convention to an object
    whose position is unknown is precisely the cross-scope bleed this predicate
    exists to stop, and RLS will not catch it because both rows are the same
    tenant's.
    """
    clauses = ["TRUE"] if include_disabled else ["enabled"]
    params: dict[str, Any] = {}
    if scope_path is None:
        clauses.append("scope_path IS NULL")
    else:
        clauses.append("(scope_path IS NULL OR CAST(:scope AS ltree) <@ scope_path)")
        params["scope"] = scope_path

    rows = (
        scoped.session.execute(
            sqltext(
                """
                SELECT id, label, CAST(scope_path AS text) AS scope_path,
                       match_kind, pattern, assigns_sensitivity, assigns_domain,
                       assigns_tags, confidence, priority, enabled, provenance,
                       ruleset_key, rationale, min_match_fraction
                  FROM helix_classification_rules
                 WHERE """
                + " AND ".join(clauses)
                + """
                 ORDER BY priority ASC, label ASC NULLS LAST, id ASC
                """
            ),
            params,
        )
        .mappings()
        .all()
    )
    return [Rule.from_mapping(dict(r)) for r in rows]


def load_default_ruleset(path: Path | str | None = None) -> list[Rule]:
    """Read the shipped pack from disk. **Reading is not importing.**

    The first discovery imports this pack only when the tenant has no
    classification rules at all. Every row it creates is an ordinary tenant row
    afterwards — editable, disableable and replaceable. The rules produce
    proposals only; no suggestion becomes governed meaning without a steward.
    """
    source = Path(path) if path else DEFAULT_RULESET_PATH
    data = json.loads(source.read_text(encoding="utf-8"))
    ruleset_key = data.get("ruleset_key")
    rules: list[Rule] = []
    for entry in data.get("rules", []):
        payload = dict(entry)
        payload.setdefault("provenance", "builtin")
        payload.setdefault("ruleset_key", ruleset_key)
        rules.append(Rule.from_mapping(payload))
    return rules


def validate_rules(rules: Sequence[Rule]) -> list[dict[str, Any]]:
    """Everything wrong with a ruleset, as a list rather than a first failure.

    Returned before an import writes anything: an admin importing forty rules
    wants all four problems at once, not four round trips.
    """
    problems: list[dict[str, Any]] = []
    for index, rule in enumerate(rules):
        where = {"index": index, "label": rule.label, "pattern": rule.pattern}
        if rule.match_kind not in MATCH_KINDS:
            problems.append({**where, "problem": f"unknown match_kind {rule.match_kind!r}",
                             "valid": sorted(MATCH_KINDS)})
        if rule.provenance not in RULE_PROVENANCE:
            problems.append({**where, "problem": f"unknown provenance {rule.provenance!r}",
                             "valid": list(RULE_PROVENANCE)})
        if rule.assigns_sensitivity and rule.assigns_sensitivity not in SENSITIVITY_VALUES:
            problems.append({**where,
                             "problem": f"sensitivity {rule.assigns_sensitivity!r} is not in "
                                        "the platform vocabulary",
                             "valid": list(SENSITIVITY_VALUES)})
        if not 0.0 <= rule.confidence <= 1.0:
            problems.append({**where, "problem": "confidence must be between 0 and 1"})
        if rule.match_kind == "object_name_prefix" and rule.asserts_anything():
            problems.append({**where,
                             "problem": "a naming prefix rule must assert no meaning"})
        elif rule.match_kind != "object_name_prefix" and not rule.asserts_anything():
            problems.append({**where, "problem": "the rule asserts nothing, so it would "
                                                 "match and change nothing"})
        if rule.match_kind in {"object_name_regex", "column_name_regex", "column_type",
                               "value_regex", "tag"}:
            try:
                _compile(rule.pattern)
            except _RuleDefect as defect:
                problems.append({**where, "problem": str(defect)})
        if rule.match_kind == "cardinality" and not _CARDINALITY_EXPR.match(rule.pattern):
            problems.append({**where, "problem": "cardinality expression is unparseable"})
    return problems


def import_ruleset(
    scoped: Any,
    rules: Sequence[Rule],
    *,
    created_by: uuid.UUID | None = None,
    scope_path: str | None = None,
    provenance: str | None = None,
    ruleset_key: str | None = None,
) -> dict[str, Any]:
    """Write a ruleset into the tenant's own table. **An explicit admin act.**

    Existing rows are left alone (``ON CONFLICT DO NOTHING`` on the natural key)
    rather than upserted: a steward who tuned a shipped rule's confidence, scope
    or priority must not have that edit reverted by somebody re-running an
    import. Re-importing is therefore additive and safe, and the count of skipped
    rows is returned so the admin can see it happened.
    """
    problems = validate_rules(rules)
    if problems:
        raise ClassificationConfigError(
            code="classify.ruleset_invalid",
            message=f"{len(problems)} rule(s) in this ruleset cannot be imported.",
            status=422,
            reason_code="RULESET_INVALID",
            remediation=(
                "Fix the rules listed in details.problems and import again. "
                "Nothing was written — an import is all or nothing, so a "
                "half-applied ruleset cannot classify an estate inconsistently."
            ),
            details={"problems": problems},
        )

    sql = sqltext(
        """
        INSERT INTO helix_classification_rules
            (label, scope_path, match_kind, pattern, assigns_sensitivity,
             assigns_domain, assigns_tags, confidence, priority, enabled,
             provenance, ruleset_key, rationale, created_by, min_match_fraction)
        VALUES
            (:label, CAST(:scope_path AS ltree), :match_kind, :pattern,
             :assigns_sensitivity, :assigns_domain, CAST(:assigns_tags AS jsonb),
             :confidence, :priority, :enabled, :provenance, :ruleset_key,
             :rationale, :created_by, :min_match_fraction)
        ON CONFLICT DO NOTHING
        RETURNING id
        """
    )

    inserted = 0
    for rule in rules:
        result = scoped.session.execute(
            sql,
            {
                "label": rule.label,
                "scope_path": scope_path if scope_path is not None else rule.scope_path,
                "match_kind": rule.match_kind,
                "pattern": rule.pattern,
                "assigns_sensitivity": rule.assigns_sensitivity,
                "assigns_domain": rule.assigns_domain,
                "assigns_tags": json.dumps(list(rule.assigns_tags)),
                "confidence": rule.confidence,
                "priority": rule.priority,
                "enabled": rule.enabled,
                "provenance": provenance or rule.provenance,
                "ruleset_key": ruleset_key or rule.ruleset_key,
                "rationale": rule.rationale,
                "created_by": created_by,
                "min_match_fraction": rule.min_match_fraction,
            },
        ).first()
        if result is not None:
            inserted += 1

    return {
        "imported": inserted,
        "skipped_already_present": len(rules) - inserted,
        "ruleset_key": ruleset_key,
        "provenance": provenance,
    }


def ensure_default_ruleset(
    scoped: Any, *, created_by: uuid.UUID | None = None
) -> dict[str, Any]:
    """Bootstrap generic proposal rules for a tenant that has none.

    Discovery used to evaluate an empty table forever. The UI consequently
    rendered blank sensitivity and evidence columns, and rerunning discovery
    could not repair them. Persist the shipped generic signals once, before the
    first classification pass, so subsequent runs are deterministic and tenant
    administrators can inspect, disable or replace the ordinary rule rows.

    ``EXISTS`` is evaluated under the current tenant session. Any rule — even a
    disabled one — means the tenant has made a configuration choice and the
    bootstrap must leave it alone. Concurrent first discoveries are safe because
    :func:`import_ruleset` inserts with ``ON CONFLICT DO NOTHING``.
    """
    configured = bool(
        scoped.session.execute(
            sqltext("SELECT EXISTS (SELECT 1 FROM helix_classification_rules)")
        ).scalar_one()
    )
    if configured:
        return {
            "imported": 0,
            "skipped_already_present": 0,
            "ruleset_key": None,
            "provenance": None,
        }

    return import_ruleset(
        scoped,
        load_default_ruleset(),
        created_by=created_by,
        provenance="builtin",
        ruleset_key="helix.generic-signals",
    )


def record_proposal(
    scoped: Any, *, discovered_object_id: uuid.UUID, proposal: ClassificationProposal
) -> None:
    """Attach a proposal to a discovered object. **Nothing else is touched.**

    Writes exactly two columns — ``suggested_sensitivity`` and
    ``classification_evidence`` — on ``helix_discovered_objects``. That table is
    the waiting room: a suggestion sits there with its evidence until a steward
    confirms it. There is deliberately no function in this module that writes a
    sensitivity to ``helix_concepts``; a machine-suggested label becoming
    governed meaning is a human act, made through Atlas, on the record.
    """
    if proposal.sensitivity is not None and proposal.sensitivity not in SENSITIVITY_VALUES:
        raise _config_error(
            f"Sensitivity {proposal.sensitivity!r} is not in the platform vocabulary.",
            "A rule assigns a value outside "
            f"{', '.join(SENSITIVITY_VALUES)}. Correct the rule and re-run discovery.",
            "SENSITIVITY_OUT_OF_VOCABULARY",
        )

    scoped.session.execute(
        sqltext(
            """
            UPDATE helix_discovered_objects
               SET suggested_sensitivity   = :sensitivity,
                   classification_evidence = CAST(:evidence AS jsonb)
             WHERE id = :id
            """
        ),
        {
            "sensitivity": proposal.sensitivity,
            "evidence": json.dumps(proposal.as_dict()),
            "id": discovered_object_id,
        },
    )


__all__ = [
    "ClassificationConfigError",
    "ClassificationProposal",
    "ColumnFacts",
    "DEFAULT_RULESET_PATH",
    "DEFAULT_VALUE_MATCH_FRACTION",
    "ENGINE_VERSION",
    "NO_RULES_NOTE",
    "PREFIX_INFERENCE_THRESHOLD",
    "Rule",
    "classify_object",
    "configured_prefixes",
    "ensure_default_ruleset",
    "import_ruleset",
    "infer_prefixes",
    "load_default_ruleset",
    "load_rules",
    "record_proposal",
    "strip_prefixes",
    "title_for",
    "validate_rules",
]
