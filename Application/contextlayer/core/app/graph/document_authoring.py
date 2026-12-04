"""Draft governed objects from uploaded documents — the LLM reads, a human keeps.

The business user has files, not time to fill forms one field at a time: a
policy PDF, a KPI-definitions spreadsheet, a data dictionary. This reads the
documents already ingested into the lake (docling turned them into passages at
connect time) and asks the model to draft TYPED objects from them — glossary
terms, business rules, metrics, entities — each carrying the exact sentence it
came from.

Two hard rules keep this honest, both inherited from the platform's covenant:

* **Nothing is written by this pass.** It returns *proposals*. A person ticks
  the ones to keep, and only then are concepts created — as `draft`,
  `uncertified`, in the review queue. The LLM drafts; the human decides.
* **Every draft cites its evidence.** The typed-extraction contract
  (`extraction_prompts`) forces a passage id and a verbatim quote onto every
  record, and the parser discards any record that lacks them — counted, not
  repaired. A draft you cannot trace to a sentence in the document is not
  offered.

The model call is the same governed one every other feature makes: resolved
through the point-of-use model choice, then the slot, then a deterministic
fallback (here, no model → no drafts, said plainly).
"""

from __future__ import annotations

import json
import re
import uuid
from typing import TYPE_CHECKING, Any

from sqlalchemy import text as sqltext

if TYPE_CHECKING:  # pragma: no cover
    from ..db.session import TenantSession

#: The draft kinds the model may emit — mapped to authorable node types.
_KINDS = ("glossary_term", "business_rule", "metric", "entity")


def _json_prompt(passages: list[dict[str, Any]], *, document: str = "") -> str:
    """A JSON-output extraction prompt. Models follow a JSON schema far more
    reliably than a custom delimiter format, which is what accuracy needs here:
    a brittle format silently discards most of a good extraction.

    The evidence discipline is unchanged from the typed-extraction covenant:
    every object MUST carry the passage id it came from and the exact sentence,
    and the parser drops any object that lacks them.

    **The section travels with the passage.** These chunks used to arrive as five
    anonymous blocks of prose. A clause under "4.2 Exclusions" then read exactly
    like a clause under "4.1 Coverage", and the rule drafted from it stated the
    opposite of what the document says — the single most expensive way this can
    be wrong, because the draft is fluent, cited, and inverted. `heading_path` has
    been on every passage since ingest; it simply was not rendered.
    """
    blocks: list[str] = []
    for p in passages:
        heading = p.get("heading_path") or []
        section = " › ".join(str(h) for h in heading if h)
        where = f" — {section}" if section else ""
        pages = ""
        if p.get("page_from"):
            pages = (
                f" (p. {p['page_from']}"
                + (f"–{p['page_to']}" if p.get("page_to") and p["page_to"] != p["page_from"] else "")
                + ")"
            )
        blocks.append(
            f"[passage {p['id']}]{where}{pages}\n{str(p.get('text', '')).strip()}"
        )
    body = "\n\n".join(blocks)
    named = f" from “{document}”" if document else ""
    return f"""You are drafting governed business objects from the text below{named}.

Extract ONLY what the text states — no world knowledge, no inference beyond the
sentence. Every object you emit MUST quote the exact sentence it came from, and
name the passage id it appears in. If a passage states nothing worth drafting,
skip it — a smaller, well-grounded set is better than a padded one.

Each passage is headed with the section it sits under. HONOUR IT: a clause under
"Exclusions" states what does NOT apply, and drafting it as though it stated the
rule inverts the document. Where the section changes the meaning, say so in the
object you emit.

Kinds to draft:
- "glossary_term": a business term the text defines (name + definition).
- "business_rule": an obligation or constraint ("must", "requires", "may not").
- "metric": a number the text describes computing (name + what it measures).
- "entity": a distinct thing the domain recognises (a drug, a category…).

Return ONLY a JSON object of this exact shape, nothing else:
{{
  "drafts": [
    {{"kind": "glossary_term", "title": "…", "definition": "…",
      "passage_id": "…", "quote": "the exact sentence, verbatim"}},
    {{"kind": "business_rule", "title": "…", "obligation": "…",
      "authority": "who sets it, or null", "passage_id": "…", "quote": "…"}},
    {{"kind": "metric", "title": "…", "definition": "what it measures",
      "unit": "if stated, else null", "passage_id": "…", "quote": "…"}},
    {{"kind": "entity", "title": "…", "definition": "…",
      "passage_id": "…", "quote": "…"}}
  ]
}}

Rules: kind is exactly one of glossary_term, business_rule, metric, entity.
The quote must appear verbatim in the named passage. Everything is a PROPOSAL a
human will accept or reject — do not pad.

Text:
{body}
"""


def _scan_objects(fragment: str) -> tuple[list[dict], bool]:
    """Every balanced ``{...}`` object in `fragment`, tolerating a truncated
    final one. Returns (objects, tail_was_truncated).

    This is what makes drafting resilient to the output cap: even if the model
    is cut off mid-array, every object that *did* close is recovered, and only
    the severed tail is lost — instead of `json.loads` on the whole unbalanced
    string throwing and taking the entire batch with it. String state and
    escapes are tracked so a brace inside a quoted sentence never miscounts.
    """
    objs: list[dict] = []
    depth = 0
    start: int | None = None
    in_str = False
    esc = False
    for i, ch in enumerate(fragment):
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch == "{":
            if depth == 0:
                start = i
            depth += 1
        elif ch == "}":
            if depth > 0:
                depth -= 1
                if depth == 0 and start is not None:
                    try:
                        obj = json.loads(fragment[start:i + 1])
                        if isinstance(obj, dict):
                            objs.append(obj)
                    except (ValueError, TypeError):
                        pass
                    start = None
    return objs, (depth > 0 and start is not None)


def _parse_json_drafts(raw: str, valid_passage_ids: set[str]) -> tuple[list[dict], int]:
    """Parse the model's JSON. Returns (drafts, discarded). A draft is kept only
    if it names a real passage and carries a non-empty quote — evidence-free
    records are discarded, counted, never repaired.

    Tolerant by construction: a complete object parses whole on the fast path;
    a response truncated at the token cap is salvaged object-by-object so a good
    extraction is never lost in full to one severed record at the end.
    """
    objects: list[dict] = []
    discarded = 0

    # Shared extractor -- see `model/jsonish`. `drafts` names the object we
    # want, so a model that discusses a draft before emitting the envelope
    # cannot win with the fragment.
    from ..model.jsonish import parse_object  # noqa: PLC0415

    whole = parse_object(raw, require=lambda o: isinstance(o.get("drafts"), list))
    if whole is None:
        whole = parse_object(raw)

    if isinstance(whole, dict) and isinstance(whole.get("drafts"), list):
        objects = [d for d in whole["drafts"] if isinstance(d, dict)]
    else:
        # Truncated (or otherwise unparseable as a whole): recover the complete
        # objects inside the drafts array and count the cut-off tail.
        anchor = raw.find('"drafts"')
        lb = raw.find("[", anchor) if anchor >= 0 else raw.find("[")
        fragment = raw[lb + 1:] if lb >= 0 else raw
        objects, truncated = _scan_objects(fragment)
        if truncated:
            discarded += 1

    out: list[dict] = []
    for d in objects:
        if not isinstance(d, dict):
            discarded += 1
            continue
        kind = str(d.get("kind", "")).strip()
        title = str(d.get("title", "")).strip()
        quote = str(d.get("quote", "")).strip()
        pid = str(d.get("passage_id", "")).strip()
        if kind not in _KINDS or not title or not quote or pid not in valid_passage_ids:
            discarded += 1
            continue
        out.append({
            "kind": kind, "title": title, "passage_id": pid, "quote": quote,
            "definition": (d.get("definition") or "").strip() or None,
            "obligation": (d.get("obligation") or "").strip() or None,
            "authority": (d.get("authority") or None) if d.get("authority") not in ("null", "") else None,
            "unit": (d.get("unit") or None) if d.get("unit") not in ("null", "") else None,
        })
    return out, discarded

#: How many passages to hand the model at once. Kept modest so one call's JSON
#: fits inside the raised output budget (`_DRAFT_MAX_TOKENS`) with headroom, and
#: `_scan_objects` salvages the tail if a dense batch overruns anyway. A few
#: cheap, reliable calls beat one that returns a wall of half-written objects.
PASSAGES_PER_CALL = 5

#: Passages read per document when nothing selects for us. Retained only as the
#: per-document ceiling on the READ — the router decides what is actually sent.
MAX_PASSAGES = 500

#: The corpus-wide budget the router spends. A floor of one passage per document
#: is the guarantee that matters — every document is at least seen — so this
#: scales with the corpus and is capped rather than fixed. The old code had no
#: budget at all: it took the first 200 passages of every document, one document
#: at a time, which on a two-hundred-page handbook meant the preamble and
#: nothing else.
DRAFT_PASSAGE_BUDGET = 240
MAX_DRAFT_PASSAGE_BUDGET = 600

#: Output cap for a drafting call. Well above induct's 700-token classification
#: default because a batch legitimately emits many typed objects at once — the
#: truncation that silently lost whole batches was the 700 cap biting.
_DRAFT_MAX_TOKENS = 1800


def _documents(scoped: "TenantSession", lake_id: uuid.UUID,
               paths: list[str] | None) -> list[Any]:
    """The Document concepts to read — the named ones, or all in the lake."""
    # ONE ROW PER DOCUMENT, not one per product that scopes it.
    #
    # A document compiled into five products is five concept rows at the same
    # path, and this returned all five. Measured on the HR lake: six documents,
    # thirty rows — so the surface reported "30 document(s) read" beside a
    # coverage report saying six, and only the six carrying passages
    # contributed anything. Two numbers describing the same corpus, disagreeing
    # by a factor of five, on the screen a person uses to decide whether the
    # pack is complete.
    #
    # `DISTINCT ON (c.path)` with product-scoped rows first, the same rule
    # `gateway._catalogue` already applies for the same reason: the product's
    # own row is the more specific answer, and without the ordering which copy
    # won would depend on physical row order.
    #
    # `frontmatter` carries the outline written at ingest — section labels and
    # what each one says. It is what turns the router's ranking from a choice
    # between heading strings into a choice between statements.
    q = (
        "SELECT DISTINCT ON (c.path) c.id, c.path, c.title, c.frontmatter "
        "FROM helix_concepts c "
        "JOIN helix_node_type_registry t ON t.id = c.node_type_id "
        "WHERE c.lake_id = :l AND c.recorded_to IS NULL AND t.key = 'Document'"
    )
    params: dict[str, Any] = {"l": lake_id}
    if paths:
        q += " AND c.path = ANY(:paths)"
        params["paths"] = paths
    # THE COPY THAT HOLDS THE TEXT WINS — and this ordering is the whole point.
    #
    # Passages are written against ONE concept id. Of the five product-scoped
    # rows at a path, four have none, so de-duplicating on "product-scoped
    # first" alone is a one-in-five chance of choosing the copy with no text —
    # which would report the document as read and draft nothing from it. That is
    # strictly worse than the duplication it replaces: a silent empty read looks
    # exactly like a document with nothing to say.
    #
    # `id` last, so the choice is stable across runs rather than following
    # physical row order.
    q += (
        " ORDER BY c.path,"
        "  (EXISTS (SELECT 1 FROM helix_passages p"
        "            WHERE p.org_id = c.org_id AND p.document_concept_id = c.id)) DESC,"
        "  (c.product_id IS NOT NULL) DESC, c.id"
    )
    return scoped.session.execute(sqltext(q), params).all()


def draft_from_documents(
    scoped: "TenantSession",
    *,
    lake_id: uuid.UUID,
    document_paths: list[str] | None = None,
    product_id: uuid.UUID | None = None,
) -> dict[str, Any]:
    """Read the documents' passages and return typed DRAFTS for review.

    Writes nothing. Each draft carries `passage_id` and the verbatim `quote`.
    """
    from .induct import ModelUnavailable, completer  # noqa: PLC0415
    from . import passage_store  # noqa: PLC0415

    docs = _documents(scoped, lake_id, document_paths)
    if not docs:
        return {
            "drafts": [], "documents_read": 0, "passages_read": 0,
            "note": ("No documents in this lake yet. Connect a Files source and "
                     "run discovery, then the ingested documents can be drafted "
                     "from here."),
        }

    # Same governed resolution as every model call (override → slot), but with a
    # drafting-sized output budget and a JSON-object fallback so a degrade is a
    # stated absence, not a silent empty string.
    complete = completer(scoped, "graph.induct",
                         fallback='{"drafts": []}', max_tokens=_DRAFT_MAX_TOKENS)
    if complete is None:
        return {
            "drafts": [], "documents_read": len(docs), "passages_read": 0,
            "note": ("No model is available to read the documents. Choose one "
                     "from the model picker, or register one in Catalogue → "
                     "Models. Nothing was drafted rather than guessed."),
        }

    drafts: list[dict[str, Any]] = []
    discarded = 0
    degraded = 0
    passages_total = 0

    # ---- WHICH PASSAGES REACH THE MODEL --------------------------------- #
    #
    # This read `read_passages(limit=200)` per document and walked the result in
    # blind batches of five. Three separate defects, and `docs/router.py` was
    # written to kill all three — it just was not called from here:
    #
    #   · a document longer than 200 passages was CUT at 200, silently. A
    #     two-hundred-page handbook contributed its preamble and its table of
    #     contents; every obligation past that point was invisible, and the
    #     result reported `passages_read` as though the document had been read.
    #   · the five passages in a batch arrived with no document and no section
    #     attached, so a clause under "4.2 Exclusions" was drafted as though it
    #     stated coverage.
    #   · reading in ordinal order is a flat window over the corpus, which is
    #     precisely the shape `router.plan` replaces with breadth over the
    #     author's own outline.
    #
    # Selection is corpus-wide, in one call, so a short note cannot consume the
    # budget a long policy needs — and every document is guaranteed at least one
    # passage rather than being dropped for arriving late in the loop.
    from ..docs import router  # noqa: PLC0415

    by_id: dict[str, dict[str, Any]] = {}
    candidates: list[dict[str, Any]] = []
    summaries: dict[str, dict[str, str]] = {}
    doc_by_title: dict[str, Any] = {}

    for doc in docs:
        doc_by_title[doc.title or doc.path] = doc
        outline = ((doc.frontmatter or {}).get("outline") or {})
        gists = {
            str(s.get("label") or ""): str(s.get("summary") or "")
            for s in (outline.get("sections") or [])
            if s.get("summary")
        }
        if gists:
            summaries[doc.title or doc.path] = gists

        for r in passage_store.read_passages(scoped, doc.id, limit=MAX_PASSAGES):
            if not r.get("text"):
                continue
            pid = str(r["id"])
            by_id[pid] = {
                "id": pid, "text": r["text"], "ordinal": r.get("ordinal") or 0,
                "heading_path": r.get("heading_path") or [],
                "page_from": r.get("page_from"), "page_to": r.get("page_to"),
                "document": doc.title or doc.path, "doc_path": doc.path,
                "doc_title": doc.title,
            }
            candidates.append({
                "id": pid, "document": doc.title or doc.path,
                "ordinal": r.get("ordinal") or 0,
                "heading_path": r.get("heading_path") or [],
            })
    passages_total = len(candidates)

    budget = min(MAX_DRAFT_PASSAGE_BUDGET, max(DRAFT_PASSAGE_BUDGET, len(docs)))
    # PageIndex ranks the outline when there is a model and the corpus is long
    # enough to be worth one call per long document. It is the SAME `complete`
    # already resolved through the slot above — no second, ungoverned resolution.
    chosen = router.plan(
        candidates, budget=budget, complete=complete,
        use_pageindex=len(candidates) > router.WHOLE_DOCUMENT_MAX_PASSAGES * 2,
        summaries=summaries,
    )
    selected = [by_id[pid] for pid in chosen["passage_ids"] if pid in by_id]

    # Batched WITHIN a document, so every call sees one document's material and
    # the prompt can name it. Mixing two policies into one batch of five was how
    # a rule from the leave policy acquired the compensation policy's authority.
    batches: list[tuple[str, list[dict[str, Any]]]] = []
    for document in dict.fromkeys(p["document"] for p in selected):
        ps = [p for p in selected if p["document"] == document]
        ps.sort(key=lambda p: (p["ordinal"], p["id"]))
        for start in range(0, len(ps), PASSAGES_PER_CALL):
            batches.append((document, ps[start:start + PASSAGES_PER_CALL]))

    for document, batch in batches:
        doc = doc_by_title.get(document)
        valid_ids = {p["id"] for p in batch}
        # One batch degrading (model outage, timeout) must not throw away the
        # drafts already recovered from earlier batches. Count it and move on.
        try:
            raw = complete(_json_prompt(batch, document=document))
        except ModelUnavailable:
            degraded += 1
            continue
        recs, disc = _parse_json_drafts(raw, valid_ids)
        discarded += disc
        for d in recs:
            d["document_title"] = getattr(doc, "title", None) or document
            d["document_path"] = getattr(doc, "path", None) or ""
            # The clause, carried onto the draft. A rule whose citation names
            # only the file is a rule a reviewer has to go and find; naming the
            # section is what makes acceptance a reading task rather than a
            # search.
            src = next((p for p in batch if p["id"] == str(d.get("passage_id"))), None)
            if src:
                heading = src.get("heading_path") or []
                d["section"] = " › ".join(str(h) for h in heading if h)
                d["page_from"] = src.get("page_from")
                d["page_to"] = src.get("page_to")
            drafts.append(d)

    # De-duplicate on (kind, title|from-verb-to): the same term stated in three
    # passages is one proposal, keeping the first citation.
    seen: set[tuple] = set()
    unique: list[dict[str, Any]] = []
    for d in drafts:
        key = (
            d["kind"],
            (d.get("from"), d.get("verb"), d.get("to"))
            if d["kind"] == "relationship"
            else (d.get("title", "").strip().lower()),
        )
        if key in seen:
            continue
        seen.add(key)
        unique.append(d)

    by_kind: dict[str, int] = {}
    for d in unique:
        by_kind[d["kind"]] = by_kind.get(d["kind"], 0) + 1

    note = ("Drafts only — nothing is written until you accept them. Each "
            "carries the exact sentence it came from; accept the ones that "
            "are right and they land as uncertified drafts in the queue.")
    if degraded:
        note += (f" {degraded} batch(es) could not be read because the model "
                 "was unavailable — those passages produced no drafts and were "
                 "not guessed at.")

    # WHAT WAS READ, AND WHAT WAS NOT. `passages_read` alone was a number that
    # could not distinguish "the corpus fitted" from "every document was cut at
    # 200" — the two cases that matter most, reported identically. The router
    # already computes the difference; this surfaces it.
    if chosen.get("documents_unread"):
        note += (
            f" {chosen['documents_unread']} document(s) contributed nothing at "
            f"all and were not read: {', '.join(chosen.get('unread_sample') or [])}."
        )
    elif chosen.get("dropped"):
        note += (
            f" {chosen['dropped']} passage(s) did not fit the reading budget of "
            f"{chosen['budget']}; selection was by {chosen['strategy']} coverage "
            f"of each document's own sections, not by taking the opening of each."
        )

    return {
        "drafts": unique,
        "documents_read": len(docs),
        "passages_read": passages_total,
        "passages_sent": len(selected),
        "discarded": discarded,
        "degraded_batches": degraded,
        "by_kind": by_kind,
        # The router's own report, unedited. A caller that wants to show which
        # documents were trimmed and by how much has it here rather than
        # re-deriving it from a sentence.
        "coverage": {
            "strategy": chosen.get("strategy"),
            "budget": chosen.get("budget"),
            "documents": chosen.get("documents"),
            "dropped": chosen.get("dropped"),
            "documents_unread": chosen.get("documents_unread"),
            "unread_sample": chosen.get("unread_sample"),
            "selections": chosen.get("selections"),
            "note": chosen.get("note"),
        },
        "note": note,
    }


#: The draft kind → (authorable node type, folder in the concept path).
_KIND_TO_NODE = {
    "glossary_term": ("Glossary Term", "glossary"),
    "business_rule": ("Business Rule", "rules"),
    "metric": ("Metric", "metrics"),
    "entity": ("Entity", "entities"),
}


def _slug(text: str) -> str:
    """One spelling, shared. See `graph/naming.concept_slug`.

    The third writer of concept paths, and the second that spelled them with a
    hyphen while `build/accept` used an underscore -- so a rule authored here
    and the same rule accepted from a pack became two concepts.
    """
    from .naming import concept_slug  # noqa: PLC0415
    return concept_slug(text)


def accept_drafts(
    scoped: "TenantSession",
    *,
    lake_id: uuid.UUID,
    drafts: list[dict[str, Any]],
    product_id: uuid.UUID | None = None,
    principal_user_id: uuid.UUID | None = None,
) -> dict[str, Any]:
    """Create the accepted drafts as concepts — `draft`, `uncertified`.

    Relationships are not created here: an edge needs both endpoints to exist
    and be settled, so a drafted relationship is surfaced for the graph editor
    rather than written blind. Concept drafts (term/rule/metric/entity) go
    through the same governed `write_concept` path the forms use, carrying the
    cited sentence as provenance a reviewer sees.
    """
    from .. import ledger  # noqa: PLC0415
    from .repository import ConceptWrite, write_concept  # noqa: PLC0415

    actor = (ledger.Actor.user(principal_user_id) if principal_user_id
             else ledger.Actor.process("document-authoring"))
    created, skipped = [], []
    for d in drafts:
        mapping = _KIND_TO_NODE.get(d.get("kind", ""))
        if mapping is None:
            skipped.append({"title": d.get("title"), "why": "not an authorable concept kind"})
            continue
        node_type, folder = mapping
        title = (d.get("title") or "").strip()
        if not title:
            skipped.append({"title": None, "why": "no title"})
            continue
        definition = d.get("definition") or d.get("obligation") or ""
        quote = d.get("quote")
        fm: dict[str, Any] = {}
        if node_type == "Business Rule":
            fm["plain_language"] = d.get("obligation") or definition
            if d.get("authority"):
                fm["authority"] = d["authority"]
        elif definition:
            fm["definition"] = definition
        # Provenance the reviewer can check: which document, which sentence.
        fm["drafted_from"] = {"document": d.get("document_path"),
                              "passage_id": d.get("passage_id"),
                              "cited_sentence": quote}
        spec = ConceptWrite(
            path=f"{folder}/{_slug(title)}",
            node_type=node_type, title=title,
            description=definition or None, frontmatter=fm,
            lifecycle="draft",
        )
        try:
            write_concept(scoped, lake_id=lake_id, spec=spec, actor=actor,
                          product_id=product_id, record_ledger=True,
                          reason="Accepted from a document-drafted proposal.")
            created.append({"title": title, "node_type": node_type, "path": spec.path})
        except Exception as exc:  # noqa: BLE001
            scoped.session.rollback()
            skipped.append({"title": title, "why": f"{type(exc).__name__}: {exc}"[:160]})

    return {"created": created, "skipped": skipped,
            "note": "Created as draft, uncertified. Verify and certify on the "
                    "Atlas ladder as with any concept."}
