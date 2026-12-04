"""One document citing another, read out of the text rather than inferred.

── Why this exists ────────────────────────────────────────────────────────
A document could only ever be the TARGET of an edge. `grounded_in` runs from
the rule or term that was read out of it back to the file; nothing ran the other
way, and nothing ran document to document. So a corpus of six policies that
plainly refer to each other — a handbook that names the compensation policy and
the performance framework by their reference codes — compiled into six
unconnected islands, and no question that needs two of them could be answered.

That is the gap a "multi-hop" question falls into. *"What happens to the salary
band of a colleague on a performance improvement plan"* lives in the handbook,
the performance framework and the compensation policy at once, and the only
thing that could have joined them was a link nobody wrote.

── Deterministic, and that is the point ──────────────────────────────────
Nothing here calls a model. A citation is a claim that THIS text points at THAT
document, and it is either in the text or it is not — asking a model to judge it
would introduce a false positive rate into the one part of the graph that can be
checked exactly. Every link this writes carries the passage and the verbatim
substring that produced it, so a reviewer can confirm it in one glance.

── How a document is identified ──────────────────────────────────────────
Two ways, both taken from the corpus itself rather than configured:

* a **reference code** — `HC-POL-014`, `ISO-9001`, `PRO-SOP-002`. The shape is
  generic (letters, then hyphenated segments, ending in digits); the codes are
  not. A document OWNS a code when the code appears in its opening passage,
  which is where a document states its own reference. A code owned by exactly
  one document, appearing in a different document, is a citation.
* its **title**, normalised — `Leave_and_Absence_Policy_FY2026.pdf` becomes
  `leave and absence policy fy2026`, and a shorter prefix of it is matched too,
  because prose names a policy without its file extension or its year.

NO CUSTOMER VOCABULARY IS HARD-CODED. There is no list of policy names in this
module and there must never be: the identifiers come out of the documents in
front of it, which is the same rule the ontology engine follows for verbs.

── What is deliberately NOT written ──────────────────────────────────────
A code that no document owns — `PRO-SOP-002` in the reference corpus — is
reported as a DANGLING reference rather than dropped or invented. The business
refers to something outside the estate, and that is worth knowing: it is a gap
in what was connected, not a defect in the text.
"""
from __future__ import annotations

import re
import uuid
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from sqlalchemy import text as sqltext

if TYPE_CHECKING:  # pragma: no cover
    from ..db.session import TenantSession

#: A reference code, by SHAPE rather than by value: a prefix of two or more
#: characters, optional middle segments, and a FINAL SEGMENT THAT IS ALL DIGITS.
#: Matches `HC-POL-014`, `PRO-SOP-002`, `ISO-9001`.
#:
#: The all-digit tail is the discriminator, and it was learned from the corpus
#: rather than assumed. A looser pattern — any alphanumeric last segment —
#: matched `A1-SA2`, which is a GRADE RANGE in a leave-entitlement table, and
#: the run reported the leave policy as citing a document called "A1-SA2".
#: Ordinary hyphenated prose (`follow-up`, `net-to-gross`) was never at risk
#: because it has no trailing number; a pay band was.
_CODE_RE = re.compile(r"\b[A-Z][A-Z0-9]{1,7}(?:-[A-Z0-9]{1,8}){0,2}-\d{1,6}\b")

#: How many opening passages count as a document's header — where a document
#: states its OWN reference. A code found beyond it is a citation of somebody
#: else.
#:
#: ONE, measured. Two looked safer (a title page and a control block are often
#: split) and was wrong in the way that matters: the reference handbook cites
#: two other policies in its SECOND passage, so a window of two made it a rival
#: claimant to their codes, both codes became contested, and the two clearest
#: citations in the corpus were the two the run refused to draw. Every genuine
#: owner in that corpus declares itself in passage 0.
HEADER_PASSAGES = 1

#: The shortest normalised title that may be matched in prose. Below this a
#: title is a common phrase — a document called "Policy" would match every
#: sentence containing the word.
MIN_TITLE_CHARS = 18


def _norm(s: str) -> str:
    """Lowercase, punctuation to spaces, runs collapsed."""
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9]+", " ", (s or "").lower())).strip()


def _title_forms(title: str) -> list[str]:
    """The ways prose might name this document, longest first.

    `Leave_and_Absence_Policy_FY2026.pdf` yields
    `leave and absence policy fy2026` and `leave and absence policy` — the
    second because a sentence names the policy without the year it was issued.
    Both are long enough to be distinctive; anything shorter is dropped by
    `MIN_TITLE_CHARS` rather than trusted.
    """
    stem = re.sub(r"\.(pdf|docx?|xlsx?|pptx?|md|txt|csv)$", "", title or "", flags=re.I)
    full = _norm(stem)
    forms = [full]
    # Trailing year/version tokens carry no identity: FY2026, v4, 2026.
    trimmed = re.sub(r"\b(fy\s*\d{2,4}|v\s*\d+(\s*\d+)?|\d{4})\b\s*$", "", full).strip()
    if trimmed and trimmed != full:
        forms.append(trimmed)
    return [f for f in forms if len(f) >= MIN_TITLE_CHARS]


@dataclass
class DocumentIndex:
    """Who owns which identifier, built from the corpus in front of us."""

    #: code -> document id, only where exactly ONE document claims it.
    codes: dict[str, uuid.UUID] = field(default_factory=dict)
    #: normalised title form -> document id.
    titles: dict[str, uuid.UUID] = field(default_factory=dict)
    #: Codes claimed by more than one document. Ambiguous, so never matched —
    #: reported so the ambiguity is visible rather than silently resolved.
    contested: set[str] = field(default_factory=set)


@dataclass
class Reference:
    """One document citing another, with the sentence that says so."""

    from_doc: uuid.UUID
    to_doc: uuid.UUID | None
    passage_id: uuid.UUID
    matched: str
    how: str                 # "code" | "title"
    quote: str
    dangling_code: str | None = None


def build_index(docs: list[Any], header_passages: dict[uuid.UUID, list[str]]) -> DocumentIndex:
    """Which document owns which code and title.

    `header_passages` is {document id: [text of its opening passages]}. A code is
    OWNED where a document states it at the top; contested codes are dropped,
    because a citation that could point at either of two documents points at
    neither with any confidence.
    """
    idx = DocumentIndex()
    claims: dict[str, set[uuid.UUID]] = {}
    for d in docs:
        for text in header_passages.get(d.id, []):
            for code in _CODE_RE.findall(text or ""):
                claims.setdefault(code.upper(), set()).add(d.id)
    for code, owners in claims.items():
        if len(owners) == 1:
            idx.codes[code] = next(iter(owners))
        else:
            idx.contested.add(code)

    for d in docs:
        for form in _title_forms(d.title or ""):
            # A title claimed twice is as useless as a contested code.
            if form in idx.titles and idx.titles[form] != d.id:
                idx.titles.pop(form, None)
                continue
            idx.titles[form] = d.id
    return idx


def find_references(
    docs: list[Any], passages: list[Any], index: DocumentIndex
) -> list[Reference]:
    """Every citation the text actually makes.

    `passages` rows need `id`, `document_concept_id`, `ordinal` and `text`.
    A document never cites itself, and one pair is reported once per passage
    that evidences it — the same sentence twice is one citation, two different
    sentences are two pieces of evidence for the same link.
    """
    header_ordinals = {d.id: HEADER_PASSAGES for d in docs}
    out: list[Reference] = []
    seen: set[tuple[uuid.UUID, uuid.UUID | None, str]] = set()

    for p in passages:
        src = p.document_concept_id
        text = p.text or ""
        in_header = (p.ordinal or 0) < header_ordinals.get(src, HEADER_PASSAGES)

        for raw in _CODE_RE.findall(text):
            code = raw.upper()
            owner = index.codes.get(code)
            if owner == src:
                continue                      # its own reference
            if owner is None:
                # A code nobody in this estate owns. Recorded, never invented.
                if in_header:
                    continue                  # a document's own unmatched header code
                key = (src, None, code)
                if key in seen:
                    continue
                seen.add(key)
                out.append(Reference(src, None, p.id, code, "code",
                                     _sentence_around(text, raw), dangling_code=code))
                continue
            key = (src, owner, code)
            if key in seen:
                continue
            seen.add(key)
            out.append(Reference(src, owner, p.id, code, "code",
                                 _sentence_around(text, raw)))

        hay = _norm(text)
        for form, owner in index.titles.items():
            if owner == src or form not in hay:
                continue
            key = (src, owner, form)
            if key in seen:
                continue
            seen.add(key)
            out.append(Reference(src, owner, p.id, form, "title",
                                 _sentence_around(text, form, normalised=True)))
    return out


def _sentence_around(text: str, needle: str, *, normalised: bool = False) -> str:
    """The sentence the match sits in, so the link carries its own evidence.

    Falls back to a window when no sentence boundary is nearby — a table row
    flattened into `Row: Column = value` has no full stop of its own.
    """
    hay = _norm(text) if normalised else text
    i = hay.find(needle if normalised else needle)
    if i < 0:
        return text[:240]
    if normalised:
        # Map back approximately: the normalised index is close enough for a
        # window, and an exact remap would be more machinery than the value.
        i = min(i, max(0, len(text) - 1))
    start = max(0, text.rfind(".", 0, i) + 1)
    end = text.find(".", i)
    end = len(text) if end < 0 else end + 1
    out = text[start:end].strip()
    return out[:400] if out else text[max(0, i - 120): i + 120].strip()[:400]


def write_links(
    scoped: "TenantSession",
    *,
    lake_id: uuid.UUID,
    product_id: uuid.UUID | None,
    actor: Any,
) -> dict[str, Any]:
    """Find and write this product's document citations. Idempotent.

    Returns what it did, including the dangling references, because a run that
    connected four documents and could not place two more has said something
    useful about the estate and should not report only the four.
    """
    from . import repository  # noqa: PLC0415

    docs = scoped.session.execute(
        sqltext(
            """
            SELECT c.id, c.title
              FROM helix_concepts c
              JOIN helix_node_type_registry nt ON nt.id = c.node_type_id
             WHERE c.org_id = :org AND c.recorded_to IS NULL
               AND nt.key = 'Document'
               AND c.product_id IS NOT DISTINCT FROM :p
            """
        ),
        {"org": scoped.org_id, "p": product_id},
    ).all()
    if len(docs) < 2:
        return {"documents": len(docs), "written": 0, "dangling": 0,
                "note": "fewer than two documents — nothing to link"}

    passages = scoped.session.execute(
        sqltext(
            """
            SELECT p.id, p.document_concept_id, p.ordinal, p.text
              FROM helix_passages p
             WHERE p.org_id = :org
               AND p.document_concept_id = ANY(:ids)
             ORDER BY p.document_concept_id, p.ordinal
            """
        ),
        {"org": scoped.org_id, "ids": [d.id for d in docs]},
    ).all()

    headers: dict[uuid.UUID, list[str]] = {}
    for p in passages:
        if (p.ordinal or 0) < HEADER_PASSAGES:
            headers.setdefault(p.document_concept_id, []).append(p.text or "")

    index = build_index(docs, headers)
    refs = find_references(docs, passages, index)

    # WHAT IS ALREADY DRAWN. Checked explicitly rather than left to the
    # database, because `ON CONFLICT DO NOTHING` on `uq_helix_edges_natural`
    # cannot fire here: the index includes `effective_from`, these edges leave
    # it NULL, and NULLs never collide. Re-running this — which a re-accept
    # does — therefore wrote a second copy of every link, and the reference
    # product ended with ten citations where the corpus states five.
    existing = {
        # `src_id` / `dst_id`, NEVER `f` / `t`. `Row.t` is SQLAlchemy's own
        # tuple accessor, so an alias called `t` is shadowed by the library and
        # `row.t` silently returns the whole Row instead of the column. Every
        # pair then compared unequal, the guard matched nothing, and each run
        # wrote another copy of every link — five, then ten, then fifteen. It
        # emitted a deprecation warning and no error.
        (row.src_id, row.dst_id)
        for row in scoped.session.execute(
            sqltext(
                """
                SELECT e.from_concept_id AS src_id, e.to_concept_id AS dst_id
                  FROM helix_edges e
                  JOIN helix_edge_type_registry et ON et.id = e.edge_type_id
                 WHERE e.org_id = :org AND e.recorded_to IS NULL
                   AND et.key = 'cites'
                   AND e.product_id IS NOT DISTINCT FROM :p
                """
            ),
            {"org": scoped.org_id, "p": product_id},
        ).all()
    }

    written = 0
    skipped_existing = 0
    seen_pairs: set[tuple[uuid.UUID, uuid.UUID]] = set()
    dangling: list[dict[str, Any]] = []
    for r in refs:
        if r.to_doc is None:
            dangling.append({"from": str(r.from_doc), "code": r.dangling_code,
                             "quote": r.quote[:200]})
            continue
        pair = (r.from_doc, r.to_doc)
        if pair in existing or pair in seen_pairs:
            # One link per pair, however many sentences evidence it. Two
            # passages naming the same policy are two pieces of evidence for
            # one citation, not two citations.
            skipped_existing += 1
            continue
        seen_pairs.add(pair)
        ok = repository.write_edge(
            scoped,
            lake_id=lake_id,
            product_id=product_id,
            from_id=r.from_doc,
            to_id=r.to_doc,
            edge_type="cites",
            actor=actor,
            properties={
                "matched": r.matched,
                "how": r.how,
                "passage_id": str(r.passage_id),
                "quote": r.quote,
                "proposed_by": "document-links",
            },
            # DETERMINISTIC, so it is asserted rather than proposed — but the
            # AUTHOR is the machine, and `provenance` says so.
            #
            # `inferred_by_rule` NAMES THE SIGNAL, not just the producer. The
            # schema requires an inferred edge to name its rule
            # (`ck_helix_edges_inference_names_its_rule`) and it is right to:
            # a reviewer looking at a link needs to know whether it came from a
            # reference code the document states or from its title appearing in
            # prose, because those are different strengths of evidence and the
            # second is the one worth doubting.
            provenance="inferred",
            inferred_by_rule=f"document_links:{r.how}",
            state_override="accepted",
            confidence=1.0 if r.how == "code" else 0.8,
        )
        written += 1 if ok else 0

    return {
        "documents": len(docs),
        "written": written,
        "already_present": skipped_existing,
        "dangling": len(dangling),
        "dangling_detail": dangling[:20],
        "contested_codes": sorted(index.contested),
    }


def reachable(
    scoped: "TenantSession",
    *,
    start: uuid.UUID,
    max_depth: int = 6,
    product_id: uuid.UUID | None = None,
) -> list[dict[str, Any]]:
    """Every document reachable from `start` by citation, with its shortest path.

    A recursive closure rather than repeated neighbour lookups, because the
    question people actually ask is transitive: the handbook cites the
    performance framework, which cites the compensation policy, and a question
    about a rating's effect on pay needs all three.

    CYCLES TERMINATE. Policies cite each other both ways as a matter of course,
    and a traversal that does not carry its own path revisits them for ever —
    `NOT c.id = ANY(path)` is what makes this safe to run on real corpora rather
    than on a tree somebody hoped for.

    Shortest path wins: `DISTINCT ON (id) ... ORDER BY depth` keeps the first
    time a document is reached, so "two hops away" means two, not "reachable by
    some route of length two or more".
    """
    rows = scoped.session.execute(
        sqltext(
            """
            WITH RECURSIVE walk AS (
                -- `CAST(... AS uuid)`, never `:start::uuid`. SQLAlchemy's
                -- `text()` does not parse the `::` form as a bound parameter —
                -- it reads `:start` then two stray colons — so the statement
                -- reached PostgreSQL with the parameter missing entirely. And
                -- casting EVERY occurrence is the repo's own rule: a parameter
                -- referenced in two type contexts deduces two types and is
                -- refused at execution.
                SELECT CAST(:start AS uuid) AS id, 0 AS depth,
                       ARRAY[CAST(:start AS uuid)] AS path
                UNION ALL
                SELECT e.to_concept_id, w.depth + 1, w.path || e.to_concept_id
                  FROM walk w
                  JOIN helix_edges e
                    ON e.from_concept_id = w.id
                   AND e.recorded_to IS NULL
                   AND e.org_id = :org
                   AND (CAST(:p AS uuid) IS NULL
                        OR e.product_id = CAST(:p AS uuid))
                  JOIN helix_edge_type_registry et
                    ON et.id = e.edge_type_id AND et.key = 'cites'
                 WHERE w.depth < :depth
                   AND NOT e.to_concept_id = ANY(w.path)
            )
            SELECT DISTINCT ON (w.id) w.id, w.depth, w.path, c.title
              FROM walk w
              JOIN helix_concepts c ON c.id = w.id AND c.recorded_to IS NULL
             WHERE w.depth > 0
             ORDER BY w.id, w.depth
            """
        ),
        {"start": start, "org": scoped.org_id, "p": product_id, "depth": max_depth},
    ).all()
    out = [
        {"id": str(r.id), "title": r.title, "hops": r.depth,
         "path": [str(x) for x in r.path]}
        for r in rows
    ]
    out.sort(key=lambda x: (x["hops"], x["title"] or ""))
    return out
