"""Detecting associative classes — from schema shape, in any domain.

A relationship that carries its own attributes deserves to be an **entity**, not
an edge. Where two things are linked over a period, under terms, with a status,
the link itself has a life: modelling it as an edge throws away the dates and
the terms, and those are usually what the questions are about.

**Nothing here names a domain, and that is enforced by a test.** The detection is
structural: a table whose non-key columns are all foreign keys is a join; a join
that ALSO carries attributes of its own is an associative class. That test reads
the same for every industry, which is the only reason it belongs in a product
rather than in a customer's configuration.

Semantica models the same idea as a *builder* — `AssociativeClass(name, connects,
properties, temporal)` — whose class names are arguments. This is the other half:
noticing, from a real schema, that one is warranted.

**Proposals only.** A detection is a suggestion the ontology engine may act on
and a steward approves. Nothing here writes a concept.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

#: Column-name suffixes that signal a key rather than an attribute. Structural,
#: not semantic — these are naming conventions of relational schemas, not of any
#: industry.
_KEY_SUFFIXES = ("_id", "_no", "_code", "_key", "_ref", "_uuid", "_fk")

#: Attribute roles that make a join table worth promoting. A join carrying only
#: keys is an edge; one carrying WHEN it held, or in what state, is a thing with
#: a life of its own.
_TEMPORAL_HINTS = ("date", "time", "from", "to", "start", "end", "since",
                   "until", "valid", "effective", "expiry", "expires")
_STATUS_HINTS = ("status", "state", "type", "kind", "reason", "category",
                 "level", "grade", "rank", "class")


@dataclass
class AssociativeCandidate:
    """One table that looks like a relationship with attributes of its own."""

    table: str
    #: The tables it connects, from its declared foreign keys.
    connects: list[str] = field(default_factory=list)
    #: Non-key columns that make it more than a join.
    attributes: list[str] = field(default_factory=list)
    #: Does it carry validity in time? A temporal association is the strongest
    #: case for promotion: an edge cannot answer "as at March".
    temporal: bool = False
    confidence: float = 0.0
    why: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {
            "table": self.table, "connects": self.connects,
            "attributes": self.attributes, "temporal": self.temporal,
            "confidence": round(self.confidence, 2), "why": self.why,
        }


def _is_keylike(name: str) -> bool:
    n = (name or "").lower()
    return n.endswith(_KEY_SUFFIXES) or n in {"id", "uuid", "key"}


def _hints(name: str, hints: tuple[str, ...]) -> bool:
    n = (name or "").lower()
    return any(h in n for h in hints)


def detect(tables: list[Any], *, min_links: int = 2) -> list[AssociativeCandidate]:
    """Find tables that are relationships carrying their own attributes.

    Takes the profile's `Table` objects — `name`, `columns`, `foreign_keys` — so
    it runs on whatever the estate actually contains and needs no configuration.

    Three signals, and the third is what separates an associative class from a
    plain join table:

    1. it links **two or more** other tables (declared foreign keys, or
       key-shaped columns when a source declares none — many do not);
    2. it carries non-key columns of its own;
    3. at least one of those describes **when** the association held or **what
       kind** it was.

    A table with (1) and no (2) is an edge, and saying so is as useful as the
    positive case: promoting every join table would double the entity count with
    concepts nobody asked for.

    **WHAT THIS CANNOT DO, stated because the alternative is a heuristic that
    quietly guesses.** It cannot separate an associative class from an entity
    that merely references other entities. Measured on a real estate, the two
    were structurally almost identical: both linked two tables, both carried
    temporal and status columns, both had descriptive attributes. The only
    difference was what the column names MEANT — one set described the link,
    the other described a thing — and that is not visible in the shape.

    An earlier version scored the ratio of "relational" to "descriptive"
    attributes to break the tie. It demoted a genuine associative class and left
    an obvious entity at maximum confidence: a heuristic tuned until it fits one
    dataset, which is worse than one that admits its limit.

    So confidence is capped below certainty and these are offered to the
    proposing pass as a PRIOR. The model reads the column names; this reads the
    shape. The one that can tell a person from an assignment should decide.
    """
    out: list[AssociativeCandidate] = []

    for t in tables:
        cols = [getattr(c, "name", "") for c in (getattr(t, "columns", None) or [])]
        if not cols:
            continue

        name = getattr(t, "name", "?")
        fks = getattr(t, "foreign_keys", None) or []
        # SELF-REFERENCES ARE NOT LINKS.
        #
        # A parent column pointing back at the same table is a hierarchy, not a
        # junction. Counted as a link it inflates every self-referencing entity
        # to two, and on a real estate that promoted an ordinary entity — one
        # with a parent column — into a relationship between the two things its
        # rows merely belong to.
        linked = [
            str(fk.get("table")) for fk in fks
            if fk.get("table") and str(fk.get("table")).lower() != name.lower()
        ]

        # A source that declares no foreign keys is common — the constraint
        # exists in the application rather than the database. Key-shaped column
        # names are the fallback signal, and they are named as a weaker one
        # rather than treated as equivalent.
        inferred = False
        if len(linked) < min_links:
            # Key-shaped columns naming THIS table are self-references too, in
            # the form a source without declared FKs expresses them. Counting
            # `thing_id` and `parent_thing_id` as two links makes every
            # self-referencing entity look like a junction — the same defect as
            # the declared-FK case, one level down.
            stem = name.lower().rstrip("s")
            keyish = [
                c for c in cols
                if _is_keylike(c) and stem not in c.lower()
            ]
            if len(keyish) >= min_links:
                linked = list(keyish)
                inferred = True

        if len(linked) < min_links:
            continue

        attributes = [c for c in cols if not _is_keylike(c)]
        if not attributes:
            # A pure join. Correctly an edge, and saying so matters: promoting
            # it would add a concept with nothing to say.
            continue

        temporal = any(_hints(c, _TEMPORAL_HINTS) for c in attributes)
        descriptive = any(_hints(c, _STATUS_HINTS) for c in attributes)
        if not (temporal or descriptive):
            # Attributes that are neither temporal nor descriptive are usually
            # measures — a fact table, not an associative class. Promoting one
            # would model a metric as an entity.
            continue

        # Confidence, from the evidence rather than a fixed number. Declared
        # foreign keys outrank inferred ones, and validity in time is the
        # strongest single signal because an edge genuinely cannot carry it.
        confidence = 0.5
        if not inferred:
            confidence += 0.2
        if temporal:
            confidence += 0.2
        if descriptive:
            confidence += 0.1

        reasons = [f"links {len(linked)} table(s)"]
        if inferred:
            reasons.append("inferred from key-shaped columns — no declared FKs")
        if temporal:
            reasons.append("carries validity in time, which an edge cannot")
        if descriptive:
            reasons.append("carries its own status or type")

        out.append(AssociativeCandidate(
            table=name,
            connects=sorted(set(linked)),
            attributes=attributes[:12],
            temporal=temporal,
            confidence=min(confidence, 0.7),
            why="; ".join(reasons),
        ))

    out.sort(key=lambda c: -c.confidence)
    return out


def as_prompt(candidates: list[AssociativeCandidate], limit: int = 8) -> str:
    """The detections as guidance for the proposing pass.

    Offered as a PRIOR, never as an instruction. The model may still decide a
    candidate is a plain join — it can read the column names and this cannot —
    and overriding that with a structural heuristic would be the heuristic
    outranking the evidence.
    """
    if not candidates:
        return ""
    lines = [
        "These tables look like relationships that carry their own attributes. "
        "Consider modelling each as an entity in its own right rather than as a "
        "relationship, so its attributes and its validity in time survive:"
    ]
    for c in candidates[:limit]:
        lines.append(
            f"- {c.table}: connects {', '.join(c.connects[:4])}; "
            f"carries {', '.join(c.attributes[:4])} ({c.why})"
        )
    return "\n".join(lines)
