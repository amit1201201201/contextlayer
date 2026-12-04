"""What a document is about, and what each of its sections says.

**The defect this closes.** A Document concept's `description` was
`text[:900]` — the first nine hundred characters of the extracted text, which
for a policy PDF is the cover page, the document control table, or the opening
half of a table of contents. That string is what Atlas shows under the
document's title, what a citation preview renders, and what a reader sees when
deciding whether to open it. `HR_Policy_Handbook_2026.pdf — "PwC UK Human
Resources Document reference HR-2026-014 Version 3.1 Approved by…"` describes
the letterhead.

It is also what `docs/router.py` had to rank against. The PageIndex descent
picks sections by reading an outline, and the outline was a list of bare heading
strings: for a handbook whose headings are `4.1`, `4.2`, `4.3`, the ranker was
asked to choose between three numbers. It would answer — models always answer —
and the answer carried no information. OpenKB's tree is a title **and a
summary** per node, and reading the summary is the entire reason the descent
beats a flat window.

So this module writes both, in one governed model call per document:

* a **description** of the whole document — what it governs, who it binds, what
  period it covers — written to be read by a person deciding whether this is the
  document they want;
* a **one-sentence summary per section**, written to be read by the ranker
  deciding which sections to spend a budget on.

**Why one call and not one per section.** A fifty-section manual is fifty round
trips, and this runs inside EXTRACT on the interactive build path. The input is
bounded the same way the ranking prompt is: one representative chunk per
section, truncated, capped at `MAX_SECTIONS`. A document with more sections than
that gets summaries for the first `MAX_SECTIONS` and **says so** in the result,
rather than quietly describing a third of itself.

**Everything here degrades to what exists today.** No model bound, a refusal, a
timeout, unparseable JSON — each returns `None`, and the caller keeps the
`text[:900]` description it already had. A document that fails to summarise is
still ingested, still chunked, still citable. The summary makes retrieval
better; its absence must never make ingestion fail.

**Nothing here is written to the source.** The summaries live on the Document
concept, beside the passages they describe. The file is untouched, as everything
in `connect/` is.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any, Iterable

log = logging.getLogger(__name__)

#: Sections summarised in one call. Past this the prompt stops being bounded and
#: the model starts dropping entries silently — which reads as "these sections
#: have no summary" and is indistinguishable from "these sections say nothing".
MAX_SECTIONS = 40

#: Characters of the representative chunk shown per section. Enough to say what
#: the section is about; not enough for forty of them to become a long prompt.
SECTION_SAMPLE_CHARS = 700

#: Characters of the document opening used for the whole-document description.
LEAD_CHARS = 2_000

#: A description longer than this is a summary of a summary. Cut, and said.
MAX_DESCRIPTION_CHARS = 900


@dataclass
class Section:
    """One heading in the document's own outline."""

    label: str
    chunks: int = 0
    page_from: int | None = None
    page_to: int | None = None
    summary: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {
            "label": self.label, "chunks": self.chunks,
            "page_from": self.page_from, "page_to": self.page_to,
            "summary": self.summary,
        }


@dataclass
class DocumentSummary:
    """The whole document, and its outline."""

    description: str = ""
    sections: list[Section] = field(default_factory=list)
    #: Sections that existed but were past `MAX_SECTIONS`. Named because a
    #: partial outline that looks complete is the failure this module's own
    #: docstring warns about.
    sections_unsummarised: int = 0
    degraded: str = ""

    @property
    def ok(self) -> bool:
        return bool(self.description or any(s.summary for s in self.sections))

    def summaries_by_section(self) -> dict[str, str]:
        """The shape `docs/router.plan(summaries=…)` wants."""
        return {s.label: s.summary for s in self.sections if s.summary}

    def as_frontmatter(self) -> dict[str, Any]:
        return {
            "description": self.description,
            "sections": [s.as_dict() for s in self.sections],
            "sections_unsummarised": self.sections_unsummarised,
            "generated_by": "process:extract/summarize",
        }


def outline_of(passages: Iterable[Any]) -> list[Section]:
    """The document's own outline, from the passages docling produced.

    Deterministic and free — no model. The heading path is already on every
    passage; this only groups by it, in first-appearance order, so the outline a
    person sees is the order the author wrote.
    """
    order: list[str] = []
    by_label: dict[str, Section] = {}
    for p in passages:
        get = (lambda k: p.get(k)) if isinstance(p, dict) else (lambda k: getattr(p, k, None))
        heading = get("heading_path")
        if isinstance(heading, (list, tuple)):
            label = " › ".join(str(h) for h in heading if h)
        else:
            label = str(heading or "")
        label = label or str(get("section") or "") or "(untitled)"

        section = by_label.get(label)
        if section is None:
            section = Section(label=label)
            by_label[label] = section
            order.append(label)
        section.chunks += 1

        pf, pt = get("page_from"), get("page_to")
        if pf:
            section.page_from = pf if section.page_from is None else min(section.page_from, int(pf))
        if pt:
            section.page_to = pt if section.page_to is None else max(section.page_to, int(pt))
    return [by_label[label] for label in order]


_PROMPT = """You are cataloguing ONE document for a governed knowledge base.

Two audiences read what you write, and they want different things:

- The DESCRIPTION is read by a person scanning a catalogue, deciding whether
  this is the document they need. Say what it governs, who it binds, and what
  period or scope it covers. Do not open with "This document" — start with the
  substance. One paragraph, at most four sentences.
- Each SECTION SUMMARY is read by a retrieval step choosing which sections to
  spend a limited reading budget on, for questions not yet asked. So say what
  the section DECIDES or DEFINES, naming the specific terms, thresholds and
  obligations in it. "Discusses leave" is useless. "Sets annual leave at 25 days,
  rising to 28 after five years; carry-over capped at 5 days" is the whole point.
  One sentence each.

RULES
- Use ONLY what the text below states. No world knowledge, no inference beyond
  the words on the page. This becomes governed metadata, not commentary.
- If a section's text is too thin to summarise, return "" for it rather than
  padding. An empty summary is honest; an invented one poisons retrieval.
- Copy every section label EXACTLY as given.

DOCUMENT TITLE
{title}

OPENING TEXT
{lead}

SECTIONS
{sections}

Return ONLY this JSON object:
{{"description": "<the document description>",
  "sections": [{{"label": "<label exactly as given>", "summary": "<one sentence>"}}]}}
"""


def summarise(
    complete,
    *,
    title: str,
    passages: list[Any],
) -> DocumentSummary | None:
    """Describe the document and its sections. One model call, or `None`.

    `complete` is a callable resolved through the Model Catalogue by the caller —
    never a provider path opened here, for the same reason every other model call
    in this codebase goes through the slot: an ungoverned call is one nobody
    approved and nobody is metering.

    Returns `None` when there is nothing usable, and the caller keeps whatever it
    had. This function never raises for a bad document or a bad model.
    """
    if complete is None or not passages:
        return None

    sections = outline_of(passages)
    if not sections:
        return None

    # The representative chunk per section: the FIRST, because a section's
    # opening states what it is about far more often than its middle does, and
    # picking the longest would favour whichever section happened to contain a
    # table.
    first_text: dict[str, str] = {}
    for p in passages:
        get = (lambda k: p.get(k)) if isinstance(p, dict) else (lambda k: getattr(p, k, None))
        heading = get("heading_path")
        if isinstance(heading, (list, tuple)):
            label = " › ".join(str(h) for h in heading if h)
        else:
            label = str(heading or "")
        label = label or str(get("section") or "") or "(untitled)"
        if label not in first_text:
            first_text[label] = str(get("text") or "")[:SECTION_SAMPLE_CHARS]

    shown = sections[:MAX_SECTIONS]
    unsummarised = max(0, len(sections) - len(shown))

    rendered = "\n\n".join(
        f"[{s.label}]  ({s.chunks} chunk(s)"
        + (f", pages {s.page_from}–{s.page_to}" if s.page_from else "")
        + ")\n"
        + (first_text.get(s.label) or "").strip()
        for s in shown
    )
    lead = "".join(
        str(p.get("text") if isinstance(p, dict) else getattr(p, "text", "") or "")
        for p in passages[:6]
    )[:LEAD_CHARS]

    try:
        raw = complete(_PROMPT.format(title=title, lead=lead, sections=rendered))
    except Exception as exc:  # noqa: BLE001
        # Named and returned, never swallowed into a log alone — a document
        # whose summary silently failed looks exactly like one that had nothing
        # to say, and this codebase has paid for that confusion before.
        log.warning("document summarisation failed for %s: %s", title, exc)
        return DocumentSummary(
            degraded=f"{type(exc).__name__} while summarising: {exc}",
            sections=sections, sections_unsummarised=unsummarised,
        )

    parsed = _parse(raw)
    if parsed is None:
        return DocumentSummary(
            degraded="The model's summary could not be parsed as JSON.",
            sections=sections, sections_unsummarised=unsummarised,
        )

    description = " ".join(str(parsed.get("description") or "").split())
    if len(description) > MAX_DESCRIPTION_CHARS:
        description = description[:MAX_DESCRIPTION_CHARS].rsplit(" ", 1)[0] + "…"

    # ONLY labels the document actually has. A summary attached to a section
    # that does not exist would be ranked and then reach no passages, which is
    # worse than no summary: it spends budget on nothing and reports coverage.
    #
    # MATCH ON A NORMALISED KEY, NOT THE RAW STRING. The prompt renders each
    # section as `[label]` and then instructs the model to "Copy every section
    # label EXACTLY as given". A model that obeys literally returns
    # `"label": "[1. Employment types]"` -- brackets included, because that is
    # what it was given. Keying on the bare label missed every one of them, and
    # the miss was silent: `degraded` stayed empty, so a document whose every
    # summary had been thrown away was indistinguishable from one that had
    # nothing to say. Measured before this fix: 13 of the 16 Document concepts
    # carrying an outline had zero section summaries, and the three that had any
    # were single-section files whose only label was `(untitled)` -- i.e. the
    # match succeeded exactly where the brackets happened to be dropped.
    by_label = {_match_key(s.label): s for s in sections}
    returned = 0
    for item in (parsed.get("sections") or []):
        if not isinstance(item, dict):
            continue
        returned += 1
        section = by_label.get(_match_key(item.get("label")))
        if section is not None:
            section.summary = " ".join(str(item.get("summary") or "").split())

    # ONE SECTION, ONE SUMMARY: ATTACH IT. There is nothing to disambiguate.
    #
    # A document whose reader found no headings is rendered as a SINGLE section
    # whose label is the fallback — in practice the filename, e.g.
    # `HR_Operating_Policy_FY2026.docx`. No model summarises a policy and calls
    # the result "HR_Operating_Policy_FY2026.docx"; it answers with a human
    # label like "HR Operating Policy". The label match then fails, the summary
    # is thrown away, and the run reports a defect — over a document that was
    # summarised correctly and unambiguously.
    #
    # This is not a loosened match. It fires only when the document has exactly
    # one section AND the model returned exactly one summary, which is the one
    # arrangement where the mapping cannot be wrong. Two of either and the label
    # is the only thing that can pair them, so the strict path still applies.
    if (
        returned == 1
        and len(sections) == 1
        and not sections[0].summary
    ):
        only = next(
            (i for i in (parsed.get("sections") or []) if isinstance(i, dict)), None
        )
        if only is not None:
            sections[0].summary = " ".join(str(only.get("summary") or "").split())

    # A TOTAL MISS IS A DEFECT, NOT AN EMPTY DOCUMENT. If the model returned
    # sections and none of them landed, the contract between the prompt and the
    # parser has drifted again. Say so here rather than reporting a clean zero:
    # `0 of 6 section(s) summarised` reads as "this document had nothing worth
    # summarising", which is the one thing it does not mean.
    if returned and not any(s.summary for s in sections):
        degraded = (
            f"The model returned {returned} section summary(ies) under labels "
            f"this document does not have; none could be attached."
        )
        log.warning("summarise: %s", degraded)
        return DocumentSummary(
            description=description, sections=sections,
            sections_unsummarised=unsummarised, degraded=degraded,
        )

    return DocumentSummary(
        description=description, sections=sections,
        sections_unsummarised=unsummarised,
    )


def _match_key(label: Any) -> str:
    """Fold a section label to something both sides can agree on.

    Strips the prompt's own `[...]` delimiter and collapses whitespace, so the
    match survives a model that echoes the label with the brackets it was shown,
    with a trailing space, or with a line break folded in.
    """
    return " ".join(str(label or "").strip().strip("[]").strip().split()).casefold()


def _parse(raw: Any) -> dict[str, Any] | None:
    # Shared extractor: a reasoning model's working discusses the JSON it is
    # about to emit, so first-brace-to-last-brace spans prose. See
    # `model/jsonish`.
    from ..model.jsonish import parse_object  # noqa: PLC0415

    return parse_object(raw)
