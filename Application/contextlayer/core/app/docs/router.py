"""Which parts of which documents reach the model — short whole, long selected.

**The defect this replaces.** The ontology engine read its document evidence with

    ORDER BY p.ordinal LIMIT 60

`ordinal` is a passage's position *within its own document*, so ordering by it
across a corpus takes the sixty **lowest** ordinals — roughly the opening chunks
of every document. A two-hundred-page policy therefore contributed its cover
page, its table of contents and its preamble, and every obligation in it was
dropped. Nothing reported this: the engine proposed concepts, the stage said
`verified: N`, and the missing evidence was indistinguishable from a document
that said nothing.

It was also non-deterministic. `ordinal` is not unique across documents and the
query had no tie-break, so which documents survived the cut could change between
two runs over identical input — in a stage whose output feeds a content hash.

**The shape of the fix.**

A short document is not a retrieval problem. If it fits, send it whole: any
selection over it can only lose something, and the model reading the entire text
is strictly better than the model reading a guess about which part matters.

A long document is a retrieval problem, and the useful structure is already
there. `helix_passages` carries `heading_path`, so a document arrives with its
author's own outline attached. Selecting *breadth over that outline* — one
passage from each distinct section before a second from any — beats taking the
first N chunks for the same budget, and needs no model, no embedding and no
network call. That is the OpenKB/PageIndex insight applied to what this system
already stores: **use the document's own tree, not a flat window.**

**Deterministic by construction.** Selection is a pure function of
`(passage id, heading path, ordinal, budget)`. Same corpus, same plan, byte for
byte — which the stage's content hash depends on, and which the old query could
not promise.

**PageIndex is the model-reasoned descent over that same tree**, and it is
implemented — but it is opt-in per call, not a default, and it degrades to
structural selection rather than failing. OpenKB's insight is that a long
document already carries a table of contents, and choosing sections by *reasoning
over the outline* beats both a flat window and a blind breadth sweep, because a
manual's obligations are not spread evenly: definitions, thresholds and duties
cluster, and the outline says where.

Three constraints shape this implementation, all of them from what this codebase
has already learned:

* **One model call per document, not per node.** A recursive descent over a
  fifty-page manual is dozens of round trips and minutes of latency for a build
  that must stay interactive. The whole outline fits in one prompt; ranking it in
  one call is the same decision at a fraction of the cost.
* **Through the Model Catalogue.** Never a direct provider path — the ranking is
  a governed model call like every other, subject to the same allowlist.
* **Structural selection is the floor, not a fallback to silence.** If the model
  is absent, degraded, or returns something unusable, selection continues
  structurally and `plan()` says which strategy actually ran. A router that
  quietly does something other than what it reports is the defect this module
  exists to remove.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Any, Iterable

#: Documents at or below this many passages are sent whole. Above it, selection
#: starts. Deliberately generous: the cost of sending a slightly-too-long
#: document is tokens, and the cost of selecting over a short one is a fact the
#: model never sees.
WHOLE_DOCUMENT_MAX_PASSAGES = 12

#: Default for callers that do not pass `use_pageindex` explicitly. Off, because
#: structural selection is deterministic and free and most documents are short.
#: A caller that knows it holds a long structured document turns it on per call.
PAGEINDEX_ENABLED = os.environ.get("HELIX_PAGEINDEX", "").lower() in {"1", "true", "yes"}

#: Below this, ranking an outline is not worth a model call: the document has few
#: enough sections that breadth reaches nearly all of them anyway.
PAGEINDEX_MIN_SECTIONS = 8

STRATEGY_WHOLE = "whole"
STRATEGY_STRUCTURAL = "structural"
STRATEGY_PAGEINDEX = "pageindex"


@dataclass
class Selection:
    """What was chosen from one document, and what was left behind."""

    document: str
    strategy: str
    total: int = 0
    passage_ids: list[str] = field(default_factory=list)
    sections_covered: int = 0
    sections_total: int = 0

    @property
    def dropped(self) -> int:
        return max(0, self.total - len(self.passage_ids))

    def as_dict(self) -> dict[str, Any]:
        return {
            "document": self.document, "strategy": self.strategy,
            "total": self.total, "selected": len(self.passage_ids),
            "dropped": self.dropped,
            "sections_covered": self.sections_covered,
            "sections_total": self.sections_total,
        }


def plan(
    passages: Iterable[Any],
    *,
    budget: int,
    complete=None,
    use_pageindex: bool | None = None,
    question: str | None = None,
    summaries: dict[str, dict[str, str]] | None = None,
) -> dict[str, Any]:
    """Choose which passages reach the model, and say what was left out.

    `passages` is anything with `id`, `document`, `ordinal` and `heading_path` —
    the passage row, a dataclass, a mapping. `budget` is the total number of
    passages the caller can afford across the whole corpus.

    **The budget is shared fairly before it is spent deeply.** Each document gets
    an equal share first; whatever a short document does not need is returned to
    the pool and offered to the long ones. Without that, one long document
    consumes the budget in document order and the rest are silently absent —
    the same failure as the original query, arrived at more slowly.

    `complete` is a model callable resolved through the Model Catalogue. Passing
    one turns PageIndex on for documents long enough to justify it; omitting it
    keeps selection deterministic and free. `use_pageindex` overrides the
    environment default per call.

    **`question` makes the descent about the question**, which is the difference
    between indexing a corpus and answering with it. At build time there is no
    question and the ranker asks "which sections carry governed meaning" — the
    right question when the output is an ontology. At ASK time there is one, and
    ranking a fifty-page handbook's outline against *"when is sick leave beyond
    entitlement"* reaches the entitlement clause that a generic ranking buries
    under the definitions section. Same router, same selection algorithm, one
    different prompt: a second implementation would be a second thing to keep
    correct, and the two would drift.

    **`summaries` is what makes the ranking worth making.** Keyed
    `{document: {section: summary}}` — the per-section prose written at ingest
    (see `docs/summarize.py`) and carried on the Document concept. Without it
    the ranker chooses between bare heading strings, which for a document whose
    headings are `4.1`, `4.2`, `4.3` is a choice between three numbers. This is
    OpenKB's tree: a node is a title AND a summary, and the descent reads the
    summary.
    """
    items = [_norm(p) for p in passages]
    items = [p for p in items if p["id"]]
    if not items:
        return {"passage_ids": [], "selections": [], "strategy": STRATEGY_WHOLE,
                "budget": budget, "note": "no passages in scope"}

    by_doc: dict[str, list[dict[str, Any]]] = {}
    for p in items:
        by_doc.setdefault(p["document"], []).append(p)
    for docs in by_doc.values():
        docs.sort(key=lambda p: (p["ordinal"], p["id"]))

    docs_sorted = sorted(by_doc.items(), key=lambda kv: (len(kv[1]), kv[0]))
    share = max(1, budget // max(1, len(docs_sorted)))

    selections: list[Selection] = []
    chosen: list[str] = []
    spare = budget

    # Two passes. Short documents first (they are sorted by length), so the
    # budget they hand back is available to the long ones in the same pass
    # rather than a run later.
    for doc, ps in docs_sorted:
        allowance = min(share, spare)
        sel = _select(doc, ps, allowance, complete=complete,
                      use_pageindex=use_pageindex, question=question,
                      summaries=(summaries or {}).get(doc))
        selections.append(sel)
        chosen.extend(sel.passage_ids)
        spare -= len(sel.passage_ids)

    # Anything left over goes to the documents that were cut, longest first —
    # they are where the missing evidence is.
    if spare > 0:
        for sel in sorted(selections, key=lambda s: -s.dropped):
            if spare <= 0 or not sel.dropped:
                continue
            ps = by_doc[sel.document]
            taken = set(sel.passage_ids)
            extra = _select(
                sel.document, [p for p in ps if p["id"] not in taken], spare,
                # The top-up sweep is structural on purpose: the ranking already
                # ran for this document, and a second model call to spend a few
                # leftover slots is latency nobody asked for.
                complete=None, use_pageindex=False,
            )
            sel.passage_ids.extend(extra.passage_ids)
            chosen.extend(extra.passage_ids)
            spare -= len(extra.passage_ids)

    strategies = {s.strategy for s in selections}
    return {
        "passage_ids": chosen,
        "selections": [s.as_dict() for s in selections],
        "strategy": (
            strategies.pop() if len(strategies) == 1 else "mixed"
        ),
        "budget": budget,
        "documents": len(by_doc),
        "dropped": sum(s.dropped for s in selections),
        # DOCUMENTS THAT CONTRIBUTED NOTHING AT ALL, named.
        #
        # A document with `selected: 0` and a document that was read in full
        # both appear in `selections`, and the summary counted only PASSAGES —
        # so "940 documents were never opened" and "a few long files were
        # trimmed" produced the same shape of report. On a corpus larger than
        # the budget the first is what actually happens, and it is the more
        # serious finding by far: an ontology proposed as though those files do
        # not exist.
        #
        # Names, not just a count, and bounded: a reviewer needs to know WHICH
        # policies went unread, and a list of a thousand filenames inside a
        # summary is not a report.
        "documents_unread": sum(1 for s in selections if not s.passage_ids),
        "unread_sample": [s.document for s in selections if not s.passage_ids][:20],
        # Said out loud on every plan. A corpus that did not fit is a fact about
        # the evidence the model saw, and the old query's whole problem was that
        # nobody was told.
        "note": (
            # The unread-document case leads, because it is categorically worse
            # than trimming and was previously indistinguishable from it.
            (
                f"{sum(1 for s in selections if not s.passage_ids)} of "
                f"{len(by_doc)} document(s) contributed NO passages at all — "
                f"they were not shown to the model in any form. "
            )
            if any(not s.passage_ids for s in selections) else ""
        ) + (
            f"{sum(s.dropped for s in selections)} passage(s) across "
            f"{sum(1 for s in selections if s.dropped)} document(s) did not fit "
            f"the budget of {budget} and were not shown to the model."
            if any(s.dropped for s in selections)
            else f"every passage fitted the budget of {budget}"
        ),
    }


def _select(
    doc: str,
    ps: list[dict[str, Any]],
    allowance: int,
    *,
    complete=None,
    use_pageindex: bool | None = None,
    question: str | None = None,
    summaries: dict[str, str] | None = None,
) -> Selection:
    """One document's share, by the cheapest strategy that fits."""
    sections = {p["section"] for p in ps}
    sel = Selection(document=doc, strategy=STRATEGY_WHOLE, total=len(ps),
                    sections_total=len(sections))

    if allowance <= 0:
        return sel

    # Short: send it whole. Selecting over a document that fits can only lose.
    if len(ps) <= min(WHOLE_DOCUMENT_MAX_PASSAGES, allowance):
        sel.passage_ids = [p["id"] for p in ps]
        sel.sections_covered = len(sections)
        return sel

    want_pageindex = (
        PAGEINDEX_ENABLED if use_pageindex is None else bool(use_pageindex)
    )
    if want_pageindex and complete is not None and len(sections) >= PAGEINDEX_MIN_SECTIONS:
        ranked = _pageindex_sections(doc, ps, complete, question=question,
                                     summaries=summaries)
        if ranked:
            sel.strategy = STRATEGY_PAGEINDEX
            sel.passage_ids = _breadth_over_sections(ps, allowance, order=ranked)
            sel.sections_covered = len({
                p["section"] for p in ps if p["id"] in set(sel.passage_ids)
            })
            return sel
        # Ranking produced nothing usable. Fall through to structural and SAY so
        # through `strategy` — a router reporting `pageindex` while doing
        # something else is the defect this module exists to remove.

    sel.strategy = STRATEGY_STRUCTURAL
    sel.passage_ids = _breadth_over_sections(ps, allowance)
    sel.sections_covered = len({
        p["section"] for p in ps if p["id"] in set(sel.passage_ids)
    })
    return sel


def _breadth_over_sections(
    ps: list[dict[str, Any]], allowance: int, *, order: list[str] | None = None
) -> list[str]:
    """One passage per section before a second from any — round robin.

    This is the whole idea. For the same token budget, breadth over the author's
    own outline reaches every part of a long document, where a flat window
    reaches only its opening. A policy's exclusions clause lives in section 4;
    the first sixty chunks of the corpus never get there.

    Ties are broken by `(ordinal, id)` and sections are visited in first-
    appearance order, so the result is byte-identical across runs.
    """
    seen_order: list[str] = []
    buckets: dict[str, list[dict[str, Any]]] = {}
    for p in ps:
        if p["section"] not in buckets:
            buckets[p["section"]] = []
            seen_order.append(p["section"])
        buckets[p["section"]].append(p)

    # `order` is PageIndex's ranking, when it ran. Sections it named go first,
    # in its order; everything it did not name still follows in document order,
    # because a section the ranker overlooked must not become unreachable.
    if order:
        ranked = [s for s in order if s in buckets]
        order = ranked + [s for s in seen_order if s not in set(ranked)]
    else:
        order = seen_order

    out: list[str] = []
    depth = 0
    while len(out) < allowance:
        progressed = False
        for sec in order:
            if len(out) >= allowance:
                break
            bucket = buckets[sec]
            if depth < len(bucket):
                out.append(bucket[depth]["id"])
                progressed = True
        if not progressed:
            break
        depth += 1
    return out


_RANK_PROMPT = """You are indexing ONE long document so a downstream reader can
spend a limited budget on the parts that carry the most governed meaning.

Below is the document's own outline: one line per section, with how many chunks
of text sit under it.

OUTLINE
{outline}

TASK
Rank the sections by how much of the following they are likely to contain:
- definitions of terms the business uses
- obligations, prohibitions and conditions ("must", "may not", "requires")
- named thresholds, limits, rates and the rules for computing a number
- the identity of things the business tracks

Rank LOWEST: tables of contents, revision histories, boilerplate, signature
blocks, and narrative that restates other sections.

Return ONLY a JSON array of section labels, most valuable first, copied exactly
as they appear in the outline. No prose, no explanation.
["<section label>", "<section label>", ...]"""


_QUERY_RANK_PROMPT = """You are navigating ONE long document to answer a specific
question. Only a limited number of chunks can be read, so the sections that hold
the answer have to be chosen before anything is read.

Below is the document's own outline: one line per section, with how many chunks
sit under it and, where one was written, what that section says.

OUTLINE
{outline}

QUESTION
{question}

TASK
Rank the sections by how likely they are to contain what is needed to answer
that question — the definition of a term it uses, the rule that governs it, the
threshold it turns on, or the exception that changes the answer.

Rank a section HIGH when it would change the answer even if it never uses the
question's words: a question about entitlement is answered by the clause that
sets the limit, and that clause may say only "no more than ten days".

Rank LOWEST: tables of contents, revision histories, signature blocks, and
sections that merely cross-reference others.

Return ONLY a JSON array of section labels, most relevant first, copied exactly
as they appear in the outline. No prose, no explanation.
["<section label>", "<section label>", ...]"""


def _pageindex_sections(
    doc: str,
    ps: list[dict[str, Any]],
    complete,
    *,
    question: str | None = None,
    summaries: dict[str, str] | None = None,
) -> list[str]:
    """Rank this document's sections with ONE model call over its outline.

    This is the descent OpenKB describes, flattened to a single hop. A recursive
    walk down the tree is dozens of round trips over a fifty-page manual — for a
    build that has to stay interactive, that is the wrong trade, and the outline
    is small enough that one prompt holds all of it.

    **Everything about this call is bounded.** The outline is sections, not text,
    so the prompt is a few hundred tokens regardless of document length. The
    output is a list of labels. There is no retry: OpenKB's own indexer retries
    three times because its tree construction is stochastic, and a build stage
    that silently triples its latency to stabilise a guess is worse than one that
    falls back to a deterministic sweep and says so.

    Returns `[]` on anything unusable — no model, a refusal, unparseable output,
    or labels that match nothing. The caller then selects structurally and
    reports `structural`, never `pageindex`.
    """
    import json  # noqa: PLC0415

    counts: dict[str, int] = {}
    for p in ps:
        counts[p["section"]] = counts.get(p["section"], 0) + 1
    if len(counts) < 2:
        return []

    # THE OUTLINE CARRIES THE SUMMARY, WHERE ONE WAS WRITTEN.
    #
    # A ranker choosing between `4.1`, `4.2` and `4.3` is choosing between three
    # numbers, and its answer is worth what a coin flip is worth. `summarize.py`
    # writes a sentence per section at ingest precisely so this line has
    # something to reason over. That sentence is the node summary in OpenKB's
    # tree, and it is why the descent BEATS a flat window rather than merely
    # differing from one — rank bare headings and the ranking is an expensive
    # way to choose arbitrarily.
    summaries = summaries or {}
    lines: list[str] = []
    for label, n in counts.items():
        line = f"- {label or '(untitled)'}  [{n} chunk(s)]"
        gist = (summaries.get(label) or "").strip()
        if gist:
            line += f"\n    {gist}"
        lines.append(line)
    outline = "\n".join(lines)

    prompt = (
        _QUERY_RANK_PROMPT.format(outline=outline, question=question)
        if question else _RANK_PROMPT.format(outline=outline)
    )
    try:
        raw = complete(prompt)
    except Exception:  # noqa: BLE001
        return []

    start, end = raw.find("["), raw.rfind("]")
    if start < 0 or end <= start:
        return []
    try:
        ranked = json.loads(raw[start : end + 1])
    except (ValueError, TypeError):
        return []
    if not isinstance(ranked, list):
        return []

    # Only labels the document actually has. A hallucinated section name is
    # dropped rather than silently reordering nothing, and if NONE match we
    # return empty so the caller falls back honestly.
    valid = [str(x) for x in ranked if isinstance(x, (str, int)) and str(x) in counts]
    return valid


def _norm(p: Any) -> dict[str, Any]:
    """One shape, whatever the caller holds."""
    get = (lambda k: p.get(k)) if isinstance(p, dict) else (lambda k: getattr(p, k, None))
    heading = get("heading_path")
    if isinstance(heading, (list, tuple)):
        section = " › ".join(str(h) for h in heading if h)
    else:
        section = str(heading or "")
    return {
        "id": str(get("id") or ""),
        "document": str(get("document") or get("document_title") or ""),
        "ordinal": int(get("ordinal") or 0),
        # A document with no headings is one section, which is correct: breadth
        # over an unstructured document degrades to reading it in order, and
        # that is the right behaviour rather than a special case.
        "section": section or str(get("section") or ""),
    }
