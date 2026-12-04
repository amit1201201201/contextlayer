"""
The embedding job — filling the vector index for concepts and passages.

Retrieval has had `LexicalSeeder`, `VectorSeeder` and `HybridSeeder` written and
selectable per lake since the beginning, and the vector table has been empty the
whole time. Every question answered so far was answered by keyword matching,
with the vector path code-complete and unfed. This is the job that feeds it.

**Four properties, each of which exists because its absence is a silent fault.**

*Nothing is written without its model's identity.* `model_id` is stored on every
row and the database CHECKs it. Two models do not share a vector space, so a
table holding vectors from both ranks nonsense confidently — and without
`model_id` there is no way to find which rows to rebuild after a swap.

*A batch is written whole or not at all.* A provider that returns nine vectors
for ten inputs leaves, if written positionally, nine correct rows and every row
after the gap attached to the wrong text. Retrieval then works, returns
plausible results, and is wrong with nothing to indicate it.

*Re-running costs nothing.* Work is selected by `embedding IS NULL`, so a second
run over an unchanged lake makes zero model calls. This is what makes Pulse
affordable: a folder rescan re-embeds only what actually changed.

*An unbound slot is a degradation, not an outage.* Retrieval still works and
still cites; a question phrased in different words from the concept simply will
not find it. The job says so and stops, rather than failing a compile.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from sqlalchemy import text as sqltext

from ..db.types import EMBEDDING_COLUMNS, embedding_column
from ..model import client as model_client

if TYPE_CHECKING:  # pragma: no cover
    from ..db.session import TenantSession

#: How many texts go to the provider in one call.
#:
#: Not a tuning knob so much as a blast radius: a failed batch is retried whole,
#: and a 2,000-item batch that fails on its last item costs 2,000 embeddings of
#: wasted spend. Small enough to lose cheaply, large enough that a 600k-passage
#: corpus is not 600k round trips.
BATCH = 128

#: The stored width. Matches `halfvec(1536)` on both tables. A model of a
#: different width is refused rather than truncated — see `model/client.embed`.
#: What we ASK the provider for. Not what we necessarily get: a provider that
#: cannot truncate answers at its native width, and the vector is then stored in
#: the column for THAT width. See `db/types.embedding_column`.
DIMENSIONS = 1536

SLOT = "index.embed"


@dataclass
class EmbedResult:
    embedded: int = 0
    skipped: int = 0
    """Rows that already carried a vector. The steady-state number."""
    failed: int = 0
    calls: int = 0
    error: str | None = None
    remediation: str | None = None
    model: str | None = None
    notes: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return self.error is None

    @property
    def summary(self) -> str:
        if self.error:
            return f"not run — {self.error}"
        if not self.embedded and not self.failed:
            return f"nothing to do ({self.skipped} already embedded)"
        return (f"{self.embedded} embedded in {self.calls} call(s)"
                + (f", {self.failed} failed" if self.failed else "")
                + f", {self.skipped} already had vectors")


# ---------------------------------------------------------------------------
def resolve_model(
    scoped: "TenantSession",
    *,
    lake_id: uuid.UUID | None = None,
    product_id: uuid.UUID | None = None,
) -> dict | None:
    """The model bound to `index.embed` for this scope, or None.

    Resolution goes through the slot rather than a setting, so swapping the
    embedding model is an act with an approval and a ledger entry — the same as
    swapping the model that answers questions. It was previously the one model
    call in the platform that nothing governed.

    **THE SCOPE IS NOT OPTIONAL IN PRACTICE.** The Model Fabric writes its
    choice to `helix_model_bindings`, keyed on (lake, product). This function
    used to consult only the request header, the ORG-wide
    `helix_task_slot_mappings` — which that picker never writes — and a
    sole-model fallback that declines to guess when more than one embedding
    model is registered.

    So on a deployment with four registered embedding models and a product whose
    Model Fabric screen showed one saved, all three missed and the caller was
    told "No model is bound to the index.embed slot". That was not unhelpful; it
    was false, and it sent the reader to bind something already bound.

    `selection.scope_row` is the resolver the reasoning slot already uses — its
    own docstring records this same defect being fixed there and not here. It
    prefers the product's row over the lake's and refuses a non-embedding model
    in an embedding slot.

    The two fallbacks stay beneath it for callers that genuinely have no scope:
    seeders and the CLI.
    """
    from ..model import selection

    row = (
        # ONE CALL, NOT TWO. `override_row` honours a per-request
        # `X-Helix-Model` choice and then falls through to `scope_row` itself,
        # passing the lake and product straight down — so handing it the scope
        # is the entire fix. An extra `scope_row` line beside it would resolve
        # the same row by the same query and read as though the two were
        # different lookups.
        selection.override_row(scoped, "index.embed",
                               lake=lake_id, product=product_id)
        or scoped.session.execute(
            sqltext(
                """
                SELECT r.id, r.key, r.model_name, r.base_url, r.credential_ref, r.status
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
        # Point-of-use model choice removed the slot-binding UI, so a caller
        # with no `X-Helix-Model` header and no bound slot — every CLI seeder
        # and background job — had nothing to resolve and embedding silently
        # degraded to lexical-only. Embedding is infrastructure, not a per-
        # request reasoning choice: fall back to the SOLE registered
        # embedding-capable model. Ambiguity (two of them) still returns None,
        # because then a choice genuinely has to be made.
        or _sole_embedding_model(scoped)
    )
    if row is None:
        return None
    return {
        "id": row.id, "key": row.key, "model_name": row.model_name,
        "base_url": row.base_url, "credential_ref": row.credential_ref,
        "status": row.status,
    }


def _sole_embedding_model(scoped: "TenantSession"):
    """The one registered embedding model, or None if zero or ambiguous.

    Detected by capability first, then by the model name looking like an
    embedding model — the same signal `is_embedding_model` uses elsewhere.
    Two candidates return None on purpose: an unattended job must not guess
    which embedding space to write into.
    """
    rows = scoped.session.execute(
        sqltext(
            """
            SELECT id, key, model_name, base_url, credential_ref, status,
                   capabilities
              FROM helix_models
             WHERE org_id = :org AND status IN ('active', 'registered')
            """
        ),
        {"org": scoped.org_id},
    ).all()
    from ..model.client import is_embedding_model

    def is_embed(r) -> bool:
        caps = r.capabilities or {}
        if isinstance(caps, dict) and caps.get("embedding"):
            return True
        return is_embedding_model(r.model_name)

    embedders = [r for r in rows if is_embed(r)]
    return embedders[0] if len(embedders) == 1 else None


def _api_key(scoped: "TenantSession", reg: dict) -> str | None:
    from ..connect import vault

    return vault.model_api_key(scoped, reg["credential_ref"], reg["id"])


# ---------------------------------------------------------------------------
def run(
    scoped: "TenantSession",
    *,
    lake_id: uuid.UUID | None = None,
    product_id: uuid.UUID | None = None,
    limit: int = 2000,
    include_concepts: bool = True,
    include_passages: bool = True,
) -> EmbedResult:
    """Embed everything in this SCOPE that has no vector yet.

    `product_id` is the OVERLAY: a product embeds its own layer plus the
    lake-shared rows it inherits, matching what retrieval will later read. This
    module had no notion of product at all -- `grep product_id` returned
    nothing across the whole file -- while `helix_concept_embeddings` has
    carried the column all along, so every vector ever written claimed to be
    lake-shared and satisfied every product's filter.
    """
    result = EmbedResult()

    reg = resolve_model(scoped, lake_id=lake_id, product_id=product_id)
    if reg is None:
        result.error = f"No model is bound to the {SLOT} slot."
        result.remediation = (
            "Bind one in Catalogue → Models. Until then retrieval is lexical-only: "
            "it still works and still cites, but a question phrased in different "
            "words from the concept will not find it."
        )
        return result
    if reg["status"] != "active":
        result.error = f"The model bound to {SLOT} is {reg['status']}, not active."
        result.remediation = "Re-test the registration in Catalogue → Models."
        return result

    result.model = reg["key"]
    api_key = _api_key(scoped, reg)

    # ---- gather work --------------------------------------------------------
    #
    # "NOT EMBEDDED AT ANY WIDTH" is the work-selection rule, and it is why a
    # second run is free. The partial index ix_helix_passages_unembedded exists
    # precisely for this predicate.
    #
    # BOTH COLUMNS, since migration 0077. A passage embedded at 2048 leaves the
    # 1536 column NULL, so the old `embedding IS NULL` called it unembedded and
    # queued it again -- for ever, on every run, at full model cost, while the
    # count of embedded rows stayed at zero.
    work: list[tuple[str, uuid.UUID, str]] = []

    if include_passages:
        rows = scoped.session.execute(
            sqltext(
                """
                SELECT id, text, section, heading_path
                  FROM helix_passages
                 WHERE org_id = :org
                   AND embedding IS NULL AND embedding_2048 IS NULL
                   AND (CAST(:lake AS uuid) IS NULL OR lake_id = CAST(:lake AS uuid))
                   -- UNALIASED on purpose: this query declares no alias, so the
                   -- `p.product_id` form used elsewhere would not execute here.
                   AND (
                        CAST(:product AS uuid) IS NULL
                     OR product_id = CAST(:product AS uuid)
                     OR product_id IS NULL
                   )
                 ORDER BY document_concept_id, ordinal
                 LIMIT :lim
                """
            ),
            {"org": scoped.org_id, "lake": lake_id, "product": product_id,
             "lim": limit},
        ).all()
        for r in rows:
            # The heading path is prepended HERE, matching Passage.embedding_text().
            # It is the cheapest large win available: it puts "4.2 Exclusions"
            # inside the vector for a clause whose own words never say it.
            prefix = " › ".join(r.heading_path or [])
            work.append(("passage", r.id, f"{prefix}\n{r.text}" if prefix else r.text))

    if include_concepts:
        rows = scoped.session.execute(
            sqltext(
                """
                SELECT c.id, c.title, c.description, c.body_md
                  FROM helix_concepts c
                 WHERE c.org_id = :org
                   AND c.recorded_to IS NULL
                   AND c.lifecycle <> 'retired'
                   AND (CAST(:lake AS uuid) IS NULL OR c.lake_id = CAST(:lake AS uuid))
                   AND (
                        CAST(:product AS uuid) IS NULL
                     OR c.product_id = CAST(:product AS uuid)
                     OR c.product_id IS NULL
                   )
                   -- NO VECTOR, **OR A VECTOR OF THE OLD TEXT**.
                   --
                   -- This was `NOT EXISTS` alone, which embeds a concept once
                   -- and never again. `content_hash` was written onto the
                   -- embedding row and read off the concept, and never once
                   -- compared -- so editing a description left the vector
                   -- encoding the sentence it used to say. Retrieval kept
                   -- matching the old meaning, with no error anywhere and a
                   -- concept on screen that read correctly.
                   --
                   -- That is what makes an edit safe to make: the second
                   -- clause is the invalidation, and re-embedding is the only
                   -- part of a re-sync that cannot be skipped.
                   AND NOT EXISTS (
                       SELECT 1 FROM helix_concept_embeddings e
                        WHERE e.org_id = c.org_id AND e.concept_id = c.id
                          AND e.scope = 'node' AND e.recorded_to IS NULL
                          AND e.content_hash IS NOT DISTINCT FROM c.content_hash
                   )
                 ORDER BY c.path
                 LIMIT :lim
                """
            ),
            {"org": scoped.org_id, "lake": lake_id, "product": product_id,
             "lim": limit},
        ).all()
        for r in rows:
            # Title and description, not the whole body. A 400-page body averaged
            # into one vector means nothing; the body's detail is what passages
            # are for, and a concept's vector should represent the CONCEPT.
            text = " — ".join(x for x in (r.title, r.description) if x) or (r.body_md or "")[:2000]
            work.append(("concept", r.id, text))

    if not work:
        result.skipped = _already_embedded(scoped, lake_id)
        return result

    # ---- embed in batches ---------------------------------------------------
    for start in range(0, len(work), BATCH):
        chunk = work[start:start + BATCH]
        out = model_client.embed(
            base_url=reg["base_url"], api_key=api_key, model_name=reg["model_name"],
            inputs=[t for _, _, t in chunk], dimensions=DIMENSIONS,
        )
        result.calls += 1

        if not out.ok:
            # Stop, do not continue to the next batch. A provider failing at item
            # 300 usually keeps failing, and continuing turns one recoverable
            # error into a bill.
            result.failed += len(chunk)
            result.error = out.error
            result.remediation = out.remediation
            result.notes.append(
                f"stopped after {result.embedded} embedded; nothing partial was written"
            )
            return result

        # THE COLUMN IS CHOSEN BY THE WIDTH THAT CAME BACK, not the width asked
        # for. `dimensions` is a request: a provider supporting Matryoshka
        # honours it, one that does not answers natively --
        # `nvidia/nemotron-3-embed-1b` replies "dimensions must be one of 2048".
        # Resolved once per batch rather than per row: every vector in a batch
        # comes from one call and one model, so a per-row lookup would ask the
        # same question a hundred times and invite the two to disagree.
        column = embedding_column(out.dimensions)
        others = "".join(
            f"{c} = NULL, "
            for _d, c in sorted(EMBEDDING_COLUMNS.items()) if c != column
        )

        for (kind, row_id, _), vector in zip(chunk, out.vectors, strict=True):
            literal = "[" + ",".join(f"{v:.6f}" for v in vector) + "]"
            if kind == "passage":
                scoped.session.execute(
                    sqltext(
                        f"""
                        UPDATE helix_passages
                           SET {column} = CAST(:vec AS halfvec),
                               -- THE OTHER WIDTHS ARE CLEARED, not left.
                               -- `embedding_model_id` names ONE model, so a row
                               -- holding two vectors has one that disagrees
                               -- with its own attribution -- stale, and still
                               -- answering queries. Re-embedding with a
                               -- different-width model replaces rather than
                               -- accumulates. `ck_helix_passages_one_width`
                               -- makes this a rule rather than a habit.
                               {others}
                               embedding_model_id = :model,
                               embedded_at = now(),
                               updated_at = now()
                         WHERE org_id = :org AND id = :id
                        """
                    ),
                    {"vec": literal, "model": reg["key"], "org": scoped.org_id, "id": row_id},
                )
            else:
                # RETIRE THE OLD VECTOR FIRST.
                #
                # The selection above now also picks up a concept whose text has
                # MOVED, and that row already has a live embedding. Inserting
                # without closing it leaves two rows with `recorded_to IS NULL`
                # for one concept — retrieval would match whichever the planner
                # reached first, so an edit would take effect intermittently.
                #
                # Closed rather than deleted: record time is how this schema
                # answers "what did we believe last month", and a vector is part
                # of that answer.
                scoped.session.execute(
                    sqltext(
                        """
                        UPDATE helix_concept_embeddings
                           SET recorded_to = now(), updated_at = now()
                         WHERE org_id = :org AND concept_id = :cid
                           AND scope = 'node' AND recorded_to IS NULL
                        """
                    ),
                    {"org": scoped.org_id, "cid": row_id},
                )
                scoped.session.execute(
                    sqltext(
                        f"""
                        INSERT INTO helix_concept_embeddings
                          (id, org_id, lake_id, product_id, concept_id, scope,
                           {column}, model_id, dim, content_hash,
                           recorded_from, data_class)
                        VALUES
                          (:id, :org,
                           -- Read from the concept rather than taken from the
                           -- job argument: `run(lake_id=None)` embeds every
                           -- lake, and a job-level value would stamp them all
                           -- with NULL. The column is NOT NULL, so this failed
                           -- on the very first row the first time the job ever
                           -- ran -- which is also why it survived: the table had
                           -- zero rows and nothing had exercised the path.
                           (SELECT c.lake_id FROM helix_concepts c
                             WHERE c.org_id = :org AND c.id = :cid),
                           -- product_id for the SAME reason, and it matters
                           -- more here. The job argument is an OVERLAY filter
                           -- -- a product run selects its own rows AND the
                           -- shared ones -- so stamping the argument would
                           -- relabel every inherited lake-shared concept as
                           -- belonging to that product, and the next product
                           -- to embed would no longer find it.
                           (SELECT c.product_id FROM helix_concepts c
                             WHERE c.org_id = :org AND c.id = :cid),
                           :cid, 'node', CAST(:vec AS halfvec), :model, :dim,
                           :hash, now(), 'content')
                        """
                    ),
                    {
                        "id": uuid.uuid4(), "org": scoped.org_id, "cid": row_id,
                        "vec": literal, "model": reg["key"], "dim": out.dimensions,
                        "hash": _hash_of(scoped, row_id),
                    },
                )
            result.embedded += 1

    result.skipped = _already_embedded(scoped, lake_id) - result.embedded
    return result


def _hash_of(scoped: "TenantSession", concept_id: uuid.UUID) -> str:
    """The concept's content hash, so a later edit can invalidate the vector."""
    return scoped.session.execute(
        sqltext("SELECT content_hash FROM helix_concepts WHERE org_id = :org AND id = :id"),
        {"org": scoped.org_id, "id": concept_id},
    ).scalar() or ""


def _already_embedded(scoped: "TenantSession", lake_id: uuid.UUID | None) -> int:
    return scoped.session.execute(
        sqltext(
            """
            SELECT (SELECT count(*) FROM helix_passages
                     WHERE org_id = :org
                       AND (embedding IS NOT NULL OR embedding_2048 IS NOT NULL)
                       AND (CAST(:lake AS uuid) IS NULL OR lake_id = CAST(:lake AS uuid)))
                 + (SELECT count(*) FROM helix_concept_embeddings
                     WHERE org_id = :org AND recorded_to IS NULL)
            """
        ),
        {"org": scoped.org_id, "lake": lake_id},
    ).scalar_one()


def query_embedder(
    scoped: "TenantSession",
    *,
    lake_id: uuid.UUID | None = None,
    product_id: uuid.UUID | None = None,
):
    """A callable that embeds one query string, or ``None`` if nothing is bound.

    This exists so the retrieval layer does not have to be handed an embedding
    function by every caller. It previously was: `get_seeder(..., embed_fn=...)`
    took one, **no caller anywhere supplied it**, and `VectorSeeder(None)`
    silently returned zero seeds. A lake configured for vector search got lexical
    results with nothing reporting the substitution.

    Where the embedder comes from is a platform decision — the `index.embed`
    slot — not something each call site should know.
    """
    # SCOPED, like the indexer. Unscoped this resolved through the ORG slot
    # mapping that the Model Fabric never writes, returned None, and
    # `get_seeder` fell back to lexical — so a lake configured for vector search
    # quietly answered from keyword matching, which is the substitution this
    # function's own docstring exists to prevent.
    reg = resolve_model(scoped, lake_id=lake_id, product_id=product_id)
    if reg is None or reg["status"] != "active":
        return None
    api_key = _api_key(scoped, reg)

    def _embed(query: str) -> list[float] | None:
        out = model_client.embed(
            base_url=reg["base_url"], api_key=api_key, model_name=reg["model_name"],
            inputs=[query], dimensions=DIMENSIONS, timeout=20,
        )
        return out.vectors[0] if out.ok else None

    return _embed


def coverage(scoped: "TenantSession", lake_id: uuid.UUID | None = None) -> dict:
    """How much of this lake can be found by meaning rather than by keyword.

    Surfaced in the UI because an empty vector index is otherwise invisible, and
    it is the usual answer to "why can search not find a document that is
    plainly there?".
    """
    row = scoped.session.execute(
        sqltext(
            """
            SELECT count(*) AS total,
                   count(*) FILTER (
                       WHERE embedding IS NOT NULL OR embedding_2048 IS NOT NULL
                   ) AS embedded
              FROM helix_passages
             WHERE org_id = :org AND (CAST(:lake AS uuid) IS NULL OR lake_id = CAST(:lake AS uuid))
            """
        ),
        {"org": scoped.org_id, "lake": lake_id},
    ).first()
    return {
        "passages_total": row.total,
        "passages_embedded": row.embedded,
        "slot": SLOT,
        "bound": resolve_model(scoped) is not None,
    }
