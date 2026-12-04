"""Which concepts a question is about — resolved BEFORE anything is fetched.

This is the "which entities are involved?" step, and where it sits matters more
than how clever it is.

**It runs before retrieval, not after.** Retrieval is the thing that reads
passages and plans SQL; a check that ran on its output would be deciding whether
to disclose a value the process had already read. So this resolves subjects from
the QUESTION ALONE — concept titles and aliases, no content — and the answer
gates whether retrieval happens at all.

**Lexical, and deliberately not a model call.** Two reasons. It sits on the
latency path of every governed answer, and — the load-bearing one — a
probabilistic subject resolver makes the whole control probabilistic: a policy
about Compensation stops applying whenever the resolver has an off day, and the
failure is silent and looks like permission. Longest-match-first over the
product's own vocabulary is boring, checkable, and always the same.

**It over-matches on purpose.** A false positive costs a policy being consulted
that need not have been — visible in `considered`, and harmless. A false
negative is a policy that silently did not apply. Those are not symmetrical, so
the tie is broken towards matching.
"""
from __future__ import annotations

import re
import uuid
from typing import Any

from sqlalchemy import text as sqltext

#: Words too common to carry meaning on their own. Kept short deliberately: a
#: long stop-list starts removing the words a house vocabulary is made of
#: ("leave", "grade", "review" are all real concepts here).
_NOISE = frozenset({
    "the", "a", "an", "of", "for", "and", "or", "is", "are", "was", "were",
    "in", "on", "at", "to", "from", "by", "with", "what", "which", "who",
    "whom", "can", "could", "may", "might", "should", "would", "do", "does",
    "did", "i", "me", "my", "we", "our", "you", "your", "it", "this", "that",
    "know", "show", "tell", "give", "get", "see", "view", "read", "about",
})

_WORD = re.compile(r"[A-Za-z][A-Za-z0-9_-]*")


def _terms(text: str) -> list[str]:
    return [w.lower() for w in _WORD.findall(str(text or ""))]


def vocabulary(scoped, *, lake_id: uuid.UUID,
               product_id: uuid.UUID | None) -> list[tuple[str, uuid.UUID]]:
    """Every name this product answers to, longest first.

    Longest first is what makes `pay grade` beat `grade`. Sorting by length
    rather than scoring means the same question always resolves the same way,
    which is the property a control needs and a ranker cannot promise.
    """
    rows = scoped.session.execute(
        sqltext(
            """
            SELECT c.id, c.title, c.frontmatter
              FROM helix_concepts c
             WHERE c.lake_id = :lake
               AND (c.product_id IS NULL OR c.product_id = :pid)
               AND c.recorded_to IS NULL
               AND c.lifecycle <> 'retired'
            """
        ),
        {"lake": lake_id, "pid": product_id},
    ).mappings().all()

    names: list[tuple[str, uuid.UUID]] = []
    for r in rows:
        title = str(r["title"] or "").strip().lower()
        if title and title not in _NOISE:
            names.append((title, r["id"]))
        # Aliases are the whole point of the Terminology agent: a question
        # phrased in house language — "HRBP", "comp" — has to reach the same
        # concept a policy was bound to, or the policy quietly does not apply.
        for alias in (r["frontmatter"] or {}).get("aliases") or []:
            key = str(alias).strip().lower()
            if key and key not in _NOISE:
                names.append((key, r["id"]))

    names.sort(key=lambda n: len(n[0]), reverse=True)
    return names


def resolve(scoped, *, question: str, lake_id: uuid.UUID,
            product_id: uuid.UUID | None) -> dict[str, Any]:
    """Concepts this question touches, from the question alone.

    Returns ids AND the matched surface forms, because a refusal that cannot say
    WHICH word made a policy apply is one nobody can argue with — and the first
    thing a person asks about an unexpected denial is "why did that rule fire?"
    """
    haystack = " " + " ".join(_terms(question)) + " "
    hits: dict[str, str] = {}
    for name, concept_id in vocabulary(scoped, lake_id=lake_id, product_id=product_id):
        # Whole-name match on a token boundary. Substring matching would let
        # `grade` inside `upgraded` fire a pay-grade policy.
        if f" {name} " in haystack:
            hits.setdefault(str(concept_id), name)
    return {"concept_ids": set(hits), "matched": hits}
