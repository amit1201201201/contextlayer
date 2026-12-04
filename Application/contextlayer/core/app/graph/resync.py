"""Re-sync a product after its ontology was edited — the CHANGED rows only.

── Why this exists ────────────────────────────────────────────────────────
Editing a concept used to be a write and nothing else. The row changed; the
vector that represents it to retrieval did not, because `embedding_job` only
ever embedded concepts with NO vector at all (`content_hash` was written onto
the embedding row and read off the concept, and never compared). So a corrected
definition kept being retrieved by its old wording, with no error anywhere and
a screen that showed the new text. That is fixed at source in
`embedding_job.run` — the selection now treats a moved hash as missing — and
this module is what notices an edit happened and drives the catch-up.

── The watermark, and why there is no change log ──────────────────────────
`helix_context_products.dev_compiled_at` already records when this product was
last built. Staleness is therefore a QUESTION ABOUT THE ROWS THEMSELVES —
"what moved since the build" — rather than a separate list of what someone
remembered to record.

A change-log table would have been the obvious design and the wrong one: it can
disagree with reality. A write that forgets to log leaves the product looking
fresh while its meaning has moved, which is the exact failure this feature is
supposed to prevent.

── THE CLOCK IS `recorded_from`, NOT `updated_at` ─────────────────────────
This module first read `updated_at`, which was wrong in the quietest possible
way: the column is NULLABLE with no default and almost nothing writes it — 2 of
2940 live concepts carried a value. `updated_at > watermark` is NULL for the
rest, NULL is not true, and so a freshly edited concept counted as UNCHANGED.
The banner said "0 changed" over a product whose meaning had just moved.

`recorded_from` is the right clock because these tables are BITEMPORAL.
`repository.write_concept` does not update in place: it stamps `recorded_to` on
the outgoing row and INSERTS a new one with `recorded_from = now()`. The live
row's `recorded_from` therefore IS the moment this version of the concept came
into being. It is NOT NULL, defaulted, and written by the same statement that
makes the edit — it cannot be forgotten, and it cannot drift from the row the
build reads.

── What "incremental" means here, precisely ──────────────────────────────
NOT a smaller version of the compile. The compile reads sources, extracts,
reconciles, mediates and unifies — none of which an ontology edit invalidates,
because no source moved. What an edit invalidates is everything DOWNSTREAM of
the concept text:

  · its vector          — re-embedded, because the text it encodes has moved
  · its passages        — same hash rule
  · the projection      — re-rendered for the changed paths
  · the watermark       — advanced, so the next edit is measured from here

Edges are recomputed only where an endpoint moved. An edge whose two concepts
are both untouched cannot have changed meaning, and re-deriving every edge on
every edit is how "incremental" quietly becomes "full rebuild with extra steps".
"""
from __future__ import annotations

import uuid
from typing import TYPE_CHECKING, Any

from sqlalchemy import text as sqltext

if TYPE_CHECKING:  # pragma: no cover
    from ..db.session import TenantSession


#: What a person can change in the Semantic Model, in reading order. The keys
#: are `helix_node_type_registry.key` values, not display labels.
TRACKED_KINDS = ("Entity", "Metric", "Glossary Term", "Business Rule")


def status(scoped: "TenantSession", product_id: uuid.UUID) -> dict[str, Any]:
    """What has moved since this product was last built.

    Cheap on purpose: two aggregates over rows that are already indexed by
    product. The Semantic Model polls this to decide whether to show the
    re-sync banner, so it must not cost what the re-sync itself costs.
    """
    row = scoped.session.execute(
        sqltext(
            """
            SELECT p.dev_compiled_at, p.name
              FROM helix_context_products p
             WHERE p.org_id = :org AND p.id = :p
            """
        ),
        {"org": scoped.org_id, "p": product_id},
    ).first()
    if row is None:
        return {"exists": False}

    watermark = row.dev_compiled_at

    # NEVER COMPILED IS NOT STALE. A product with no build has nothing to
    # re-sync -- it needs a build, which is a different button and a different
    # sentence. Reporting it as stale would send someone to re-sync a thing
    # that does not exist yet.
    if watermark is None:
        return {
            "exists": True,
            "compiled": False,
            "stale": False,
            "changed": 0,
            "by_kind": {},
            "last_compiled_at": None,
            "note": "This product has not been built yet.",
        }

    by_kind = {
        r.kind: r.n
        for r in scoped.session.execute(
            sqltext(
                """
                SELECT nt.key AS kind, count(*) AS n
                  FROM helix_concepts c
                  JOIN helix_node_type_registry nt ON nt.id = c.node_type_id
                 WHERE c.org_id = :org
                   AND c.product_id = :p
                   AND c.recorded_to IS NULL
                   AND GREATEST(c.recorded_from, COALESCE(c.updated_at, c.recorded_from)) > :since
                 GROUP BY 1
                """
            ),
            {"org": scoped.org_id, "p": product_id, "since": watermark},
        ).all()
    }

    edges = scoped.session.execute(
        sqltext(
            """
            SELECT count(*) FROM helix_edges
             WHERE org_id = :org AND product_id = :p
               AND recorded_to IS NULL
               AND GREATEST(recorded_from, COALESCE(updated_at, recorded_from)) > :since
            """
        ),
        {"org": scoped.org_id, "p": product_id, "since": watermark},
    ).scalar_one()

    # THE ONE THAT MATTERS MOST, counted separately. A concept can be edited
    # without its text moving -- a steward changing an owner does not change
    # what the concept MEANS -- and only a moved hash requires a new vector.
    # Reporting "12 changed" when 11 were ownership edits would make every
    # re-sync look more expensive than it is.
    stale_vectors = scoped.session.execute(
        sqltext(
            """
            SELECT count(*)
              FROM helix_concepts c
             WHERE c.org_id = :org AND c.product_id = :p
               AND c.recorded_to IS NULL AND c.lifecycle <> 'retired'
               AND NOT EXISTS (
                   SELECT 1 FROM helix_concept_embeddings e
                    WHERE e.org_id = c.org_id AND e.concept_id = c.id
                      AND e.scope = 'node' AND e.recorded_to IS NULL
                      AND e.content_hash IS NOT DISTINCT FROM c.content_hash
               )
            """
        ),
        {"org": scoped.org_id, "p": product_id},
    ).scalar_one()

    # A RETIRED CONCEPT THAT STILL HOLDS A VECTOR is dead weight with a live
    # row. `retrieval/seed` already refuses it -- it joins `lifecycle <>
    # 'retired'` -- so this is not a wrong-answer bug there. It is counted
    # because NOT every consumer of the embedding table carries that join, and
    # because it is the signal that makes a retire clear itself: the count is
    # non-zero from the retire until the re-sync prunes the vector, and zero
    # after. A signal nothing ever clears is a banner people learn to dismiss.
    retired_with_vectors = scoped.session.execute(
        sqltext(
            """
            SELECT count(*)
              FROM helix_concepts c
              JOIN helix_concept_embeddings e
                ON e.org_id = c.org_id AND e.concept_id = c.id
               AND e.recorded_to IS NULL
             WHERE c.org_id = :org AND c.product_id = :p
               AND c.recorded_to IS NULL AND c.lifecycle = 'retired'
            """
        ),
        {"org": scoped.org_id, "p": product_id},
    ).scalar_one()

    changed = sum(by_kind.values())
    return {
        "exists": True,
        "compiled": True,
        "stale": bool(changed or edges or stale_vectors or retired_with_vectors),
        "changed": changed,
        "by_kind": by_kind,
        "edges_changed": edges,
        "stale_vectors": stale_vectors,
        "retired_with_vectors": retired_with_vectors,
        "last_compiled_at": watermark.isoformat(),
    }


def resync(scoped: "TenantSession", product_id: uuid.UUID, *, actor: Any) -> dict[str, Any]:
    """Bring the changed rows -- and only those -- back into agreement.

    Returns what it actually did, per stage, so the caller can say so rather
    than claim success. A stage that had nothing to do reports zero; a stage
    that could not run reports why. "Re-synced" with no numbers behind it is
    the report this codebase has been bitten by before.
    """
    from . import embedding_job  # noqa: PLC0415  (heavy import, request-time)

    before = status(scoped, product_id)
    if not before.get("exists"):
        from ..errors import not_found

        raise not_found(message="No such context product.")
    if not before.get("compiled"):
        return {
            "ran": False,
            "why": "This product has not been built yet — build it rather than re-syncing.",
            "status": before,
        }
    if not before.get("stale"):
        # NOT AN ERROR, AND NOT A NO-OP DRESSED AS SUCCESS. Saying "nothing to
        # do" is the honest answer, and it is also the steady state -- a
        # re-sync button that always reports work done teaches people to
        # ignore it.
        return {"ran": False, "why": "Nothing has changed since the last build.", "status": before}

    p = scoped.session.execute(
        sqltext(
            "SELECT lake_id, compilation_method FROM helix_context_products "
            "WHERE org_id = :org AND id = :p"
        ),
        {"org": scoped.org_id, "p": product_id},
    ).one()

    stages: list[dict[str, Any]] = []

    # ---- 0 · prune ---------------------------------------------------------
    # BEFORE embedding, because embedding is the expensive stage and there is
    # no point paying for a concept nobody should retrieve.
    #
    # Two kinds of vector outlive their concept. A RETIRED concept keeps its
    # vector, because the retire only moves `lifecycle`. A SUPERSEDED concept
    # keeps its vector under the OLD row id, because `write_concept` inserts a
    # new row rather than updating -- the new row is embedded below, and the
    # old one's vector would otherwise sit live for ever.
    #
    # Closed, not deleted. `recorded_to` is how this table retires a row
    # everywhere else, and a DELETE here would remove the record that the
    # vector ever existed -- which is the thing an auditor asks about when a
    # retrieval from last month cited a concept that is gone today.
    pruned = scoped.session.execute(
        sqltext(
            """
            UPDATE helix_concept_embeddings e
               SET recorded_to = now()
              FROM helix_concepts c
             WHERE e.org_id = :org
               AND e.concept_id = c.id
               AND e.recorded_to IS NULL
               AND c.product_id = :p
               AND (c.lifecycle = 'retired' OR c.recorded_to IS NOT NULL)
            """
        ),
        {"org": scoped.org_id, "p": product_id},
    ).rowcount
    stages.append(
        {
            "stage": "prune",
            "ok": True,
            "pruned": pruned,
            "detail": (
                f"{pruned} vector(s) closed for retired or superseded concepts"
                if pruned
                else "nothing to prune"
            ),
        }
    )

    # ---- 1 · vectors ------------------------------------------------------
    # The only stage that cannot be skipped: a moved definition with an old
    # vector is retrieved by text nobody wrote any more.
    emb = embedding_job.run(
        scoped, lake_id=p.lake_id, product_id=product_id, include_passages=True
    )
    stages.append(
        {
            "stage": "embed",
            "ok": emb.ok,
            "embedded": emb.embedded,
            "skipped": emb.skipped,
            "failed": emb.failed,
            "detail": emb.summary,
            **({"remediation": emb.remediation} if emb.remediation else {}),
        }
    )

    # ---- 2 · the projection ----------------------------------------------
    # `render()` and NOT `compile()`. The distinction is the whole point of
    # this stage: `compile` reads sources and runs the shared spine, `render`
    # re-serialises the artifact FROM THE CONCEPTS ALREADY STORED with no
    # source reads. An ontology edit invalidates the second and not the first,
    # because no source moved -- so calling `compile` here would be the "full
    # rebuild with extra steps" this module exists to avoid.
    #
    # THIS STAGE PREVIOUSLY REPORTED `"re-rendered"` WITHOUT RENDERING. It
    # resolved the method object, read its key, and returned success -- so a
    # re-sync said the projection was refreshed while the old bundle was still
    # being served. It is called for real now, and the numbers it returns are
    # reported rather than asserted.
    projected: dict[str, Any] = {"stage": "project", "ok": True, "detail": "skipped"}
    try:
        from ..compile import registry as _method_registry  # noqa: PLC0415

        # `resolve_method` takes the STORED string and resolves NULL to the
        # default -- which is why a naive count of "products using okf" reads
        # 1 of 25. Passing the column rather than the product is the contract.
        method = _method_registry.resolve_method(p.compilation_method)
        outcome = method.render(scoped, lake_id=p.lake_id, product_id=product_id)
        projected = {
            "stage": "project",
            "ok": True,
            "method": outcome.method,
            "concepts": outcome.concepts,
            "relationships": outcome.relationships,
            "location": outcome.location,
            "detail": "re-rendered",
            # Carried through, never dropped. A method that could not do part
            # of its job says so, and a stage that swallows that reads clean.
            **({"warnings": outcome.warnings} if outcome.warnings else {}),
        }
    except Exception as exc:  # noqa: BLE001
        # Named, never swallowed -- a re-sync that silently skips the
        # projection reports success while serving the old bundle.
        projected = {"stage": "project", "ok": False, "detail": f"{type(exc).__name__}: {exc}"}
    stages.append(projected)

    # ---- 3 · the watermark ------------------------------------------------
    # Advanced LAST and only when the stages that matter succeeded. Moving it
    # first would mark the product fresh and then fail, and the next status()
    # would report nothing to do -- the edit lost, permanently and silently.
    advanced = False
    if all(s.get("ok") for s in stages):
        scoped.session.execute(
            sqltext(
                """
                UPDATE helix_context_products
                   SET dev_compiled_at = now(), updated_at = now()
                 WHERE org_id = :org AND id = :p
                """
            ),
            {"org": scoped.org_id, "p": product_id},
        )
        advanced = True
    stages.append({"stage": "watermark", "ok": advanced,
                   "detail": "advanced" if advanced else "held — an earlier stage failed"})

    scoped.session.commit()

    from .. import ledger  # noqa: PLC0415

    ledger.write(
        scoped,
        event_type="product.ontology.resynced",
        actor=actor,
        subject_kind="context_product",
        subject_id=product_id,
        lake_id=p.lake_id,
        payload={
            "changed": before.get("changed"),
            "by_kind": before.get("by_kind"),
            "stale_vectors": before.get("stale_vectors"),
            "retired_with_vectors": before.get("retired_with_vectors"),
            "pruned": pruned,
            "embedded": emb.embedded,
            "stages": [s["stage"] for s in stages],
            "watermark_advanced": advanced,
        },
    )

    return {
        "ran": True,
        "stages": stages,
        "before": before,
        "status": status(scoped, product_id),
    }
