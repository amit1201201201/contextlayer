"""PostgreSQL typed edges — the method that needs nothing else installed.

Concepts are rows in `helix_concepts`; relationships are rows in `helix_edges`
carrying one of twenty-four registered types across seven families, with
per-type direction and cardinality constraints the write path enforces.

**What it is genuinely best at**, and why it is the default:

* **Scale and tenancy.** Row-level security, one query plan, indexes that hold
  at 50k concepts. A file tree cannot enforce who may read what, and a triple
  store enforces it per-dataset rather than per-row.
* **Two clocks.** Valid time and record time are columns, so *"what did we say
  in March"* and *"what was true in March"* are different queries rather than
  different backups.
* **Typed relationships.** `joins_via` and `same_as` are different assertions
  with different consequences. A generic `related` edge — which is what a
  flattened export leaves you — cannot express that.

It is the default because it has **no external dependency**: a fresh install can
compile on day one with no triple store deployed and no bucket configured. That
is a claim about setup cost, not about answer quality — which
:mod:`app.compile.evaluate` measures on the customer's own corpus.
"""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING, Any

from sqlalchemy import text as sqltext

from .registry import CompilationMethod, CompileOutcome, GraphView, register

if TYPE_CHECKING:  # pragma: no cover
    from ..db.session import TenantSession


class PostgresEdges:
    key = "pg_edges"
    label = "PostgreSQL typed edges"
    description = (
        "Concepts and typed relationships as rows, with row-level tenancy and "
        "bitemporal history."
    )
    best_at = "Scale, tenancy and time-travel — and it needs nothing else installed."

    def available(self, scoped: "TenantSession") -> tuple[bool, str | None]:
        # The database this method needs is the one already answering.
        return True, None

    def compile(
        self,
        scoped: "TenantSession",
        *,
        lake_id: uuid.UUID,
        product_id: uuid.UUID | None,
        connection_ids: list[uuid.UUID],
        actor: Any,
        job_id: uuid.UUID | None = None,
    ) -> CompileOutcome:
        """The staged compile as it stands: EXTRACT → RECONCILE → MEDIATE → UNIFY.

        Delegated rather than reimplemented. This method IS the existing
        pipeline; wrapping it in the SPI is what lets the others sit beside it
        as peers instead of as special cases.
        """
        from .registry import run_shared_spine  # noqa: PLC0415

        if job_id is None:
            raise ValueError(
                "pg_edges compiles inside an existing job so its narration and "
                "mediation checkpoint stay on the ledger; pass job_id"
            )
        # Through the shared spine, not straight to the runner. Every method
        # derives meaning the same way; only the rendering differs, and a second
        # caller of `runner.execute` is the first step to a second pipeline.
        result = run_shared_spine(scoped, job_id=job_id, actor=actor)

        counted = self._counts(scoped, lake_id=lake_id, product_id=product_id)
        return CompileOutcome(
            method=self.key,
            concepts=counted["concepts"],
            relationships=counted["edges"],
            location="postgres",
            detail={"stages": result.get("stages"), "state": result.get("state")},
        )

    def render(
        self,
        scoped: "TenantSession",
        *,
        lake_id: uuid.UUID,
        product_id: uuid.UUID | None,
        job_id: uuid.UUID | None = None,
    ) -> CompileOutcome:
        """A genuine no-op: this method has no store of its own.

        `graph()` reads `helix_concepts`/`helix_edges` directly, so the moment
        UNIFY commits, the graph is already current. There is nothing to
        re-serialise — which is exactly why this method never showed the
        never-rendered bug the bundle methods have.
        """
        counted = self._counts(scoped, lake_id=lake_id, product_id=product_id)
        return CompileOutcome(
            method=self.key,
            concepts=counted["concepts"],
            relationships=counted["edges"],
            location="postgres",
            detail={"rendered": "no-op — this method reads Postgres directly"},
        )

    def _counts(
        self, scoped: "TenantSession", *, lake_id: uuid.UUID, product_id: uuid.UUID | None
    ) -> dict[str, int]:
        row = scoped.session.execute(
            sqltext(
                """
                SELECT
                  (SELECT count(*) FROM helix_concepts c
                    WHERE c.lake_id = :l AND c.recorded_to IS NULL
                      AND c.lifecycle <> 'retired'
                      AND c.product_id IS NOT DISTINCT FROM :p) AS concepts,
                  (SELECT count(*) FROM helix_edges e
                    WHERE e.lake_id = :l AND e.recorded_to IS NULL
                      AND e.product_id IS NOT DISTINCT FROM :p) AS edges
                """
            ),
            {"l": lake_id, "p": product_id},
        ).one()
        return {"concepts": row.concepts, "edges": row.edges}

    def graph(
        self,
        scoped: "TenantSession",
        *,
        lake_id: uuid.UUID,
        product_id: uuid.UUID | None,
        limit: int = 400,
    ) -> GraphView:
        """The overlay, resolved: this scope's own layer over the lake's shared one."""
        nodes = scoped.session.execute(
            sqltext(
                """
                SELECT DISTINCT ON (c.path)
                       c.id, c.path, c.title, nt.key AS type, c.namespace,
                       c.sensitivity,
                       CASE WHEN c.product_id IS NULL THEN 'lake' ELSE 'product' END AS layer
                  FROM helix_concepts c
                  JOIN helix_node_type_registry nt ON nt.id = c.node_type_id
                 WHERE c.lake_id = :l AND c.recorded_to IS NULL
                   AND c.lifecycle <> 'retired'
                   AND (c.product_id IS NULL OR c.product_id = :p)
                 -- Product first, so the override wins and the lake's version
                 -- of the same path is dropped rather than drawn beside it.
                 ORDER BY c.path, c.product_id NULLS LAST
                 LIMIT :lim
                """
            ),
            {"l": lake_id, "p": product_id, "lim": limit},
        ).mappings().all()

        ids = [n["id"] for n in nodes]
        edges = (
            scoped.session.execute(
                sqltext(
                    """
                    SELECT e.from_concept_id, e.to_concept_id, et.key AS edge_type,
                           et.family, e.proposal_state
                      FROM helix_edges e
                      JOIN helix_edge_type_registry et ON et.id = e.edge_type_id
                     WHERE e.lake_id = :l AND e.recorded_to IS NULL
                       AND (e.product_id IS NULL OR e.product_id = :p)
                       AND e.from_concept_id = ANY(:ids)
                       AND e.to_concept_id = ANY(:ids)
                    """
                ),
                {"l": lake_id, "p": product_id, "ids": ids},
            ).mappings().all()
            if ids
            else []
        )

        return GraphView(
            nodes=[
                {
                    "id": str(n["id"]), "path": n["path"], "title": n["title"],
                    "type": n["type"], "namespace": n["namespace"],
                    "sensitivity": n["sensitivity"],
                    "layer": n["layer"],
                }
                for n in nodes
            ],
            edges=[
                {
                    "from": str(e["from_concept_id"]), "to": str(e["to_concept_id"]),
                    "edge_type": e["edge_type"], "family": e["family"],
                    "state": e["proposal_state"],
                }
                for e in edges
            ],
            truncated=len(nodes) >= limit,
        )

    def retrieve(
        self,
        scoped: "TenantSession",
        *,
        lake_id: uuid.UUID,
        product_id: uuid.UUID | None,
        question: str,
        limit: int = 12,
    ) -> list[dict[str, Any]]:
        """Lexical seeding over title, path and description.

        Deliberately the lexical seeder rather than the vector one: `why` has to
        say *which term matched*, and an embedding cannot. The comparison this
        feeds is between representations, so every method should retrieve in the
        way that representation retrieves natively — and for typed rows in
        Postgres that is full-text plus trigram.
        """
        rows = scoped.session.execute(
            sqltext(
                """
                SELECT DISTINCT ON (c.path)
                       c.path, c.title, nt.key AS type, c.description,
                       ts_rank(
                         to_tsvector('english',
                           coalesce(c.title,'') || ' ' || coalesce(c.description,'') || ' ' || c.path),
                         plainto_tsquery('english', :q)) AS rank,
                       similarity(c.title, :q) AS trg
                  FROM helix_concepts c
                  JOIN helix_node_type_registry nt ON nt.id = c.node_type_id
                 WHERE c.lake_id = :l AND c.recorded_to IS NULL
                   AND c.lifecycle <> 'retired'
                   AND (c.product_id IS NULL OR c.product_id = :p)
                 ORDER BY c.path, c.product_id NULLS LAST
                """
            ),
            {"l": lake_id, "p": product_id, "q": question},
        ).mappings().all()

        scored = sorted(
            ((r, float(r["rank"] or 0) + float(r["trg"] or 0)) for r in rows),
            key=lambda x: -x[1],
        )
        return [
            {
                "path": r["path"],
                "title": r["title"],
                "type": r["type"],
                "score": round(s, 4),
                "why": f"lexical match on title/description/path (rank {s:.3f})",
            }
            for r, s in scored[:limit]
            if s > 0
        ]


    def teardown(
        self, scoped: "TenantSession", *, lake_id: uuid.UUID, product_id: uuid.UUID | None
    ) -> dict[str, Any]:
        """Deliberately does nothing.

        This method has no artifact of its own to remove - its representation IS
        `helix_concepts` and `helix_edges`, the shared system of record. Deleting
        those because somebody switched rendering would destroy the lake.
        """
        return {
            "removed": 0,
            "location": "postgres",
            "note": "pg_edges has no separate artifact; the record is the representation",
        }


METHOD: CompilationMethod = register(PostgresEdges())
