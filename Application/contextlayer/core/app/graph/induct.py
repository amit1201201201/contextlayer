"""
Induction — proposing meaning from what was actually connected.

The Ontology Hub answers *"where do I start?"* with published vocabularies. This
answers the harder question: *"what does MY data mean?"* — and it must, because a
catalogue of borrowed packs is not an ontology of the customer's business.

**Two sources, both propose-only.**

*From discovered schemas.* A table named `patients` with `mrn`, `date_of_birth`
and `email` is evidence about a domain. Matched against an adopted pack by
embedding similarity, it proposes *"your `patients` table looks like the pack's
`Patient` concept"* with a similarity a steward can weigh.

*From passages.* A policy PDF that defines a term is the only place that
definition exists. Ontology-guided extraction proposes the concept **with
`grounded_in` edges to the passages that justified it**, so the steward reads
the source sentence next to the proposal rather than trusting a summary.

Three rules this module holds.

**Guided, never open-ended.** Extraction is asked *"which of these concepts does
this passage define?"*, never *"what concepts are in this text?"* An unguided
extractor invents a private vocabulary per document, and a graph of one-off
concepts is worse than no graph — it looks populated.

**Every proposal cites.** A concept proposed from a passage carries the passage
id, its page and its heading path. A proposal a steward cannot check is one they
will approve unread, which is the failure mode that discredits the whole idea.

**Nothing is written.** Output is queue items. The steward writes.
"""

from __future__ import annotations

import json
import re
import uuid
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Callable

from sqlalchemy import text as sqltext

if TYPE_CHECKING:  # pragma: no cover
    from ..db.session import TenantSession

#: Below this cosine similarity a schema-to-concept match is noise. Chosen so
#: `patients`→`Patient` clears it and `tariffs`→`Patient` does not; a floor low
#: enough to catch everything produces a queue nobody reads.
MATCH_FLOOR = 0.42

class ModelUnavailable(RuntimeError):
    """The induction model did not answer.

    Raised rather than returning an empty list, because "the model was
    unreachable" and "this document defines none of these concepts" are opposite
    findings that a caller must be able to tell apart. Returning `[]` for both
    is how an outage gets recorded as a clean review.
    """


#: A passage shorter than this rarely defines anything — it is a heading, a page
#: number, or a fragment. Sending it to a model is spend with no yield.
MIN_PASSAGE_CHARS = 120


@dataclass
class Proposal:
    """One proposed concept or link, with what justifies it."""

    kind: str                      # "schema_match" | "passage_definition"
    target_path: str               # the pack/lake concept this concerns
    target_title: str
    source_ref: str                # table name, or passage id
    confidence: float
    rationale: str
    evidence: dict[str, Any] = field(default_factory=dict)
    #: Set only for passage proposals: the passages that justified it, each with
    #: page and heading path so a steward can open the document at the right
    #: place instead of searching it.
    citations: list[dict[str, Any]] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind, "target_path": self.target_path,
            "target_title": self.target_title, "source_ref": self.source_ref,
            "confidence": round(self.confidence, 3), "rationale": self.rationale,
            "evidence": self.evidence, "citations": self.citations,
        }


# ---------------------------------------------------------------------------
#  1 · From discovered schemas — no model required
# ---------------------------------------------------------------------------
def _widths_present(scoped, *, lake_id=None, concept_ids=None) -> list[tuple[int, str]]:
    """The embedding widths this scope actually holds, with their columns.

    Comparisons must stay inside one width -- `halfvec` is fixed-width and a
    1536 vector is not comparable with a 2048 one -- so every similarity query
    runs once per width rather than once over a column it hopes is populated.

    Asked of the DATA, not of the bound model: a lake may hold both, because a
    product built before the second width was added keeps its 1536 vectors and
    nothing re-embeds them. Returning only the widths with rows means the extra
    pass costs nothing on a deployment that has only ever used one.
    """
    from ..db.types import EMBEDDING_COLUMNS  # noqa: PLC0415

    clauses = ["org_id = :org", "recorded_to IS NULL"]
    params: dict = {"org": scoped.org_id}
    if lake_id is not None:
        clauses.append("lake_id = :lake")
        params["lake"] = lake_id
    if concept_ids is not None:
        clauses.append("concept_id = ANY(:ids)")
        params["ids"] = list(concept_ids)

    rows = scoped.session.execute(
        sqltext(f"SELECT DISTINCT dim FROM helix_concept_embeddings "
                f" WHERE {' AND '.join(clauses)}"),
        params,
    ).all()
    return [(int(d), EMBEDDING_COLUMNS[int(d)])
            for (d,) in rows if int(d or 0) in EMBEDDING_COLUMNS]


def from_schemas(
    scoped: "TenantSession",
    *,
    lake_id: uuid.UUID,
    limit: int = 50,
) -> list[Proposal]:
    """Match extracted source tables against the lake's own concepts.

    Uses the embeddings that already exist, so this costs **zero model calls**:
    the concepts were embedded when they were written, and a source table's
    concept was embedded the same way. Similarity between two stored vectors is
    a database operation.

    Matches source-grounded concepts against authored ones only. A source table
    matching another source table is not induction — that is the reconciler's
    job, and mixing the two would raise the same pair on two queues.
    """
    # ONE WIDTH AT A TIME. Embeddings are partitioned across columns by width
    # (migration 0077) because `halfvec` is fixed-width, and a 1536 vector is
    # not comparable with a 2048 one. Both sides of this comparison must
    # therefore come from the same column, and the query runs once per width
    # that actually has rows.
    #
    # Written as a loop rather than a single query over `embedding` because the
    # failure it prevents is SILENT: a product embedded at 2048 leaves the 1536
    # column NULL, `<=>` against NULL yields NULL, and the query returns no
    # matches while looking perfectly healthy.
    rows: list = []
    for dim, column in _widths_present(scoped, lake_id=lake_id):
        rows += scoped.session.execute(
            sqltext(
                f"""
            WITH src AS (
                SELECT c.id, c.title, c.path, c.namespace,
                       c.frontmatter->>'resource' AS resource, e.{column} AS embedding
                  FROM helix_concepts c
                  JOIN helix_concept_embeddings e
                    ON e.concept_id = c.id AND e.org_id = c.org_id
                 WHERE c.org_id = :org AND c.lake_id = :lake
                   AND c.recorded_to IS NULL
                   -- Extracted FROM a source table. `resource` is what EXTRACT
                   -- writes and nothing else does, which makes it the honest
                   -- discriminator: an adopted pack concept also carries a
                   -- namespace (its pack key), so filtering on namespace alone
                   -- put every target on the source side and matched nothing.
                   AND c.frontmatter->>'resource' IS NOT NULL
                   AND e.dim = {dim} AND e.{column} IS NOT NULL
            ),
            tgt AS (
                SELECT c.id, c.title, c.path, nt.key AS node_type, c.description,
                       e.{column} AS embedding
                  FROM helix_concepts c
                  JOIN helix_concept_embeddings e
                    ON e.concept_id = c.id AND e.org_id = c.org_id
                  JOIN helix_node_type_registry nt
                    ON nt.id = c.node_type_id AND nt.org_id = c.org_id
                 WHERE c.org_id = :org AND c.lake_id = :lake
                   AND c.recorded_to IS NULL
                   -- Meaning that was authored or adopted, never read off a
                   -- table. This is what the source is being matched against.
                   AND c.frontmatter->>'resource' IS NULL
                   AND e.dim = {dim} AND e.{column} IS NOT NULL
            )
            SELECT src.title AS src_title, src.resource, src.namespace,
                   tgt.title AS tgt_title, tgt.path AS tgt_path,
                   tgt.node_type, tgt.description,
                   1 - (src.embedding <=> tgt.embedding) AS similarity
              FROM src CROSS JOIN tgt
             WHERE 1 - (src.embedding <=> tgt.embedding) >= :floor
             ORDER BY similarity DESC
             LIMIT :lim
            """
            ),
            {"org": scoped.org_id, "lake": lake_id,
             "floor": MATCH_FLOOR, "lim": limit},
        ).all()

    return [
        Proposal(
            kind="schema_match",
            target_path=r.tgt_path, target_title=r.tgt_title,
            source_ref=r.resource or f"{r.namespace}.{r.src_title}",
            confidence=float(r.similarity),
            rationale=(
                f"The source table {r.src_title!r} resembles the concept "
                f"{r.tgt_title!r} ({r.node_type}). Proposing a grounding link so "
                f"the concept can be answered from live data rather than from "
                f"documents alone."
            ),
            evidence={"similarity": round(float(r.similarity), 3),
                      "namespace": r.namespace, "node_type": r.node_type,
                      "measured_by": "cosine distance between stored embeddings"},
        )
        for r in rows
    ]


# ---------------------------------------------------------------------------
#  2 · From passages — guided extraction, one small model call per batch
# ---------------------------------------------------------------------------
_PROMPT = """You are matching passages from a document against a FIXED list of concepts.

CONCEPTS (you may ONLY use these exact paths):
{concepts}

PASSAGES:
{passages}

For each passage that DEFINES, CONSTRAINS or gives a rule about one of the
concepts above, output one row. Ignore passages that merely mention a concept in
passing — a definition states what something IS or what governs it.

Return ONLY a JSON array, no prose:
[{{"passage": <passage number>, "path": "<exact concept path from the list>",
   "confidence": <0.0-1.0>, "why": "<max 15 words>"}}]

Return [] if no passage defines any listed concept. Do not invent paths."""


def from_passages(
    scoped: "TenantSession",
    *,
    lake_id: uuid.UUID,
    complete: Callable[[str], str],
    max_passages: int = 12,
    max_concepts: int = 40,
) -> list[Proposal]:
    """Ask which passages define which of the lake's concepts.

    ``complete`` is injected — the module never resolves a model slot itself, so
    it is testable without a key and cannot make an ungoverned call.

    **Guided.** The model chooses from a supplied list of paths and is told not
    to invent. A path it returns that is not on the list is dropped and counted,
    because an extractor that invents concepts produces a private vocabulary per
    document and a graph that looks populated while being useless.

    Batched into ONE call. Per-passage calls cost N times as much and buy
    nothing: the model sees more context in a batch, not less.
    """
    concepts = scoped.session.execute(
        sqltext(
            """
            SELECT c.path, c.title, nt.key AS node_type, left(c.description, 110) AS blurb
              FROM helix_concepts c
              JOIN helix_node_type_registry nt
                ON nt.id = c.node_type_id AND nt.org_id = c.org_id
             WHERE c.org_id = :org AND c.lake_id = :lake AND c.recorded_to IS NULL
               AND nt.key IN ('Entity','Business Rule','Glossary Term','Metric','Process')
             ORDER BY c.path
             LIMIT :lim
            """
        ),
        {"org": scoped.org_id, "lake": lake_id, "lim": max_concepts},
    ).all()
    if not concepts:
        return []

    passages = scoped.session.execute(
        sqltext(
            """
            SELECT p.id, p.text, p.page_from, p.page_to, p.heading_path, p.kind
              FROM helix_passages p
             WHERE p.org_id = :org AND p.lake_id = :lake
               AND length(p.text) >= :minlen
             ORDER BY p.ordinal
             LIMIT :lim
            """
        ),
        {"org": scoped.org_id, "lake": lake_id,
         "minlen": MIN_PASSAGE_CHARS, "lim": max_passages},
    ).all()
    if not passages:
        return []

    valid = {c.path: c for c in concepts}
    prompt = _PROMPT.format(
        concepts="\n".join(
            f"- {c.path} | {c.title} ({c.node_type}) | {c.blurb or ''}" for c in concepts),
        # Truncated per passage. A definition is near the start of a passage; the
        # tail is examples, and paying for it on every call is waste.
        passages="\n\n".join(
            f"[{i}] (p.{p.page_from}, {p.heading_path or 'no heading'})\n"
            f"{' '.join(p.text.split())[:420]}"
            for i, p in enumerate(passages)),
    )

    raw = complete(prompt)
    rows = _parse_rows(raw)

    out: list[Proposal] = []
    for row in rows:
        path = str(row.get("path", ""))
        if path not in valid:
            # Dropped, not coerced. A near-miss path is the model inventing, and
            # fuzzy-matching it back onto a real concept would launder the
            # invention into a citation.
            continue
        try:
            idx = int(row.get("passage", -1))
        except (TypeError, ValueError):
            continue
        if not 0 <= idx < len(passages):
            continue

        p = passages[idx]
        target = valid[path]
        out.append(Proposal(
            kind="passage_definition",
            target_path=path, target_title=target.title,
            source_ref=str(p.id),
            confidence=_clamp(row.get("confidence")),
            rationale=str(row.get("why", ""))[:160],
            evidence={"passage_kind": p.kind, "extracted_by": "guided"},
            citations=[{
                "passage_id": str(p.id),
                "page_from": p.page_from, "page_to": p.page_to,
                "heading_path": p.heading_path,
                # The sentence itself, so the steward reads the source rather
                # than the model's paraphrase of it.
                "quote": " ".join(p.text.split())[:300],
            }],
        ))
    return out


# ---------------------------------------------------------------------------
#  Resolving the model — through the slot, never from a setting
# ---------------------------------------------------------------------------
SLOT = "graph.induct"


def _reasoning_tokens(out: Any) -> int:
    """Reasoning tokens off a completion, or 0 when the provider omits them.

    Billed as completion tokens and NOT visible in the text, so a build whose
    cost tripled with no change in output is otherwise unexplainable.
    """
    try:
        return int(
            (((out.raw or {}).get("usage") or {}).get("completion_tokens_details") or {})
            .get("reasoning_tokens", 0) or 0
        )
    except Exception:  # noqa: BLE001
        return 0


def completer(
    scoped: "TenantSession",
    slot: str = SLOT,
    *,
    fallback: str = "[]",
    # See client.completion: a reasoning model needs headroom for the
    # thinking that precedes its first output token.
    max_tokens: int = 4000,
    # WHAT CAUSED THE CALL, for the usage ledger. All optional: a completion
    # from a console has no job, a lake-level call has no product, and a caller
    # that cannot say must not be forced to invent one — an invented key is
    # worse for accounting than a null. A caller that omits them still gets its
    # tokens counted, just not attributed.
    lake_id: "uuid.UUID | None" = None,
    product_id: "uuid.UUID | None" = None,
    job_id: "uuid.UUID | None" = None,
) -> Callable[[str], str] | None:
    """A callable that completes one prompt, or ``None`` if nothing is bound.

    `slot` is a parameter rather than a constant because every model call in the
    product resolves the same way — through the allowlist, the ledger and the
    swap-without-deploy machinery — and a second copy of this function for a
    second slot would be a second place for that governance to drift.

    Resolved through the task slot so an induction run is governed by the same
    allowlist, ledger and swap-without-deploy machinery as every other model
    call. Returning ``None`` rather than raising is deliberate: with no model
    bound, schema induction still works and costs nothing, and a caller should
    degrade to it rather than fail.
    """
    from ..connect import vault
    from ..model import client as model_client

    from ..model import selection

    # The lake/product this call belongs to, passed EXPLICITLY.
    #
    # `scope_row` otherwise reads a ContextVar set by middleware from the
    # request path, and a ContextVar does not survive into a worker thread
    # or a detached task. The ontology engine runs in both, so a lake that
    # HAD chosen a model was told "no model is reachable" — the resolution
    # fell through to the org slot mapping, which the Model Fabric never
    # writes, and synthesis returned zero of everything.
    row = selection.override_row(
        scoped, slot, lake=lake_id, product=product_id,
    ) or scoped.session.execute(
        sqltext(
            """
            SELECT r.id, r.model_name, r.base_url, r.credential_ref, r.status,
                   r.provider
              FROM helix_task_slot_mappings m
              JOIN helix_models r
                ON r.org_id = m.org_id AND r.id = m.model_endpoint_id
             WHERE m.org_id = :org AND m.slot_key = :slot
             ORDER BY m.fallback_order
             LIMIT 1
            """
        ),
        {"org": scoped.org_id, "slot": slot},
    ).first()
    if row is None or row.status != "active":
        return None

    api_key = vault.model_api_key(scoped, row.credential_ref, row.id)
    provider = getattr(row, "provider", None)

    # HOW HARD THIS MODEL MAY BE PUSHED, decided once, here, where the binding
    # is known -- and attached to the callable so every pass downstream reads
    # it off what it was handed rather than resolving the binding a second
    # time. A free tier is rate-limited by design; fanning out against one
    # turns batches into 429s, and a batch that exhausts its retries comes back
    # degraded, which is evidence the model never saw. See `model/pacing.py`.
    from ..model.pacing import pace_for  # noqa: PLC0415

    pace = pace_for(getattr(row, "model_name", None), provider)

    # THE UNDERSTUDIES, in the order the operator chose. Sent as OpenRouter's
    # `models` array, which fails over inside ONE request -- so a model whose
    # single endpoint has dropped out, or which is rate-limited on its own
    # per-minute allowance, is routed around without a second round trip.
    #
    # Absent on a registration that names none, and on every registration made
    # before the column existed, so this is `None` far more often than not.
    fallbacks = list(getattr(row, "fallback_models", None) or []) or None

    # The usage buffer. A plain list, closed over as a plain value — see the
    # note inside `_complete` for why nothing here may be a session.
    sink: list[dict[str, Any]] = []

    def _complete(prompt: str) -> str:
        out = model_client.complete(
            base_url=row.base_url, api_key=api_key, model_name=row.model_name,
            prompt=prompt,
            # `fallback` is required by the client: every completion must say
            # what it degrades TO, so a model outage produces a stated absence
            # rather than a silent empty string somewhere downstream.
            fallback=fallback,
            # A classification result is a short JSON array, so the default cap
            # is tight. Callers that legitimately produce more — document
            # drafting emits many typed objects at once — raise it explicitly
            # rather than every call paying for the worst case.
            max_tokens=max_tokens, temperature=0.0,
            fallbacks=fallbacks,
            # 300s, not 60. A reasoning model thinks before it writes, and
            # the thinking is inside the request: measured here, gpt-5-mini
            # exceeded 60s on a nine-table ontology prompt and the read
            # timed out mid-thought. A timeout is reported as
            # ModelUnavailable, so this presented as 'the model degraded'
            # for a model that was working, merely slowly.
            timeout=300,
        )
        # ---- ACCOUNTING: BUFFERED HERE, WRITTEN BY THE CALLER -------------- #
        #
        # `Completion` carries `prompt_tokens`, `completion_tokens`,
        # `latency_ms` and `model_name`, and this function used to end at
        # `return out.text` — discarding all of it. The platform therefore had
        # token BUDGETS and no token ACCOUNTING: it could refuse a call for
        # being too large and could not say what a build had cost.
        #
        # **NO SESSION IS TOUCHED HERE, and that is not a detail.** This closure
        # is called from three threads at once by the ontology engine, and a
        # SQLAlchemy session written from several threads corrupts — far worse
        # than being slow. The first version of this wrote the ledger row
        # inline and broke that invariant; the suite caught it.
        #
        # So the closure appends PLAIN VALUES to a list. `list.append` is atomic
        # under the GIL, which is exactly the guarantee needed and no more. The
        # caller drains it with `usage.flush` on its own thread, after the
        # concurrent section.
        #
        # Buffered even for a DEGRADED call, deliberately: the provider billed
        # for whatever was produced before it stopped, so recording only
        # successes understates spend at exactly the moment something is going
        # wrong.
        sink.append({
            "slot": slot,
            "model_name": out.model_name,
            # NULL unless a fallback actually served this call, so
            # `WHERE served_by_model IS NOT NULL` is "calls that fell back".
            "served_by_model": out.served_by,
            "provider": provider,
            "prompt_tokens": out.prompt_tokens,
            "completion_tokens": out.completion_tokens,
            "reasoning_tokens": _reasoning_tokens(out),
            "latency_ms": out.latency_ms,
            "fallback_reason": out.fallback_reason,
            "has_text": bool((out.text or "").strip()),
            "lake_id": lake_id,
            "product_id": product_id,
            "job_id": job_id,
        })

        # `Completion` reports degradation through `fallback_reason`, not
        # through an `ok` flag. Testing for `ok` with a default of False threw
        # away every SUCCESSFUL response and returned the empty-array fallback
        # — indistinguishable, downstream, from a document that defines nothing.
        if out.fallback_reason:
            raise ModelUnavailable(
                f"The induction model degraded: {out.fallback_reason}. No "
                f"proposals were produced, and this is NOT the same as finding "
                f"nothing to propose."
            )
        return out.text or ""

    # The buffer, reachable from the callable so `usage.flush(scoped, complete)`
    # needs nothing else. A caller that never flushes simply gets no accounting
    # for its calls — the previous behaviour — rather than a broken one.
    _complete.usage_sink = sink  # type: ignore[attr-defined]
    # Travels WITH the callable, for the same reason the sink does: the passes
    # are handed a function, not a registration, and re-resolving the binding
    # in each of them would be a second place for the two to disagree.
    _complete.pace = pace  # type: ignore[attr-defined]
    return _complete


def _clamp(v: Any) -> float:
    try:
        return max(0.0, min(1.0, float(v)))
    except (TypeError, ValueError):
        return 0.5


def _parse_rows(raw: str) -> list[dict]:
    """Pull the JSON array out of whatever the model returned.

    Models wrap JSON in prose and fences however clearly they are told not to,
    and a parse failure here would silently mean "no proposals" — which reads
    as a clean document rather than as a broken parser.
    """
    if not raw:
        return []
    text = raw.strip()
    fence = re.search(r"```(?:json)?\s*(.*?)```", text, re.S)
    if fence:
        text = fence.group(1).strip()
    start, end = text.find("["), text.rfind("]")
    if start == -1 or end <= start:
        return []
    try:
        parsed = json.loads(text[start:end + 1])
    except json.JSONDecodeError:
        return []
    return [r for r in parsed if isinstance(r, dict)]


# ---------------------------------------------------------------------------
#  Persistence — into the EXISTING queue, as the existing producer kind
# ---------------------------------------------------------------------------
#: `ai_authored_verify` is already one of the queue's producer kinds and means
#: exactly this: a machine drafted something and a human must verify it. Adding
#: an `induction` kind would need a migration and would give induction its own
#: inbox — and a second inbox is how a review queue loses its audience.
QUEUE_KIND = "ai_authored_verify"


def enqueue(
    scoped: "TenantSession",
    *,
    lake_id: uuid.UUID,
    proposals: list[Proposal],
    product_id: uuid.UUID | None = None,
) -> dict[str, int]:
    """Put proposals in the review queue. **Writes no concepts and no edges.**

    Deduped by `(lake, kind, target, source)`. Re-running induction on an
    unchanged corpus must not multiply the queue — re-enqueueing an open item
    bumps its confidence and evidence instead, which is the behaviour the queue
    contract already specifies for every other producer.
    """
    written = 0
    bumped = 0
    for p in proposals:
        dedupe = f"induct:{lake_id}:{p.kind}:{p.target_path}:{p.source_ref}"
        existing = scoped.session.execute(
            sqltext(
                """
                SELECT id FROM helix_review_queue_items
                 WHERE org_id = :org AND lake_id = :lake
                   AND product_id IS NOT DISTINCT FROM :pid
                   AND dedupe_key = :dk
                   AND state IN ('open', 'claimed')
                """
            ),
            {"org": scoped.org_id, "lake": lake_id, "pid": product_id,
             "dk": dedupe},
        ).scalar()

        evidence = {**p.evidence, "citations": p.citations,
                    "target_path": p.target_path, "source_ref": p.source_ref,
                    "rationale": p.rationale}

        if existing:
            scoped.session.execute(
                sqltext(
                    """
                    UPDATE helix_review_queue_items
                       SET confidence = GREATEST(confidence, :conf),
                           evidence_refs = CAST(:ev AS jsonb),
                           updated_at = now()
                     WHERE org_id = :org AND id = :id
                    """
                ),
                {"conf": p.confidence, "ev": json.dumps(evidence, default=str),
                 "org": scoped.org_id, "id": existing},
            )
            bumped += 1
            continue

        scoped.session.execute(
            sqltext(
                """
                INSERT INTO helix_review_queue_items
                    (id, org_id, lake_id, product_id, kind, dedupe_key,
                     subject_kind, title, summary, origin_signal, channel,
                     evidence_refs, confidence, state, data_class)
                VALUES (:id, :org, :lake, :pid, :kind, :dk,
                        'concept', :title, :summary, :origin, 'induction',
                        CAST(:ev AS jsonb), :conf, 'open', 'operational_metadata')
                """
            ),
            {
                "id": uuid.uuid4(), "org": scoped.org_id, "lake": lake_id,
                "pid": product_id, "kind": QUEUE_KIND, "dk": dedupe,
                "title": (f"Ground {p.target_title!r} in {p.source_ref.split(':')[-1]}"
                          if p.kind == "schema_match"
                          else f"{p.target_title!r} is defined in a document"),
                "summary": p.rationale,
                "origin": p.kind,
                "ev": json.dumps(evidence, default=str),
                "conf": p.confidence,
            },
        )
        written += 1

    return {"queued": written, "updated": bumped, "concepts_written": 0}
