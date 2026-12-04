"""The retrieval pipeline — the path a question actually takes.

Deliberately unglamorous: one search, two indexed ``SELECT``s, a date filter, an
attachment pass, an assembly step. The "graph traversal" everybody worries about
**is two indexed selects**, because stewards curated the links and questions
resolve in two to three hops by design.

The hop budget is a **contract enforced by a test**, not an aspiration, and it
covers only Helix-owned hops. The model call and the source read belong to other
tracks and are excluded on purpose, so a slow model can never mask a slow walk.

Two facts flat similarity search can never reach, and both appear here:

* the **live fact** — an employee's grade is a database row, invisible to
  document retrieval; the ``grounded_in`` edge says where and a governed
  read-only query fetches it in place;
* the **version choice** — which policy was in force is a ``supersedes`` edge,
  a structural signal, not a similarity one.
"""
from __future__ import annotations

import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Sequence

from sqlalchemy import text as sqltext

from ..db.session import TenantSession
from ..graph import api as graph_api
from ..graph.asof import TemporalCoordinate
from .assemble import ContextPackage, assemble, assert_on_egress, build_citation_paths
from .seed import Seed, get_seeder


@dataclass
class RetrievalResult:
    package: ContextPackage
    seeds: list[Seed]
    hop_ms: dict[str, float]
    trace_id: uuid.UUID | None = None
    warnings: list[str] = field(default_factory=list)
    #: The clauses selected from the Document concepts in this package — one row
    #: per passage that actually reached the model, with its section and page
    #: span. Empty when no document was walked. Carried out of retrieval rather
    #: than re-derived by the caller, because the selection happened here and a
    #: second derivation is a second answer to "what did the model read".
    clauses: list[dict[str, Any]] = field(default_factory=list)
    document_reading: dict[str, Any] = field(default_factory=dict)

    def budget_report(self) -> dict[str, Any]:
        total = sum(self.hop_ms.values())
        return {
            "hops": self.hop_ms,
            "helix_owned_total_ms": round(total, 2),
            "note": (
                "Helix-owned hops only. The model call and the governed source "
                "read are excluded so a slow model cannot mask a slow walk."
            ),
        }


def retrieve(
    scoped: TenantSession,
    *,
    question: str,
    lake_id: uuid.UUID,
    coord: TemporalCoordinate | None = None,
    product_id: uuid.UUID | None = None,
    depth: int = 2,
    token_budget: int | None = None,
    include_downstream: bool = False,
    masking: Any | None = None,
    request_id: str | None = None,
    embed_fn=None,
) -> RetrievalResult:
    """Seed → walk → attach → assemble. In that order, always.

    The order is the design. Attachment runs **after** the walk and **before**
    assembly, so the mandatory set is known before anything can be trimmed —
    running it after assembly would mean trimming had already happened.
    """
    coord = coord or TemporalCoordinate.live()
    config = _config(scoped, lake_id)
    token_budget = token_budget or config["token_budget"]
    hop_ms: dict[str, float] = {}

    # ---- 1 · seed ------------------------------------------------------
    started = time.perf_counter()
    seeder = get_seeder(scoped, lake_id=lake_id, embed_fn=embed_fn)
    seeds = seeder.seed(
        scoped, query=question, lake_id=lake_id, coord=coord,
        limit=config["seed_limit"], product_id=product_id,
    )
    hop_ms["seed"] = round((time.perf_counter() - started) * 1000, 2)

    seed_ids = [s.concept_id for s in seeds]
    if not seed_ids:
        # No seeds is not an error. The always_include block still runs on an
        # empty node set and returns nothing, and the caller gets an honest
        # empty package rather than a fabricated one.
        return RetrievalResult(
            package=ContextPackage(items=[], resolved_at=coord.echo()),
            seeds=[], hop_ms=hop_ms,
            warnings=["No concept matched this question. A coverage-gap item was raised."],
        )

    # ---- 2 · walk ------------------------------------------------------
    started = time.perf_counter()
    # THE WALK STAYS OUTBOUND, AND THAT IS A MEASUREMENT, NOT AN OMISSION.
    #
    # Setting `direction="both"` here is a one-line change and it FAILS: five
    # tests in `test_constraint_completeness.py` go red, including
    # `test_pinned_survives_a_hostile_token_budget`. The wider walk pulls in
    # enough extra nodes that under budget pressure the governing rule -- the
    # one thing the package must never lose -- is trimmed out.
    #
    # So the narrow walk is not simply a conservative default that somebody
    # forgot to widen. Widening it trades a guarantee the product makes for
    # reachability it does not yet have room for, and the cost lands on the
    # smallest budgets, which is where correctness matters most.
    #
    # `always_include` compensates for exactly one class of inbound edge (the
    # governing rule). Any other inbound meaning -- a term that defines the
    # subject, a metric that measures it -- is still unreachable, and that gap
    # is real. Closing it needs the budget question answered first: the walk
    # cannot widen until pinned items are structurally incapable of being
    # trimmed, or the frontier is ranked rather than truncated.
    neighborhood = graph_api.neighborhood(
        scoped, lake_id=lake_id, seeds=seed_ids, depth=depth, coord=coord,
        product_id=product_id, max_nodes=config["max_nodes"],
        max_frontier=config["max_frontier"],
    )
    hop_ms["walk"] = round((time.perf_counter() - started) * 1000, 2)

    walked = list(neighborhood.nodes)
    edges = list(neighborhood.edges)

    # ---- 3 · constraint completeness -----------------------------------
    #
    # A SEPARATE, UNRANKED CHANNEL. These concepts never competed for a place;
    # they are here because an edge attaches them to something in play.
    started = time.perf_counter()
    pinned, pinned_edges = graph_api.always_include(
        scoped, lake_id=lake_id, node_ids=[n.id for n in walked],
        coord=coord, product_id=product_id,
    )
    hop_ms["complete"] = round((time.perf_counter() - started) * 1000, 2)
    edges.extend(pinned_edges)

    # ---- 4 · version selection -----------------------------------------
    #
    # Where two concepts share a `supersedes` chain, keep the one whose
    # valid-time interval contains valid_at -- and RECORD the discarded ones, so
    # an answer can cite both ("90 days, up from 60, effective April 1").
    walked, superseded = _select_versions(scoped, walked, coord)

    # ---- 5 · assemble --------------------------------------------------
    started = time.perf_counter()
    bodies = _load_bodies(scoped, [*walked, *pinned])

    # ---- 5a · the clause, not the file ---------------------------------- #
    #
    # `_load_bodies` hands back `body_md` for a Document, which is the whole
    # extracted text cut at 60,000 characters — trimmed by file position, the
    # one ordering guaranteed to be unrelated to the question. `helix_passages`
    # has held this document chunked, heading-bound and page-numbered since
    # ingest, and the answering path read none of it.
    #
    # Substituted rather than appended: sending both would spend the token
    # budget twice on the same document and let the untrimmed copy crowd out the
    # selected one. See `retrieval/passages.py`.
    evidence = _document_evidence(
        scoped, nodes=[*walked, *pinned], question=question,
        lake_id=lake_id, product_id=product_id,
    )
    bodies.update(evidence.bodies)
    hop_ms["clauses"] = round((time.perf_counter() - started) * 1000, 2)

    started = time.perf_counter()
    package = assemble(
        walked=walked, pinned=pinned, bodies=bodies, edges=edges,
        token_budget=token_budget, resolved_at=coord.echo(), masking=masking,
    )
    package.citation_path = build_citation_paths(edges, [*walked, *pinned])
    hop_ms["assemble"] = round((time.perf_counter() - started) * 1000, 2)

    # The egress assertion, in production. Everything above is code that could
    # be refactored; this checks the actual outgoing payload.
    assert_on_egress(package, pinned)

    warnings: list[str] = []
    if superseded:
        warnings.append(
            f"{len(superseded)} superseded version(s) were excluded but remain "
            "citable — the answer may reference what changed and when."
        )
    if neighborhood.truncated:
        warnings.append(f"Traversal truncated: {neighborhood.truncation_reason}")
    # A package that quietly dropped the governing clause must not read like a
    # package that contained it.
    warnings.extend(evidence.warnings())

    trace_id = _write_trace(
        scoped, lake_id=lake_id, question=question, seeds=seeds, hop_ms=hop_ms,
        package=package, coord=coord, seeder_name=seeder.name, request_id=request_id,
    )

    return RetrievalResult(
        package=package, seeds=seeds, hop_ms=hop_ms, trace_id=trace_id,
        warnings=warnings, clauses=evidence.clauses,
        document_reading=evidence.as_dict() if evidence.documents else {},
    )


def _document_evidence(scoped, *, nodes, question: str, lake_id, product_id):
    """Select the clauses for every Document concept in the package.

    Isolated so the model resolution is in one place and so `retrieve` reads as
    a sequence of hops rather than acquiring a branch. Returns an empty result —
    never raises — when there are no documents, no passages, or no model: the
    caller then keeps the bodies it already loaded, exactly as before.
    """
    from . import passages as passage_evidence  # noqa: PLC0415

    documents = [n for n in nodes if (getattr(n, "node_type", "") or "") == "Document"]
    if not documents:
        return passage_evidence.DocumentEvidence()

    # THROUGH THE SLOT, like every other model call. `None` when nothing is
    # bound, and the router then selects structurally and says `structural` —
    # a deterministic, free sweep over the document's own outline, which is
    # still strictly better than the first 60,000 characters.
    complete = None
    try:
        from ..graph.induct import completer  # noqa: PLC0415

        complete = completer(
            scoped, "graph.induct", fallback="[]", max_tokens=800,
            lake_id=lake_id, product_id=product_id,
        )
    except Exception:  # noqa: BLE001
        complete = None

    return passage_evidence.evidence_for(
        scoped, documents=documents, question=question, complete=complete,
    )


def _select_versions(scoped, nodes, coord: TemporalCoordinate):
    """Drop superseded versions outside ``valid_at``, but remember them.

    Recording the discarded ones is what lets an answer say *"90 days, up from
    60, effective April 1"* rather than silently presenting the current value as
    though it had always been true.
    """
    if not nodes:
        return list(nodes), []

    from ..graph.asof import temporal_sql  # noqa: PLC0415

    e_t, e_p = temporal_sql("e", coord, kind="edge")

    rows = scoped.session.execute(
        sqltext(
            """
            SELECT e.from_concept_id AS newer, e.to_concept_id AS older
            FROM helix_edges e
            JOIN helix_edge_type_registry et ON et.id = e.edge_type_id
            WHERE et.key = 'supersedes'
              AND e.from_concept_id = ANY(:ids)
              -- F13: this read live even on a pinned request, so a `supersedes`
              -- edge accepted AFTER a version was frozen could drop a concept
              -- out of that version's answer. The edge that decides what is
              -- superseded has to be read at the same coordinate as the
              -- concepts it is deciding about.
              AND {e_t} AND e.proposal_state = 'accepted'
            """.format(e_t=e_t)
        ),
        {"ids": [n.id for n in nodes], **e_p},
    ).all()

    superseded_ids = {r.older for r in rows}
    kept = [n for n in nodes if n.id not in superseded_ids]
    dropped = [n for n in nodes if n.id in superseded_ids]
    return kept, dropped


def _load_bodies(scoped, nodes) -> dict[uuid.UUID, str]:
    """Fetch bodies, and always append a concept's anti-definitions.

    ``not:`` is rendered **with** the concept and can never be ranked out
    separately — *"attrition is not turnover"* is exactly the correction a model
    needs and exactly what similarity search discards.
    """
    ids = [n.id for n in nodes]
    if not ids:
        return {}

    rows = scoped.session.execute(
        sqltext(
            """
            SELECT id, title, description, ai_summary, body_md, not_definitions
            FROM helix_concepts WHERE id = ANY(:ids)
            """
        ),
        {"ids": ids},
    ).all()

    out: dict[uuid.UUID, str] = {}
    for r in rows:
        parts: list[str] = []

        # Anti-definitions render ABOVE the definition, not below it. A reader
        # who has already absorbed the wrong definition is harder to correct
        # than one who sees the correction first.
        for nd in (r.not_definitions or []):
            term = nd.get("term")
            why = nd.get("why")
            instead = nd.get("instead")
            if term:
                line = f"**NOT** {term}."
                if why:
                    line += f" {why}"
                if instead:
                    line += f" Use instead: {instead}."
                parts.append(line)

        if r.ai_summary:
            parts.append(r.ai_summary)
        if r.description:
            parts.append(r.description)
        if r.body_md:
            parts.append(r.body_md)

        out[r.id] = "\n\n".join(parts).strip()
    return out


def _config(scoped, lake_id: uuid.UUID) -> dict[str, Any]:
    row = scoped.session.execute(
        sqltext(
            """
            SELECT max_depth, max_frontier, max_nodes, seed_limit, token_budget,
                   exemplar_budget, staleness_policy
            FROM helix_lake_retrieval_config WHERE lake_id = :l
            """
        ),
        {"l": lake_id},
    ).first()

    if row is None:
        return {"max_depth": 3, "max_frontier": 400, "max_nodes": 120,
                "seed_limit": 8, "token_budget": 24000, "exemplar_budget": 4,
                "staleness_policy": "warn"}

    return {
        "max_depth": row.max_depth, "max_frontier": row.max_frontier,
        "max_nodes": row.max_nodes, "seed_limit": row.seed_limit,
        "token_budget": row.token_budget, "exemplar_budget": row.exemplar_budget,
        "staleness_policy": row.staleness_policy,
    }


def _write_trace(
    scoped, *, lake_id, question, seeds, hop_ms, package, coord, seeder_name, request_id
) -> uuid.UUID:
    """Record what happened, including the number that matters.

    ``cited_not_seeded`` is filled in later from the ledger, once the answer's
    citations are known. It is the headline: **how often the answer's cited
    concepts included something the seeder did not find.** A high value means
    the edges are carrying the seeder, which is fine. A *rising* value means
    seeding is degrading — and without recording it, that degradation is
    invisible until someone complains.
    """
    import hashlib
    import json

    trace_id = uuid.uuid4()
    scoped.session.execute(
        sqltext(
            """
            INSERT INTO helix_retrieval_traces
              (id, org_id, lake_id, request_id, question_hash, seeder, seeds,
               expansions_fired, valid_at, recorded_at, hop_ms, node_count,
               truncated, pinned_count, data_class)
            VALUES (:id, :org, :lake, :req, :qh, :seeder, CAST(:seeds AS jsonb),
                    CAST(:exp AS jsonb), :valid, :rec, CAST(:hops AS jsonb),
                    :n, :trunc, :pinned, 'operational_metadata')
            """
        ),
        {
            "id": trace_id, "org": scoped.org_id, "lake": lake_id, "req": request_id,
            # The question is hashed, not stored: the trace is
            # operational_metadata and a stored question would reclassify the
            # whole table as content.
            "qh": hashlib.sha256((question or "").encode()).hexdigest()[:32],
            "seeder": seeder_name,
            "seeds": json.dumps(
                [{"concept_id": str(s.concept_id), "score": s.score,
                  "why": s.why, "reason": s.seed_reason} for s in seeds],
                default=str,
            ),
            "exp": json.dumps(
                [e for s in seeds for e in (s.why.get("expansions_fired") or [])],
                default=str,
            ),
            "valid": coord.valid_at, "rec": coord.recorded_at,
            "hops": json.dumps(hop_ms),
            "n": len(package.items), "trunc": package.truncated,
            "pinned": package.pinned_count,
        },
    )
    return trace_id
