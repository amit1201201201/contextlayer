"""Structured extraction from a brief.

The Autopilot's job here is to turn *"'associate' and 'colleague' mean employee;
attrition excludes interns; anything about compensation is confidential"* into
four typed structures a compile can steer by.

**The raw prose is always retained verbatim.** Extraction is lossy by nature, so
a mis-extraction must remain recoverable by a human reading what was actually
said — which is why ``intent_summary`` keeps the sentence and this returns
*additions*, never a replacement.

Deterministic patterns run first and an LLM fills the gaps. That order matters:
a pattern that fires is reproducible and explainable, and every directive it
catches is one the model cannot silently reinterpret.
"""
from __future__ import annotations

import re
from typing import Any

#: "'associate' and 'colleague' mean employee"
_SYNONYM_PATTERNS = [
    re.compile(
        r"[\"'“]?(?P<terms>[\w\s,'\"“”]+?)[\"'”]?\s+(?:mean|means|is a synonym for|"
        r"are synonyms for|is the same as)\s+(?P<canonical>[\w\s]+?)(?:\s+here)?[.;]",
        re.IGNORECASE,
    ),
]

#: "attrition excludes interns"
_EXCLUSION_PATTERNS = [
    re.compile(
        r"(?P<subject>[\w\s]+?)\s+(?:excludes?|must exclude|should exclude|"
        r"does not include)\s+(?P<excluded>[\w\s,]+?)[.;]",
        re.IGNORECASE,
    ),
    # The imperative forms. People writing a brief address the platform
    # directly far more often than they write a declarative definition, and a
    # pattern set that only understood "X excludes Y" silently dropped every
    # "don't include Y" — which reads to the user as the Autopilot ignoring
    # them.
    re.compile(
        r"(?:do not|don't|never)\s+(?:include|use|read|touch)\s+"
        r"(?P<excluded>[\w\s,'-]+?)[.;\n]",
        re.IGNORECASE,
    ),
    re.compile(
        r"(?:leave|keep)\s+(?:out\s+)?(?P<excluded>[\w\s,'-]+?)\s+"
        r"(?:out(?:\s+of\s+(?:this|it|scope))?|aside)\b[\w\s]*[.;\n]",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:exclude|omit|ignore)\s+(?P<excluded>[\w\s,'-]+?)[.;\n]",
        re.IGNORECASE,
    ),
]

#: "anything about compensation is confidential"
_SENSITIVITY_PATTERNS = [
    re.compile(
        r"(?:anything about|everything about|all|any)\s+(?P<subject>[\w\s]+?)\s+"
        r"(?:is|are|should be|must be)\s+(?P<level>confidential|pii|internal|public|"
        r"restricted|sensitive)",
        re.IGNORECASE,
    ),
    re.compile(
        r"(?:flag|tag|mark|treat)\s+(?P<subject>[\w\s]+?)\s+(?:as\s+)?"
        r"(?P<level>confidential|pii|internal|public)",
        re.IGNORECASE,
    ),
]

_LEVEL_MAP = {
    "restricted": "confidential",
    "sensitive": "confidential",
}


#: Characters a word processor or browser substitutes for their ASCII
#: equivalents. Patterns are written in ASCII, so the input is folded to it.
_TYPOGRAPHY = {
    "’": "'", "‘": "'",           # curly single quotes
    "“": '"', "”": '"',           # curly double quotes
    "–": "-", "—": "-",           # en and em dashes
    "…": "...",                        # ellipsis
    " ": " ",                          # non-breaking space
}


def _normalise_typography(text: str) -> str:
    for fancy, plain in _TYPOGRAPHY.items():
        text = text.replace(fancy, plain)
    return text


def extract_brief(prose: str, *, llm=None) -> dict[str, Any]:
    """Return the four typed structures. Never mutates the prose.

    ``llm`` is injected rather than imported: extraction must work with no model
    at all, because a brief that cannot be posted when the model service is
    down would make the whole Autopilot unavailable for an outage in a
    dependency it barely needs.
    """
    # **Typographic characters normalised before any pattern runs.**
    #
    # A browser silently turns `Don't` into `Don’t`, and every regex here was
    # written with the ASCII apostrophe. The result: a brief typed in a text box
    # -- the ONLY way a real user writes one -- missed its exclusion, while the
    # same words pasted from a terminal matched. The user saw "Exclusions - 0"
    # under a sentence that plainly excluded something.
    #
    # Normalising the READ rather than the stored prose: `raw_prose` below keeps
    # exactly what was typed, because a mis-extraction must stay recoverable by
    # reading what the person actually wrote.
    text = _normalise_typography(prose or "")
    synonyms: list[dict[str, Any]] = []
    exclusions: list[dict[str, Any]] = []
    sensitivity: list[dict[str, Any]] = []

    for pattern in _SYNONYM_PATTERNS:
        for m in pattern.finditer(text):
            terms = [
                t.strip().strip("'\"“”")
                for t in re.split(r",|\band\b", m.group("terms"))
                if t.strip().strip("'\"“”")
            ]
            canonical = m.group("canonical").strip()
            for term in terms:
                if term and canonical and term.lower() != canonical.lower():
                    synonyms.append(
                        {
                            "term": term, "canonical": canonical,
                            "source": "pattern",
                            # Quoted so the right rail can show the exact words
                            # the extraction came from -- a user checking what
                            # the machine heard should not have to hunt.
                            "quote": m.group(0).strip(),
                        }
                    )

    for pattern in _EXCLUSION_PATTERNS:
        for m in pattern.finditer(text):
            excluded = [
                e.strip()
                for e in re.split(r",|\band\b", m.group("excluded"))
                if e.strip()
            ]
            # An imperative — "don't include patient names" — names what to
            # exclude but no subject to exclude it FROM. `the product` is the
            # honest reading: the user is scoping the whole thing, not carving
            # an exception out of one definition.
            try:
                subject = (m.group("subject") or "").strip()
            except IndexError:
                subject = "the product"
            exclusions.append(
                {
                    "subject": subject or "the product",
                    "excluded": excluded,
                    "source": "pattern",
                    "quote": m.group(0).strip(),
                }
            )

    for pattern in _SENSITIVITY_PATTERNS:
        for m in pattern.finditer(text):
            level = m.group("level").lower()
            sensitivity.append(
                {
                    "subject": m.group("subject").strip(),
                    "level": _LEVEL_MAP.get(level, level),
                    "source": "pattern",
                    "quote": m.group(0).strip(),
                }
            )

    # The model fills gaps the patterns missed. It ADDS; it never overrides a
    # deterministic match, because a pattern hit is explainable and a model
    # inference is not.
    if llm is not None:
        try:
            suggested = llm(text) or {}
            synonyms.extend(_dedupe(suggested.get("synonyms"), synonyms, "term"))
            exclusions.extend(_dedupe(suggested.get("exclusions"), exclusions, "excluded"))
            sensitivity.extend(
                _dedupe(suggested.get("sensitivity_directives"), sensitivity, "subject")
            )
        except Exception:  # noqa: BLE001
            # A model failure degrades extraction; it never blocks the brief.
            pass

    return {
        "synonyms": synonyms,
        "exclusions": exclusions,
        "sensitivity_directives": sensitivity,
        # Echoed so the caller can show prose and structure side by side.
        "raw_prose": prose,
        "extraction_note": (
            "Deterministic patterns first, model second. The prose above is kept "
            "verbatim so a mis-extraction is always recoverable by reading what "
            "was actually said."
        ),
    }


#: Determiners a regex capture keeps and a model's paraphrase drops, or the
#: reverse. They carry no meaning and they are the single most common reason
#: two readings of the same directive fail to match.
_LEADING_DETERMINER = re.compile(r"^(?:any|all|the|a|an|every|each|some)\s+", re.IGNORECASE)


def phrase_key(value: Any) -> str:
    """A comparison key for a directive's content.

    Case, surrounding whitespace, a trailing full stop and a leading determiner
    are all noise introduced by *how* something was extracted rather than
    *what* was extracted. A list folds to its sorted members, so ordering
    between two readings does not matter either.

    Exported because `compose.py` deduplicates a second time when rendering
    `will_not_do`, and two nets with different mesh sizes is how the same
    directive reached the screen twice.
    """
    if isinstance(value, (list, tuple, set)):
        parts = sorted({p for p in (phrase_key(v) for v in value) if p})
        return "|".join(parts)
    text = re.sub(r"\s+", " ", str(value or "")).strip().strip(".,;:").lower()
    while True:
        stripped = _LEADING_DETERMINER.sub("", text).strip()
        if stripped == text:
            return text
        text = stripped


def _dedupe(candidates, existing: list[dict[str, Any]], key: str) -> list[dict[str, Any]]:
    """Model suggestions the deterministic pass already made, dropped.

    **`key` names the field the two extractors agree on, which is not always
    the obvious one.** Exclusions used to be keyed on `subject`, and that is
    precisely the field they disagree about: the imperative pattern has no
    subject group so it writes `the product`, while the model reads the brief's
    topic and writes `Drug safety and triage`. Two subjects, no match, and one
    sentence rendered as two rules on the plan — the user's screen said
    *"Exclude any personal information…"* and *"Exclude personal information…
    from Drug safety and triage"* underneath it.

    The excluded phrase is what both actually read off the same words, so that
    is the key, compared through `phrase_key` because one of them keeps the
    `any`.

    Accepted candidates join `seen`, so two model suggestions of one directive
    collapse as well. Keying only against `existing` deduplicated the model
    against the patterns and never against itself.
    """
    if not candidates:
        return []
    seen = {phrase_key(e.get(key)) for e in existing}
    out = []
    for c in candidates:
        if not isinstance(c, dict):
            continue
        fingerprint = phrase_key(c.get(key))
        if fingerprint in seen:
            continue
        seen.add(fingerprint)
        out.append({**c, "source": "model"})
    return out


# --------------------------------------------------------------------------- #
#  Resolving the model — through the slot, like every other model call
# --------------------------------------------------------------------------- #
SLOT = "autopilot.plan"

_GAP_PROMPT = """Read this brief from a business user and extract ONLY the
directives they actually stated. Do not infer, do not improve, do not add
anything they did not say.

Return a JSON object with exactly these three keys:

{{
  "synonyms":  [{{"term": "<their word>", "canonical": "<what it means here>",
                 "quote": "<the words they used>"}}],
  "exclusions": [{{"subject": "<what is being scoped>",
                  "excluded": ["<thing>"], "quote": "<their words>"}}],
  "sensitivity_directives": [{{"subject": "<what>",
                              "level": "confidential|pii|internal|public",
                              "quote": "<their words>"}}]
}}

A key with nothing stated for it gets an empty array. An empty array is the
correct answer far more often than a guess is: this is what the platform will
compile by, and a directive the user did not give is worse than one missed,
because they will not know to correct it.

Brief:
{prose}
"""


def slot_extractor(scoped) -> "Any | None":
    """An ``llm`` callable for :func:`extract_brief`, or ``None`` if unbound.

    This exists because the gap-filling path above was **unreachable in
    production**: every caller took the default ``llm=None``, so the patterns
    were the whole extractor and the docstring's promise that "an LLM fills the
    gaps" was not true of any running system. A brief phrased in ordinary
    English — *"leave the billing system out of this"* — extracted to nothing,
    and the user saw an Autopilot that had ignored them.

    Resolved through the task slot so the call is governed by the same
    allowlist, ledger and swap-without-deploy machinery as every other model
    call. Returning ``None`` rather than raising keeps the brief postable with
    no model at all.
    """
    from sqlalchemy import text as sqltext  # noqa: PLC0415

    from ..connect import vault  # noqa: PLC0415
    from ..model import client as model_client  # noqa: PLC0415

    from ..model import selection

    row = selection.override_row(scoped, "autopilot.plan") or scoped.session.execute(
        sqltext(
            """
            SELECT r.id, r.model_name, r.base_url, r.credential_ref, r.status
              FROM helix_task_slot_mappings m
              JOIN helix_models r
                ON r.org_id = m.org_id AND r.id = m.model_endpoint_id
             WHERE m.org_id = :org AND m.slot_key = :slot
             ORDER BY m.fallback_order
             LIMIT 1
            """
        ),
        {"org": scoped.org_id, "slot": SLOT},
    ).first()
    if row is None or row.status != "active":
        return None

    api_key = vault.model_api_key(scoped, row.credential_ref, row.id)

    def _complete(prose: str) -> dict[str, Any]:
        import json  # noqa: PLC0415

        out = model_client.complete(
            base_url=row.base_url, api_key=api_key, model_name=row.model_name,
            prompt=_GAP_PROMPT.format(prose=prose),
            fallback="{}",
            # A brief's directives are a short object. Capping this is the
            # difference between a few hundred output tokens and a model that
            # decides to restate the brief back at us.
            max_tokens=700, temperature=0.0,
            # 300s, NOT 60. A short OUTPUT does not mean a short REQUEST: a
            # reasoning model thinks before it writes and the thinking happens
            # inside the call, so the wall-clock is set by the reasoning, not by
            # `max_tokens`. `graph/induct.py` carries the measurement — gpt-5-mini
            # exceeded 60s on a nine-table prompt — and this call site kept the
            # value that measurement disproved.
            #
            # The failure is quiet and expensive here. A timeout surfaces as
            # `fallback_reason`, which this function turns into a RuntimeError
            # that `extract_brief` deliberately swallows — so a working model
            # that merely thought for 70 seconds silently degraded the brief to
            # pattern matching, with nothing anywhere saying a model had been
            # consulted and lost.
            timeout=300,
        )
        if out.fallback_reason:
            # extract_brief swallows this: a model outage degrades extraction
            # to the patterns, and must never block a brief.
            raise RuntimeError(out.fallback_reason)
        raw = out.text or ""
        # Shared extractor -- see `model/jsonish`.
        from ..model.jsonish import parse_object  # noqa: PLC0415

        return parse_object(raw) or {}

    return _complete
