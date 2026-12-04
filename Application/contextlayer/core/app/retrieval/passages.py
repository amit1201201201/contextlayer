"""Document evidence at ASK time — the clause, not the whole file.

**What this replaces.** `pipeline._load_bodies` fetched `body_md` for every
concept it walked, and for a `Document` concept `body_md` is the extracted text
truncated at `DOC_BODY_CHARS = 60_000`. So the runtime path did three things
wrong at once, and `helix_passages` — written at ingest, chunked, heading-bound,
page-numbered, embedded — was read by **nothing** on the answering path:

* **The first 60,000 characters won.** A two-hundred-page handbook contributed
  its opening and lost everything after it. Not trimmed by relevance: trimmed by
  file position, which is the one ordering guaranteed to be unrelated to the
  question.
* **Then the token budget trimmed again**, this time at whole-concept
  granularity — so a 60,000-character document either consumed the package or
  was dropped from it entirely. There was no way to take the two clauses that
  answered the question.
* **Nothing could be cited below the filename.** An answer could say
  `HR_Policy_Handbook_2026.pdf`. It could not say *"§4.2 Exclusions, page 12"*,
  because the section never reached the model in the first place.

The measured consequence: *"what does sick leave mean and when is it beyond
entitlement?"* answered correctly **from the glossary**, and the policy PDF that
actually governs it contributed nothing — while sitting in the same lake, fully
chunked, with the entitlement clause on page 12.

**What happens instead.** For each Document concept the walk reached, the
passages are selected by `docs/router.py` — the same router the build path uses,
with the same short-whole / long-selected rule and the same PageIndex descent —
except that here there **is** a question, so the descent ranks the document's
outline against it. That is the difference between indexing a corpus and
answering with it, and it is one argument to one function rather than a second
retrieval stack.

The rendered result keeps the heading path and page span on every clause, so
`ANSWER_PROMPT`'s existing rule — *"cite it by its heading from GOVERNING
EVIDENCE"* — starts producing clause-level citations without the citation
contract changing at all.

**Bounded, and honest when it binds.** A budget per question, shared across the
documents in play, floor of one passage per document so no document is silently
absent. Whatever did not fit is reported, not swallowed — the report reaches the
answer's warnings, because a package that quietly dropped the governing clause
must not read like a package that contained it.

**Degrades to what shipped before.** No passages for a concept (an older lake, a
document ingested before chunking, an unreadable file) and the caller keeps
`body_md`. This never makes a document less available than it was.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from sqlalchemy import text as sqltext

if TYPE_CHECKING:  # pragma: no cover
    from ..db.session import TenantSession

#: Passages one question may spend across every document in the package.
#: Deliberately smaller than the build's budget: a build is reading a corpus to
#: model it, an answer is reading a corpus to settle one point, and the model
#: reading forty clauses attentively beats it skimming four hundred.
QUESTION_PASSAGE_BUDGET = 48

#: Above this many passages in scope, a model-ranked descent is worth its one
#: call per long document. Below it, breadth over the outline already reaches
#: nearly everything and the call would buy latency only.
PAGEINDEX_FROM = 24


@dataclass
class DocumentEvidence:
    """What was selected from the documents in one package."""

    bodies: dict[uuid.UUID, str] = field(default_factory=dict)
    #: One row per clause actually sent, for citation and for the UI.
    clauses: list[dict[str, Any]] = field(default_factory=list)
    strategy: str = ""
    documents: int = 0
    selected: int = 0
    dropped: int = 0
    documents_unread: int = 0
    unread_sample: list[str] = field(default_factory=list)

    def warnings(self) -> list[str]:
        out: list[str] = []
        if self.documents_unread:
            out.append(
                f"{self.documents_unread} document(s) in scope contributed no "
                f"text to this answer: {', '.join(self.unread_sample)}. They "
                f"were not read, so nothing here reflects what they say."
            )
        elif self.dropped:
            out.append(
                f"{self.dropped} passage(s) of the documents in scope did not "
                f"fit this question's reading budget. Selection covered each "
                f"document's own sections rather than its opening, but the "
                f"documents were not read in full."
            )
        return out

    def as_dict(self) -> dict[str, Any]:
        return {
            "strategy": self.strategy, "documents": self.documents,
            "clauses": self.selected, "dropped": self.dropped,
            "documents_unread": self.documents_unread,
            "unread_sample": self.unread_sample,
        }


def evidence_for(
    scoped: "TenantSession",
    *,
    documents: list[Any],
    question: str,
    complete=None,
    budget: int = QUESTION_PASSAGE_BUDGET,
) -> DocumentEvidence:
    """Select and render the clauses that answer `question`.

    `documents` are rows carrying at least `id`, `title`/`path` and
    `frontmatter` — the Document concepts the walk reached. Returns bodies keyed
    by concept id, ready to replace what `_load_bodies` would have produced.
    """
    from ..docs import router  # noqa: PLC0415

    out = DocumentEvidence()
    if not documents:
        return out

    ids = [d.id for d in documents]
    rows = scoped.session.execute(
        sqltext(
            """
            SELECT id, document_concept_id, ordinal, text, section, heading_path,
                   page_from, page_to
              FROM helix_passages
             WHERE org_id = helix_current_org()
               AND document_concept_id = ANY(:ids)
             ORDER BY document_concept_id, ordinal
            """
        ),
        {"ids": ids},
    ).all()
    if not rows:
        return out

    title_of = {d.id: (getattr(d, "title", None) or getattr(d, "path", "") or str(d.id))
                for d in documents}
    concept_of: dict[str, uuid.UUID] = {}
    by_id: dict[str, Any] = {}
    candidates: list[dict[str, Any]] = []
    for r in rows:
        if not (r.text or "").strip():
            continue
        pid = str(r.id)
        by_id[pid] = r
        concept_of[pid] = r.document_concept_id
        candidates.append({
            "id": pid,
            "document": title_of.get(r.document_concept_id, ""),
            "ordinal": r.ordinal or 0,
            "heading_path": r.heading_path or [],
        })
    if not candidates:
        return out

    # The outline written at ingest, so the descent ranks statements rather than
    # heading strings. Read HERE from `helix_concepts` rather than taken off the
    # caller's rows: the walk hands over `GraphNode`, which carries no
    # frontmatter, so depending on the caller's shape would mean the summaries
    # were silently never found and the ranking silently fell back to labels —
    # working code, degraded output, nothing reporting it.
    #
    # Absent on a lake built before `docs/summarize.py`, which the router
    # handles by ranking labels alone: worse, never broken.
    summaries: dict[str, dict[str, str]] = {}
    for row in scoped.session.execute(
        sqltext(
            "SELECT id, frontmatter FROM helix_concepts "
            " WHERE org_id = helix_current_org() AND id = ANY(:ids)"
        ),
        {"ids": ids},
    ).all():
        outline = ((row.frontmatter or {}).get("outline") or {})
        gists = {
            str(s.get("label") or ""): str(s.get("summary") or "")
            for s in (outline.get("sections") or [])
            if s.get("summary")
        }
        if gists:
            summaries[title_of.get(row.id, "")] = gists

    chosen = router.plan(
        candidates, budget=budget, complete=complete,
        # The descent costs one model call per LONG document and is worth it
        # only when there is enough text that breadth would miss something.
        use_pageindex=bool(complete) and len(candidates) >= PAGEINDEX_FROM,
        question=question,
        summaries=summaries,
    )

    picked: dict[uuid.UUID, list[Any]] = {}
    for pid in chosen["passage_ids"]:
        row = by_id.get(pid)
        if row is None:
            continue
        picked.setdefault(concept_of[pid], []).append(row)

    for concept_id, selected in picked.items():
        selected.sort(key=lambda r: (r.ordinal or 0, str(r.id)))
        blocks: list[str] = []
        for r in selected:
            heading = " › ".join(str(h) for h in (r.heading_path or []) if h)
            label = heading or (r.section or "")
            pages = _pages(r)
            head = "### " + (label or "(untitled section)") + (f" — {pages}" if pages else "")
            blocks.append(f"{head}\n{(r.text or '').strip()}")
            out.clauses.append({
                "passage_id": str(r.id),
                "document_concept_id": str(concept_id),
                "document": title_of.get(concept_id, ""),
                "section": label,
                "pages": pages,
            })
        # The count is stated on the concept itself. A reader who sees four
        # clauses from a document with ninety must be able to tell that from
        # the evidence block, not only from a warning further down the payload.
        total = sum(1 for c in candidates
                    if concept_of.get(c["id"]) == concept_id)
        header = (
            f"_Read {len(selected)} of {total} passage(s) from this document, "
            f"selected against the question by {chosen['strategy']} coverage of "
            f"its own sections._"
            if len(selected) < total else
            f"_Read in full: {total} passage(s)._"
        )
        out.bodies[concept_id] = header + "\n\n" + "\n\n".join(blocks)

    out.strategy = str(chosen.get("strategy") or "")
    out.documents = int(chosen.get("documents") or 0)
    out.selected = len(out.clauses)
    out.dropped = int(chosen.get("dropped") or 0)
    out.documents_unread = int(chosen.get("documents_unread") or 0)
    out.unread_sample = list(chosen.get("unread_sample") or [])
    return out


def _pages(row: Any) -> str:
    a, b = getattr(row, "page_from", None), getattr(row, "page_to", None)
    if not a:
        return ""
    return f"p. {a}" if not b or b == a else f"pp. {a}–{b}"
