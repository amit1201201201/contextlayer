"""Seeding — three implementations behind one protocol.

**Seeding is not retrieval.** Every step after the seed is identical across
approaches: the same edge walk, the same ``always_include`` block, the same
version filter, the same governed SQL, the same attestation. **The parts that
make an answer *correct* do not change — only the entry point does.**

That is why lexical-first is defensible rather than a compromise. And the graph
is forgiving of imperfect seeding in a way a vector store is not: for *"are we
losing our best engineers?"*, lexical misses ``Regretted Attrition`` entirely —
but it hits ``Employee`` from "engineers", and two hops reaches the attrition
metrics through ``measures`` edges. **A partial hit recovers. A vector miss
returns nothing at all.**

The ruling: build lexical, instrument it, add vector only if the evaluation
suite shows a recall gap that matters. All three ship here so that switching is
a configuration change per lake — which also makes an A/B possible without a
deploy.
"""
from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from typing import Any, Protocol, Sequence

from sqlalchemy import text as sqltext

from ..db.session import TenantSession
from ..graph.asof import TemporalCoordinate, temporal_sql


@dataclass
class Seed:
    """One seed, with **why** it was found.

    ``why`` is not diagnostics. Retrieval that cannot explain itself cannot be
    tuned, and a steward who can see that *"churn"* found *"attrition"* because
    they approved that ``synonym_of`` edge has something an embedding can never
    offer: an auditable reason.
    """

    concept_id: uuid.UUID
    score: float
    why: dict[str, Any] = field(default_factory=dict)
    seed_reason: str = "lexical"


class Seeder(Protocol):
    """One method. Selected per lake by configuration."""

    name: str

    def seed(
        self,
        scoped: TenantSession,
        *,
        query: str,
        lake_id: uuid.UUID,
        coord: TemporalCoordinate,
        limit: int = 8,
        product_id: uuid.UUID | None = None,
    ) -> list[Seed]: ...


# --------------------------------------------------------------------------- #
#  Glossary expansion — what replaces what embeddings would do
# --------------------------------------------------------------------------- #
def expand_query(
    scoped: TenantSession, *, query: str, lake_id: uuid.UUID,
    product_id: uuid.UUID | None = None,
    coord: TemporalCoordinate | None = None,
) -> tuple[list[str], list[dict[str, Any]]]:
    """Expand through ``synonym_of`` — **one hop only, and only that edge**.

    Expanding transitively drifts the query: A is a synonym of B, B of C, and
    three hops later you are searching for something nobody asked about.

    This is also the part a generic vector store cannot match, because in a
    given business *"churn"* may deliberately **not** mean *"attrition"* — and
    the glossary can say so. A statistical model will always think they are
    close.
    """
    terms = [t for t in _tokenise(query) if len(t) > 2]
    if not terms:
        return [], []

    # F13. This read live regardless of the coordinate, so a pinned consumer's
    # question was expanded through TODAY's synonyms — the vocabulary moving
    # under a frozen version is the same defect as the concepts moving, one
    # step earlier in the pipeline.
    coord = coord or TemporalCoordinate.live()
    src_t, src_p = temporal_sql("src", coord)
    tgt_t, tgt_p = temporal_sql("tgt", coord)
    e_t, e_p = temporal_sql("e", coord, kind="edge")

    rows = scoped.session.execute(
        sqltext(
            """
            SELECT src.title AS from_title, tgt.title AS to_title,
                   tgt.id AS to_id, e.id AS edge_id
            FROM helix_edges e
            JOIN helix_edge_type_registry et ON et.id = e.edge_type_id
            JOIN helix_concepts src ON src.id = e.from_concept_id AND {src_t}
            JOIN helix_concepts tgt ON tgt.id = e.to_concept_id AND {tgt_t}
            WHERE e.lake_id = :lake
              AND e.product_id IS NOT DISTINCT FROM :pid
              AND et.key = 'synonym_of'
              AND {e_t} AND e.proposal_state = 'accepted'
              AND lower(src.title) = ANY(:terms)
            """.format(src_t=src_t, tgt_t=tgt_t, e_t=e_t)
        ),
        {"lake": lake_id, "pid": product_id, "terms": terms,
         **src_p, **tgt_p, **e_p},
    ).all()

    expansions: list[dict[str, Any]] = []
    extra: list[str] = []

    # THE OTHER HALF OF THE VOCABULARY, and until now it did not exist here.
    #
    # This matched only `synonym_of` EDGES — a relationship between two
    # concepts, which is the right structure for "churn is not attrition" and
    # the wrong one for "people also call this X". Every alias the ontology
    # engine proposed and every synonym a steward typed went into concept
    # frontmatter, which nothing read, so searching for what a thing is
    # commonly called found nothing at all.
    #
    # `helix_terms` is that vocabulary as rows. A DEPRECATED term matches too:
    # somebody searching last year's name must reach this year's concept, and
    # the expansion says the term is retired rather than silently answering
    # under a name nobody uses any more.
    from ..ontology import terms as term_index  # noqa: PLC0415

    for hit in term_index.concepts_for_terms(
        scoped, lake_id=lake_id, product_id=product_id, terms=terms
    ):
        if not hit.get("title"):
            continue
        extra.append(str(hit["title"]).lower())
        expansions.append({
            "from": hit["matched"],
            "to": hit["title"],
            "via": f"term:{hit['kind']}",
            "explain": (
                f"'{hit['matched']}' is a retired name for '{hit['title']}'."
                if hit["retired"] else
                f"'{hit['matched']}' is recorded as {hit['kind']} for "
                f"'{hit['title']}'."
            ),
            "retired": hit["retired"],
        })
    for r in rows:
        if r.to_title:
            extra.append(r.to_title.lower())
            expansions.append(
                {
                    "from": r.from_title, "to": r.to_title,
                    "via": "synonym_of", "edge_id": str(r.edge_id),
                    # The auditability an embedding cannot offer: a steward
                    # approved this edge, and the answer can say so.
                    "explain": (
                        f"'{r.from_title}' was expanded to '{r.to_title}' because "
                        "a steward approved that synonym."
                    ),
                }
            )
    return extra, expansions


def record_coverage_gap(
    scoped: TenantSession,
    *,
    lake_id: uuid.UUID,
    query: str,
    unmatched: list[str],
    product_id: uuid.UUID | None = None,
) -> None:
    """An unmatched term with no glossary entry is a **coverage signal**.

    *"People are asking about X and we have no concept for it."* That is the
    unknown-unknown nobody files a ticket about, and it is free to capture here.
    """
    if not unmatched:
        return
    scoped.session.execute(
        sqltext(
            """
            INSERT INTO helix_review_queue_items
              (id, org_id, lake_id, product_id, kind, dedupe_key, title, summary,
               origin_signal, channel, evidence_refs, confidence, state, data_class)
            VALUES (:id, :org, :lake, :pid, 'improvement_proposal', :dedupe, :title,
                    :summary, 'coverage_gap', 'concept_draft',
                    CAST(:ev AS jsonb), 0.4, 'open', 'operational_metadata')
            ON CONFLICT DO NOTHING
            """
        ),
        {
            "id": uuid.uuid4(), "org": scoped.org_id, "lake": lake_id,
            "pid": product_id,
            # The key is built from QUERY TERMS, which are identical across
            # products asking the same question -- so without the layer in it,
            # ON CONFLICT DO NOTHING silently dropped the second product's
            # coverage signal.
            "dedupe": f"coverage:{product_id or ''}:{','.join(sorted(unmatched)[:3])}",
            "title": f"No concept matches: {', '.join(sorted(unmatched)[:3])}",
            "summary": (
                "A question used these terms and nothing in the lake matched them, "
                "with no glossary entry to expand through. Either the concept is "
                "missing, or a synonym needs approving."
            ),
            "ev": __import__("json").dumps({"query": query, "unmatched": unmatched}),
        },
    )


# --------------------------------------------------------------------------- #
#  1 · Lexical — the ruled default
# --------------------------------------------------------------------------- #
class LexicalSeeder:
    """Weighted full-text plus trigram, with glossary expansion.

    No external call in the hot path at all. That is worth more than the ~140 ms
    average saving suggests: embedding the question is a network call to a
    provider, external calls have **fat tails**, and a p99 of 500 ms is
    unremarkable. Removing one external dependency from the hot path of every
    single question beats the mean.
    """

    name = "lexical"

    def seed(
        self,
        scoped: TenantSession,
        *,
        query: str,
        lake_id: uuid.UUID,
        coord: TemporalCoordinate,
        limit: int = 8,
        product_id: uuid.UUID | None = None,
    ) -> list[Seed]:
        temporal, tparams = temporal_sql("c", coord)

        extra_terms, expansions = expand_query(
            scoped, query=query, lake_id=lake_id, product_id=product_id, coord=coord
        )
        tsquery = _or_tsquery(query, extra_terms)
        if not tsquery:
            return []

        rows = scoped.session.execute(
            sqltext(
                f"""
                SELECT c.id, c.title, c.path,
                       ts_rank_cd(c.search_tsv, to_tsquery('english', :q)) AS fts,
                       GREATEST(
                         similarity(coalesce(c.title, ''), :raw),
                         similarity(c.path, :raw)
                       ) AS trgm
                FROM helix_concepts c
                WHERE c.lake_id = :lake
                  AND (c.product_id = :pid OR c.product_id IS NULL)
                  AND c.lifecycle <> 'retired'
                  AND {temporal}
                  AND (
                        c.search_tsv @@ to_tsquery('english', :q)
                     OR similarity(coalesce(c.title, ''), :raw) > 0.28
                  )
                ORDER BY (
                    ts_rank_cd(c.search_tsv, to_tsquery('english', :q)) * 2.0
                    + GREATEST(similarity(coalesce(c.title, ''), :raw),
                               similarity(c.path, :raw))
                ) DESC
                LIMIT :lim
                """
            ),
            {"lake": lake_id, "pid": product_id, "q": tsquery, "raw": query,
             "lim": limit, **tparams},
        ).all()

        matched_titles = {(r.title or "").lower() for r in rows}
        unmatched = [
            t for t in _tokenise(query)
            if len(t) > 3 and not any(t in title for title in matched_titles)
        ]
        if unmatched:
            record_coverage_gap(
                scoped, lake_id=lake_id, query=query, unmatched=unmatched,
                product_id=product_id,
            )

        seeds: list[Seed] = []
        for r in rows:
            fired = [e for e in expansions if e["to"].lower() in (r.title or "").lower()]
            seeds.append(
                Seed(
                    concept_id=r.id,
                    score=round(float(r.fts or 0) * 2.0 + float(r.trgm or 0), 4),
                    why={
                        "fts_rank": round(float(r.fts or 0), 4),
                        "trigram": round(float(r.trgm or 0), 4),
                        "matched": r.title,
                        "expansions_fired": fired,
                    },
                    seed_reason="lexical",
                )
            )
        return seeds


# --------------------------------------------------------------------------- #
#  2 · Vector — the measured upgrade, not the default
# --------------------------------------------------------------------------- #
class VectorSeeder:
    """ANN over ``node`` **and ``neighborhood``** embeddings.

    The neighbourhood scope is what makes this worth having: it embeds the
    concept plus its depth-1 neighbours' titles and types, so *"bonus payouts"*
    can seed a table whose own text never says "bonus". A node-only vector index
    misses exactly the cases a lexical index also misses, which is why adding
    one without neighbourhood scope rarely moves recall.
    """

    name = "vector"

    def __init__(self, embed_fn=None) -> None:
        #: Injected. Goes through the platform model-service, never a provider
        #: SDK -- the portability interface is the point.
        self._embed = embed_fn

    def seed(
        self,
        scoped: TenantSession,
        *,
        query: str,
        lake_id: uuid.UUID,
        coord: TemporalCoordinate,
        limit: int = 8,
        product_id: uuid.UUID | None = None,
    ) -> list[Seed]:
        if self._embed is None:
            return []
        vector = self._embed(query)
        if vector is None:
            return []

        # THE COLUMN THE QUERY VECTOR CAN ACTUALLY BE COMPARED AGAINST.
        #
        # Widths are partitioned across columns (migration 0077), because
        # `halfvec` is fixed-width and a 1536 vector and a 2048 vector are not
        # comparable. Searching the wrong one does not error -- pgvector would
        # refuse the operator, or worse the column would be empty and the query
        # would return nothing while looking perfectly healthy.
        #
        # Resolved from the vector in hand rather than from a setting, so the
        # search always matches whatever the bound model just produced.
        from ..db.types import embedding_column  # noqa: PLC0415

        try:
            column = embedding_column(len(vector))
        except ValueError:
            # A width with no column cannot have been written, so nothing can
            # match it. Empty is the truthful answer; the caller falls back to
            # lexical seeding exactly as it does when no model is bound.
            return []

        rows = scoped.session.execute(
            sqltext(
                f"""
                -- halfvec, matching the column type as of migration 0009.
                --
                -- Casting to `vector` here also works — pgvector widens, and
                -- EXPLAIN confirms the HNSW index is still chosen either way.
                -- Matching the column is nonetheless right: it avoids a
                -- per-row conversion, and a cast that disagrees with the
                -- column is the kind of thing that stops being harmless the
                -- next time the column type moves.
                SELECT e.concept_id, e.scope,
                       1 - (e.{column} <=> CAST(:v AS halfvec)) AS sim
                FROM helix_concept_embeddings e
                JOIN helix_concepts c ON c.id = e.concept_id AND c.recorded_to IS NULL
                WHERE e.lake_id = :lake
                  AND (e.product_id = :pid OR e.product_id IS NULL)
                  AND e.recorded_to IS NULL
                  AND c.lifecycle <> 'retired'
                  AND e.{column} IS NOT NULL
                ORDER BY e.{column} <=> CAST(:v AS halfvec)
                LIMIT :lim
                """
            ),
            {"lake": lake_id, "pid": product_id, "v": str(list(vector)), "lim": limit},
        ).all()

        return [
            Seed(
                concept_id=r.concept_id, score=round(float(r.sim), 4),
                why={"cosine_similarity": round(float(r.sim), 4), "scope": r.scope},
                seed_reason="semantic",
            )
            for r in rows
        ]


# --------------------------------------------------------------------------- #
#  3 · Hybrid — reciprocal rank fusion
# --------------------------------------------------------------------------- #
class HybridSeeder:
    """Lexical and vector, fused by reciprocal rank.

    RRF rather than score blending, because the two arms produce scores on
    incomparable scales — a ``ts_rank_cd`` of 0.4 and a cosine similarity of 0.4
    mean nothing alike, and averaging them silently favours whichever happens to
    run hotter.

    Also supports the **fallback** shape, which is the better upgrade path than
    always-on hybrid: run lexical first, and embed the question only if fewer
    than *N* seeds clear a confidence threshold. Hard questions pay the 150 ms;
    the common path never does.
    """

    name = "hybrid"

    def __init__(self, embed_fn=None, *, fallback_only: bool = False, min_seeds: int = 3) -> None:
        self._lexical = LexicalSeeder()
        self._vector = VectorSeeder(embed_fn)
        self._fallback_only = fallback_only
        self._min_seeds = min_seeds

    def seed(
        self,
        scoped: TenantSession,
        *,
        query: str,
        lake_id: uuid.UUID,
        coord: TemporalCoordinate,
        limit: int = 8,
        product_id: uuid.UUID | None = None,
    ) -> list[Seed]:
        lexical = self._lexical.seed(
            scoped, query=query, lake_id=lake_id, coord=coord, limit=limit * 3,
            product_id=product_id,
        )

        if self._fallback_only and len(lexical) >= self._min_seeds:
            return lexical[:limit]

        semantic = self._vector.seed(
            scoped, query=query, lake_id=lake_id, coord=coord, limit=limit * 3,
            product_id=product_id,
        )

        fused: dict[uuid.UUID, dict[str, Any]] = {}
        for rank, s in enumerate(lexical, start=1):
            fused.setdefault(s.concept_id, {"score": 0.0, "why": {}, "arms": []})
            fused[s.concept_id]["score"] += 1.0 / (60 + rank)
            fused[s.concept_id]["why"]["lexical"] = s.why
            fused[s.concept_id]["arms"].append("lexical")

        for rank, s in enumerate(semantic, start=1):
            fused.setdefault(s.concept_id, {"score": 0.0, "why": {}, "arms": []})
            fused[s.concept_id]["score"] += 1.0 / (60 + rank)
            fused[s.concept_id]["why"]["semantic"] = s.why
            fused[s.concept_id]["arms"].append("semantic")

        ordered = sorted(fused.items(), key=lambda kv: -kv[1]["score"])[:limit]
        return [
            Seed(
                concept_id=cid,
                score=round(data["score"], 6),
                why=data["why"],
                seed_reason="both" if len(data["arms"]) > 1 else data["arms"][0],
            )
            for cid, data in ordered
        ]


SEEDERS: dict[str, type] = {
    "lexical": LexicalSeeder,
    "vector": VectorSeeder,
    "hybrid": HybridSeeder,
}


def get_seeder(scoped: TenantSession, *, lake_id: uuid.UUID, embed_fn=None) -> Seeder:
    """Resolve the seeder **from the lake's configuration**.

    Per lake rather than per deployment, so one tenant can be switched for an
    A/B without a deploy — which is what makes the "measure, then decide" ruling
    actionable rather than aspirational.
    """
    row = scoped.session.execute(
        sqltext("SELECT seeder FROM helix_lake_retrieval_config WHERE lake_id = :l"),
        {"l": lake_id},
    ).first()
    name = (row.seeder if row else "lexical") or "lexical"

    if name == "lexical":
        return LexicalSeeder()

    # Resolve the embedder from the `index.embed` slot when the caller did not
    # supply one — which, until now, was every caller. `embed_fn` remained None
    # all the way to `VectorSeeder`, which returns zero seeds when unfed, so a
    # lake configured for vector search silently produced lexical-quality
    # results with nothing reporting the substitution.
    if embed_fn is None:
        from ..graph.embedding_job import query_embedder

        embed_fn = query_embedder(scoped, lake_id=lake_id)

    if embed_fn is None:
        # Nothing is bound. Fall back to lexical — but say so, rather than
        # returning an empty seed list that reads as "the lake has no matches".
        # A degradation that looks like an absence of data is the worst of both.
        import logging

        logging.getLogger(__name__).warning(
            "lake %s is configured for %r seeding but no model is bound to "
            "index.embed; falling back to lexical", lake_id, name,
        )
        return LexicalSeeder()

    if name == "vector":
        return VectorSeeder(embed_fn)
    return HybridSeeder(embed_fn)


def _tokenise(text: str) -> list[str]:
    import re

    return [t for t in re.findall(r"[a-z0-9]+", (text or "").lower())]


#: Words that carry no discriminating signal in a question. Kept short and
#: obvious rather than a full stoplist: PostgreSQL's dictionary already strips
#: most of them, and an aggressive list here would drop domain words.
_QUESTION_NOISE = frozenset(
    """
    a an the this that these those is are was were be been being do does did
    can could shall should will would may might must i we you he she it they
    what which who whom whose when where why how and or but if then than of to
    in on at for with about into from by as our my your their its me us them
    tell show give know need want please
    """.split()
)


def _or_tsquery(query: str, extra_terms: list[str]) -> str:
    """Build an **OR** tsquery from a natural-language question.

    This is the difference between a seeder that works and one that never
    matches anything. ``websearch_to_tsquery`` and ``plainto_tsquery`` both
    **AND** unquoted terms, so *"Can we hold this month's payroll run while
    finance reconciles?"* becomes a query requiring **every** word to appear in
    one concept — which no concept ever satisfies. The seeder returns nothing,
    the walk has no seeds, and constraint completeness has nothing to attach to.

    The failure is silent and looks like "the lake has no relevant content",
    which is why it is worth a paragraph.

    OR-joining and letting ``ts_rank_cd`` sort by how many terms matched gives
    the behaviour a question actually needs: partial matches rank lower rather
    than vanishing. That also feeds the property the graph relies on — **a
    partial hit recovers**, because two hops from a weakly-matched entity still
    reaches the right rules.
    """
    import re

    terms = [
        t for t in _tokenise(query)
        if len(t) > 2 and t not in _QUESTION_NOISE
    ]
    terms.extend(t for t in extra_terms if t and len(t) > 2)

    seen: list[str] = []
    for t in terms:
        safe = re.sub(r"[^a-z0-9]", "", t)
        if safe and safe not in seen:
            seen.append(safe)

    return " | ".join(seen)
