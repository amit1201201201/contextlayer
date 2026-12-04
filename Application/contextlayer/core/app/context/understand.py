"""What the question is asking, and about whom.

The steps a lexical matcher cannot do: intent, the PERSON a question names, and
the attribute being asked for. A model is genuinely good at these and a keyword
scan is genuinely bad at them — "Can I know Ritesh Jain's salary?" contains a
person the data knows and an attribute the model calls `Pay Grade`, and matching
on titles finds neither.

So a model reads the question. What matters is what its answer is ALLOWED TO DO.

THE ONE RULE
------------
    The model may only ever ADD to what gets checked. It can never remove.

Subjects are the UNION of the lexical matcher's and the model's, and the
deterministic policy engine then decides. That makes the failure modes
asymmetric on purpose:

  * model invents a subject  -> a policy is consulted that need not have been.
    It appears in `considered`, a person can argue with it, and the worst case
    is an answer refused that could have been given. Visible and arguable.

  * model misses a subject   -> the lexical matcher still catches what it can,
    because its findings were never replaced.

The unsafe design is the mirror of this: letting the model NARROW the subject
set, where a miss silently removes a control and looks exactly like permission.
That is the version this module refuses to be.

NAMES IN, IDS OUT — AND NEVER THE OTHER WAY
-------------------------------------------
The model returns NAMES: "Ritesh Jain", "salary", "Compensation". Every one is
resolved against real rows by the deterministic layer below. It never returns a
concept id, and it is never asked what grade somebody holds — a model that can
say "chairperson" is a model that can grant itself a chairperson's access. The
person's grade is read from the people data, the same way the asker's is.
"""
from __future__ import annotations

import logging
import re
import uuid
from dataclasses import dataclass, field
from typing import Any, Callable

from sqlalchemy import text as sqltext

log = logging.getLogger(__name__)

#: Intents this product can act on. Closed, because the resolver dispatches on
#: it — an unrecognised intent must degrade to `read`, the most restrictive
#: reading, rather than to "no intent" which no policy would match.
INTENTS: tuple[str, ...] = ("read", "aggregate", "compare", "explain", "act")


@dataclass
class Understanding:
    """What a model made of the question, before anything is resolved."""

    intent: str = "read"
    #: Business terms the question is about, in the question's own words.
    subjects: list[str] = field(default_factory=list)
    #: The bridge from those words to what this product actually calls them —
    #: "salary" -> `Pay Grade`, `Payslip`. The step a lexical matcher cannot
    #: take, and the main reason a model is worth having on this path. Every
    #: one is verified against a real concept before it can affect anything.
    known_terms: list[str] = field(default_factory=list)
    #: Named people. Resolved against the people data, never trusted as roles.
    people: list[str] = field(default_factory=list)
    #: The attribute at stake — "salary", "date of birth". What a policy that
    #: is attribute-scoped compares against.
    attribute: str | None = None
    #: True when the asker is asking about THEMSELVES, which several policies
    #: turn on ("you may see your own compensation").
    about_self: bool = False
    degraded: str | None = None


_PROMPT = """Read this question and say what it is asking for. STRICT JSON only.

{{"intent": "read|aggregate|compare|explain|act",
  "subjects": ["<business thing the question is about, in the question's words>"],
  "known_terms": ["<term from the VOCABULARY below that this question concerns>"],
  "people": ["<person named in the question>"],
  "attribute": "<the specific attribute asked for, or null>",
  "about_self": true|false}}

RULES.
- `subjects` are the question's OWN words — "salary", "headcount".
- `known_terms` is the bridge, and it is the most useful thing you produce.
  A question about "salary" concerns `Pay Grade` and `Payslip` in this product;
  a question about "leave" concerns `Absence Record`. Copy terms EXACTLY from
  the vocabulary, and include every one the question plausibly touches — being
  generous here is safe, because each is verified against the real model before
  anything is decided, and a term that does not exist simply resolves to
  nothing.
- `people` are only actual named individuals. Never a role, never a team.
- `about_self` is true when the asker asks about their own record ("my salary").
- Return empty lists rather than inventing. An empty answer is a correct answer.

VOCABULARY THIS PRODUCT KNOWS — `known_terms` must come from here:
{vocabulary}

QUESTION
--------
{question}
"""


def understand(complete: Callable[[str], Any], question: str, *,
               vocabulary: list[str] | None = None) -> Understanding:
    """Read the question. Never raises — a failure degrades to lexical only."""
    terms = ", ".join(sorted(set(vocabulary or []))[:120]) or "(none)"
    try:
        raw = complete(_PROMPT.format(question=question[:2000], vocabulary=terms))
    except Exception as exc:  # noqa: BLE001
        # NAMED AND CARRIED. A model outage must not silently become "this
        # question is about nothing", which would stop every subject-scoped
        # policy from firing. The caller still has the lexical matcher, and the
        # resolution records that the model half did not run.
        log.warning("understand: model call failed: %s", exc)
        return Understanding(degraded=f"{type(exc).__name__} while reading the question")

    # Shared extractor -- see `model/jsonish`. A reasoning model's working
    # contains braces, and the old span ran from a brace in its prose to the
    # end of the real object.
    from ..model.jsonish import parse_object  # noqa: PLC0415

    parsed = parse_object(raw)
    if parsed is None:
        return Understanding(degraded="The model's reading was not valid JSON.")

    intent = str(parsed.get("intent") or "read").strip().lower()
    return Understanding(
        intent=intent if intent in INTENTS else "read",
        subjects=[str(x).strip() for x in (parsed.get("subjects") or []) if str(x).strip()][:12],
        known_terms=[str(x).strip() for x in (parsed.get("known_terms") or [])
                     if str(x).strip()][:12],
        people=[str(x).strip() for x in (parsed.get("people") or []) if str(x).strip()][:6],
        attribute=(str(parsed["attribute"]).strip()
                   if parsed.get("attribute") else None),
        about_self=bool(parsed.get("about_self")),
    )


# --------------------------------------------------------------------------- #
#  Resolving what the model proposed — deterministically
# --------------------------------------------------------------------------- #
_WORD = re.compile(r"[A-Za-z][A-Za-z0-9_-]*")


def match_subjects(scoped, proposed: list[str], *, lake_id: uuid.UUID,
                   product_id: uuid.UUID | None) -> dict[str, str]:
    """Proposed terms -> real concept ids. The model never supplies an id.

    Matched the same way the lexical path matches — title or alias, whole name
    — so a term the model invented resolves to nothing rather than to whatever
    is closest. "Approximately right" is the wrong target when the result
    decides which access policy is consulted.
    """
    from .subjects import vocabulary as _vocab

    if not proposed:
        return {}
    names = _vocab(scoped, lake_id=lake_id, product_id=product_id)
    hits: dict[str, str] = {}
    for term in proposed:
        needle = " ".join(_WORD.findall(term.lower()))
        if not needle:
            continue
        for name, concept_id in names:          # longest first
            if needle == name or f" {name} " in f" {needle} ":
                hits.setdefault(str(concept_id), name)
                break
    return hits


def resolve_people(scoped, names: list[str], *, product_id: uuid.UUID | None,
                   lake_id: uuid.UUID) -> list[dict[str, Any]]:
    """Named people -> their row in the people data, with their real grade.

    THE MODEL NAMES THEM; THE DATA GRADES THEM. Asking a model what grade
    somebody holds is asking it to decide an access question, and it would
    answer confidently from the question's own phrasing. Reuses the product's
    `identity_binding`, so "who is Ritesh Jain" is answered by exactly the
    machinery that answers "who is asking" — one lookup, one source, one truth.
    """
    if not names or not product_id:
        return []
    from . import identity

    binding = identity.binding_for(scoped, product_id)
    if not binding:
        return []

    step = (binding.get("steps") or [{}])[0]
    concept = str(step.get("concept") or "").strip()
    if not concept:
        return []
    conn = identity._connection_for(scoped, lake_id=lake_id,
                                    product_id=product_id, concept=concept)
    if conn is None:
        return []

    from ..connect import get_connector, vault

    cfg = dict(conn["config"] or {})
    if conn["credential_ref"]:
        cfg.update(vault.get(scoped, conn["credential_ref"]))

    #: Name lookup, not email. Deliberately EXACT on a case-folded full name:
    #: a fuzzy match on people is how a policy about one person starts applying
    #: to a different one with a similar name.
    statement = (
        "SELECT e.employee_no, e.full_name, e.work_email, ja.grade "
        "  FROM public.employees e "
        "  LEFT JOIN public.job_assignments ja ON ja.employee_no = e.employee_no "
        " WHERE lower(e.full_name) = lower(:name) "
        " LIMIT 2"
    )

    out: list[dict[str, Any]] = []
    connector = get_connector(str(conn["connector_kind"]))
    for name in names:
        try:
            rows = connector.fetch_rows(cfg, statement, limit=2,
                                        params={"name": name}) or []
        except Exception as exc:  # noqa: BLE001
            log.info("understand: person lookup failed for %r: %s", name, exc)
            continue
        if len(rows) != 1:
            # Nobody, or more than one. Either way the product cannot say who
            # was meant, and picking one would decide an access question by row
            # order. Reported as unresolved rather than guessed.
            out.append({"name": name, "resolved": False,
                        "why": "no single person of that name"})
            continue
        row = rows[0]
        out.append({
            "name": name, "resolved": True,
            "employee_id": row.get("employee_no"),
            "email": row.get("work_email"),
            "grade": row.get("grade"),
        })
    return out


def grade_label(scoped, grade: str | None, *, product_id: uuid.UUID | None,
                lake_id: uuid.UUID) -> str:
    """'G8' -> 'director', through the same lookup the identity walk uses."""
    if not grade or not product_id:
        return ""
    from . import identity

    binding = identity.binding_for(scoped, product_id)
    steps = (binding or {}).get("steps") or []
    if len(steps) < 2:
        return ""
    step = steps[1]
    conn = identity._connection_for(
        scoped, lake_id=lake_id, product_id=product_id,
        concept=str(step.get("concept") or ""),
    )
    if conn is None:
        return ""
    from ..connect import get_connector, vault

    cfg = dict(conn["config"] or {})
    if conn["credential_ref"]:
        cfg.update(vault.get(scoped, conn["credential_ref"]))
    try:
        rows = get_connector(str(conn["connector_kind"])).fetch_rows(
            cfg, str(step.get("sql") or ""), limit=2, params={"grade": grade},
        ) or []
    except Exception as exc:  # noqa: BLE001
        log.info("understand: grade label lookup failed for %r: %s", grade, exc)
        return ""
    return str(rows[0].get("role") or "").strip().lower() if len(rows) == 1 else ""
