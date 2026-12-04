"""Reading and writing terminology — the labels retrieval actually matches on.

Every alias the platform has ever produced went into `frontmatter` as an
untyped array, and **nothing read it**. So the ontology engine proposed aliases,
a steward typed synonyms into a chip field, and a search for either found
nothing — the vocabulary existed and did not work.

Three rules the shape encodes:

* **A deprecated term still matches.** Somebody searching last year's name must
  reach this year's concept; refusing to match it is how a rename becomes a
  silent hole in retrieval. It is never returned as a *label*, which is what
  makes the retirement real.
* **Approval gates DISPLAY, not matching.** A proposed alternate is a
  suggestion, and suggesting is not asserting — but a machine-proposed term
  that also cannot be searched helps nobody, so `state` controls what is shown
  rather than what is found.
* **Language is not optional.** An untagged label in a multilingual lake cannot
  be ranked, and "unknown language" is a state that spreads through every
  downstream comparison.
"""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING, Any

from sqlalchemy import text as sqltext

if TYPE_CHECKING:  # pragma: no cover
    from ..db.session import TenantSession

#: Kinds that may be shown as a name for the thing. `deprecated` matches and is
#: never displayed; `acronym` is displayed beside a label, never instead of it.
DISPLAY_KINDS = ("preferred", "alternate")


def add(
    scoped: "TenantSession",
    *,
    lake_id: uuid.UUID,
    product_id: uuid.UUID | None,
    concept_id: uuid.UUID,
    term: str,
    kind: str = "alternate",
    language: str = "en",
    source: str = "steward",
    notation: str | None = None,
    approved_by: uuid.UUID | None = None,
) -> uuid.UUID | None:
    """Record one label. Returns None when this spelling is already known.

    `ON CONFLICT DO NOTHING` rather than an update: a term already present may
    have been approved, edited or deprecated by a human, and a re-run of the
    engine that silently reset it would undo that decision without a trace.
    """
    if not (term or "").strip():
        return None

    return scoped.session.execute(
        sqltext(
            """
            INSERT INTO helix_terms
                (org_id, lake_id, product_id, concept_id, term, kind, language,
                 notation, source, state, approved_by, approved_at)
            -- CAST on every use of the approver parameter: it appears in an
            -- IS NULL test, a uuid column and two CASE arms, and PostgreSQL
            -- refuses to deduce one type across them.
            --
            -- The parameter names are NOT written in this comment. SQLAlchemy
            -- parses a colon-prefixed name anywhere in the string, comments
            -- included, so naming one here mints a bind parameter nothing
            -- supplies and the statement fails before it reaches the database.
            VALUES (:org, :lake, :pid, :cid, :term, :kind, :lang, :notation,
                    :source,
                    CASE WHEN CAST(:by AS uuid) IS NULL THEN 'proposed'
                         ELSE 'approved' END,
                    CAST(:by AS uuid),
                    CASE WHEN CAST(:by AS uuid) IS NULL THEN NULL ELSE now() END)
            ON CONFLICT DO NOTHING
            RETURNING id
            """
        ),
        {
            "org": scoped.org_id, "lake": lake_id, "pid": product_id,
            "cid": concept_id, "term": term.strip(), "kind": kind,
            "lang": language, "notation": notation, "source": source,
            "by": approved_by,
        },
    ).scalar()


def labels_for(
    scoped: "TenantSession", *, concept_id: uuid.UUID, language: str | None = None
) -> dict[str, list[str]]:
    """What this concept may be CALLED, grouped by kind.

    Deprecated terms are returned under their own key rather than mixed in, so
    a caller rendering a name cannot show one by accident — the grouping is the
    guard.
    """
    rows = scoped.session.execute(
        sqltext(
            """
            SELECT term, kind, language FROM helix_terms
             WHERE org_id = :org AND concept_id = :cid AND state = 'approved'
               AND (CAST(:lang AS text) IS NULL OR language = CAST(:lang AS text))
             ORDER BY kind, term
            """
        ),
        {"org": scoped.org_id, "cid": concept_id, "lang": language},
    ).all()

    out: dict[str, list[str]] = {}
    for r in rows:
        out.setdefault(r.kind, []).append(r.term)
    return out


def concepts_for_terms(
    scoped: "TenantSession",
    *,
    lake_id: uuid.UUID,
    product_id: uuid.UUID | None,
    terms: list[str],
) -> list[dict[str, Any]]:
    """Which concepts these words name — the lexical seed's other half.

    Matches EVERY kind including `deprecated`, and says which kind matched. A
    caller can then rank an old name below a current one while still finding
    it, which is the behaviour a rename needs: the search works, and the result
    can say the term is retired.

    Approval is deliberately not required for MATCHING. A proposed alternate
    the engine found is still a real thing people call it; refusing to search
    it until somebody clicks approve means the queue depth decides whether
    search works.
    """
    if not terms:
        return []

    rows = scoped.session.execute(
        sqltext(
            """
            SELECT DISTINCT t.concept_id, t.term, t.kind, t.state, c.title
              FROM helix_terms t
              JOIN helix_concepts c
                ON c.id = t.concept_id AND c.org_id = t.org_id
               AND c.recorded_to IS NULL
             WHERE t.org_id = :org AND t.lake_id = :lake
               AND t.product_id IS NOT DISTINCT FROM :pid
               AND t.state <> 'rejected'
               AND lower(t.term) = ANY(:terms)
            """
        ),
        {
            "org": scoped.org_id, "lake": lake_id, "pid": product_id,
            "terms": [t.lower().strip() for t in terms if t and t.strip()],
        },
    ).all()

    return [
        {
            "concept_id": r.concept_id, "title": r.title,
            "matched": r.term, "kind": r.kind, "state": r.state,
            # Said explicitly so a caller can label the result rather than
            # silently returning the current name for a term nobody uses.
            "retired": r.kind == "deprecated",
        }
        for r in rows
    ]


def backfill_from_frontmatter(
    scoped: "TenantSession", *, lake_id: uuid.UUID, product_id: uuid.UUID | None
) -> dict[str, int]:
    """Promote the aliases already sitting in frontmatter into real terms.

    Both producers wrote to `frontmatter` and neither had a reader, so this is
    the first time either becomes searchable. Idempotent — the unique index on
    the spelling means a second run adds nothing.
    """
    rows = scoped.session.execute(
        sqltext(
            """
            SELECT id, title, frontmatter FROM helix_concepts
             WHERE org_id = :org AND lake_id = :lake
               AND product_id IS NOT DISTINCT FROM :pid
               AND recorded_to IS NULL
               AND (jsonb_typeof(frontmatter->'aliases') = 'array'
                 OR jsonb_typeof(frontmatter->'synonyms') = 'array')
            """
        ),
        {"org": scoped.org_id, "lake": lake_id, "pid": product_id},
    ).all()

    out = {"concepts": 0, "terms": 0, "preferred": 0}
    for r in rows:
        fm = r.frontmatter or {}
        added = 0

        # The title is the preferred label. Recorded rather than assumed, so a
        # consumer reading `helix_terms` alone sees the whole vocabulary
        # instead of everything except the main name.
        if r.title and add(
            scoped, lake_id=lake_id, product_id=product_id, concept_id=r.id,
            term=r.title, kind="preferred", source="backfill",
        ):
            out["preferred"] += 1
            added += 1

        for key in ("aliases", "synonyms"):
            for term in (fm.get(key) or []):
                if isinstance(term, str) and add(
                    scoped, lake_id=lake_id, product_id=product_id,
                    concept_id=r.id, term=term, kind="alternate",
                    source="backfill",
                ):
                    added += 1

        if added:
            out["concepts"] += 1
            out["terms"] += added
    return out
