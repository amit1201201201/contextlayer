"""Meaning that only the documents hold.

The first cut of this engine grounded everything in **columns**, and that was
too narrow by half. A schema tells you what is *stored*; it does not tell you
what any of it *means*, what the business is obliged to do, or how a number is
supposed to be computed. Those live in the policy documents, the reference
spreadsheets and the procedure notes — and a governed context layer that reads
only the schema is a data dictionary with extra steps.

Concretely, the column-only gate rejected a governing document type as "cites no
column that exists", which was the rule working exactly as written and exactly
wrong: the thing is real, it appears across several documents, and it has no
column because that kind of thing is not a row.

So there are two admissible kinds of evidence, and they are held to the same
standard:

* a **column** that exists in the profile, or
* a **passage** that exists, quoted verbatim.

Neither is privileged. What is NOT admissible is a proposal that cites neither
— an entity the model believes in but cannot point at.

**Two rules borrowed from Semantica** (MIT), both of which earn their place:

* `ClassInferrer(min_occurrences=2)` — a type mentioned once is noise. A term
  appearing in a single sentence of one document is usually an aside, not a
  concept the business runs on. Applied here as a *soft* rule: single-mention
  terms are kept but marked, so the reviewer sees the difference rather than
  having it silently decided for them.
* `EntityResolver(similarity_threshold=…)` — the same thing arrives twice, once
  from a table and once from a policy, under two names. Merging those is the
  difference between one model and two half-models glued together.
"""

from __future__ import annotations

import re
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from ...model import pacing
from ...model.jsonish import parse_object
from .profile import EstateProfile

#: How many distinct passages must mention a term before it is "established".
#: Borrowed from Semantica's class inference. Soft, not a filter — see above.
MIN_OCCURRENCES = 2

#: An `effective_from` the document actually stated. Anything else is dropped:
#: a rule dated by inference is a rule that will be applied to a period nobody
#: agreed it covers, and unlike a wrong definition, that one is not visibly
#: wrong on the page.
_ISO_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

_DOC_PROMPT = """You are reading a business's own documents to build its governed vocabulary.
{guardrail}
{profile}
THE PASSAGES (cite by the id given on each fence line)
{passages}

ENTITIES ALREADY MODELLED FROM THE DATABASE SCHEMA
{known}

YOUR TASK
Extract what these documents state and the schema cannot:

- "entity"        a thing this business recognises that is NOT already modelled
                  above. Typically something the documents govern, reference or
                  classify by, which therefore has no table of its own. Take the
                  candidates from THIS text — do not bring in a vocabulary from
                  any other industry.
- "glossary_term" a term the text DEFINES.
- "business_rule" an obligation or prohibition ("must", "may not", "requires").
- "metric"        a number the text describes computing.
- "relationship"  a statement that one thing STANDS IN A RELATION to another.
                  Give `from`, `verb` and `to`. The verb is snake_case and reads
                  as a verb phrase this business would say out loud — take it
                  from THIS text, not from a vocabulary you bring with you.
                  This is the kind a SCHEMA CANNOT GIVE YOU: a key tells you two
                  records are joined, never why, and the relations that matter
                  most are often never keys at all. Both ends must be things
                  named above, OR things you are emitting as an "entity" or
                  "glossary_term" in this same batch. If you state a relation
                  about something, emit that something too — a relation whose
                  end names nothing is discarded, and on a first run most of
                  them were. Do not invent an end to hang a verb on, and do not
                  restate a relation the schema already carries unless the text
                  adds meaning to it.
- "attribute"     a PROPERTY of something already modelled, and the values it
                  may take. A rating scale, a grade band, a status list. Put the
                  thing it belongs to in `applies_to` and the values in `values`.
                  Prefer this over one glossary term per value: the levels of a
                  scale are values of one property, not that many things the
                  business separately defines.

RULES
- Every record MUST carry `passage_id` (from the brackets) and `quote`, the
  exact sentence, copied verbatim from that passage.
- Extract ONLY what the text states. No world knowledge, no inference past the
  sentence.
- If a term is ALREADY in the schema-modelled list, do not repeat it as an
  entity; instead, if the text defines it, emit a glossary_term for it.
- Skip passages that state nothing worth governing. A short well-grounded set
  beats a padded one.

A BUSINESS RULE IS A STRUCTURED OBJECT, NOT A SENTENCE
Stating an obligation as bare prose leaves a reader to work out what it applies
to and how much it matters. So a business_rule also carries:
- `applies_to`   the thing being constrained. It MUST be a name from the
                 modelled list above, copied exactly, or a term you are emitting
                 as an entity or glossary_term in this same batch. It is a
                 REFERENCE, not a description: "a colleague who has not been
                 recommended for progression" names nothing the model can attach
                 the rule to, and the rule then floats unattached. If nothing in
                 the list fits, omit the field rather than describing the
                 subject in prose.
- `condition`    what must hold, stated plainly. Not SQL, and not a paraphrase
                 of the title — the testable content of the obligation.
- `severity`     exactly one of: high · medium · low. Judge by the consequence
                 the text describes, not by how forcefully it is worded. If the
                 text gives no basis at all, omit the field rather than guess.
- `effective_from`  ISO date, ONLY if the text states one. Never inferred.

Return ONLY this JSON:
{{"records":[
 {{"kind":"business_rule","title":"<short name for the obligation>",
   "statement":"one sentence in the business's own words",
   "applies_to":"<the thing constrained>","condition":"<what must hold>",
   "severity":"high","effective_from":"2026-01-01",
   "passage_id":"…","quote":"the exact sentence"}},
 {{"kind":"glossary_term","title":"<the term as the text writes it>",
   "statement":"the definition as given","passage_id":"…","quote":"…"}},
 {{"kind":"relationship","from":"<a thing named above>","verb":"<snake_case verb>",
   "to":"<another thing>","statement":"what the text states","passage_id":"…",
   "quote":"the exact sentence"}},
 {{"kind":"attribute","title":"<the property>","statement":"what it records",
   "applies_to":"<the thing it belongs to>","values":["<level>","<level>"],
   "passage_id":"…","quote":"…"}}
]}}"""


def _batches(items: list[Any], n: int):
    for i in range(0, len(items), n):
        yield items[i : i + n]


#: How many document batches are read at once.
#:
#: The batches are INDEPENDENT — each one sends its own passages and gets its
#: own JSON back, and nothing in the prompt refers to another batch. Running them
#: one after another was therefore pure wall-clock: a 47-page manual selected
#: down to a 60-passage budget is fifteen sequential calls, and at ~40s each that
#: is ten minutes of a build spent waiting on a network round trip that could
#: have been shared.
#:
#: Bounded, not unbounded. Fifteen simultaneous requests to one provider invites
#: rate limiting, and a rate-limited batch does not fail loudly — it comes back
#: as a degraded batch, which is evidence the model never saw. Six is a
#: deliberate compromise: most of the win, well inside any sane per-key limit.
MAX_CONCURRENT_BATCHES = 6


def propose_from_documents(
    complete,
    profile: EstateProfile,
    known_entities: list[str],
    per_call: int = 4,
    onto_profile: Any = None,
    max_workers: int | None = None,
) -> dict[str, Any]:
    """Read the passages and propose typed records, each citing its sentence.

    Batched small on purpose: the JSON contract is what makes these records
    checkable, and a batch large enough to overrun the output budget truncates
    mid-object and loses the whole call. Several cheap reliable passes beat one
    that silently returns nothing — the same lesson `document_authoring` learned.

    **Small batches, run concurrently.** Those two are not in tension once the
    batches are recognised as independent: the size keeps each response
    parseable, the concurrency stops the count from costing wall-clock. This was
    measured as the dominant latency in a build over a long document.

    **Results are assembled in BATCH ORDER, never completion order.** The pack
    feeds a content hash and a reviewer's diff, so a run whose record order
    depended on which network call returned first would produce a different
    bundle from identical input and report it as a change.

    `complete` must be safe to call from several threads. The completer this is
    given closes over plain values and opens one connection per call, which it
    is; a completer that touched a database session would not be, and would
    corrupt it rather than merely being slow.

    **Passage text is fenced, not concatenated.** These are a customer's own
    files, some of them written by people outside the customer's organisation,
    and until now they were joined into the same string as the instructions with
    nothing between the two. A passage that addresses the reader of the prompt
    was therefore an instruction. `untrusted.fence` puts an unforgeable boundary
    around the quoted text and the preamble says, outside that boundary, that
    everything inside it is data. See `app/docs/untrusted.py` for why this is a
    boundary rather than a filter.

    **The steward's profile supplies the vocabulary, if there is one.** With no
    profile the prompt names no industry at all — the candidates have to come
    out of the text in front of it. That is deliberate: a prompt that lists one
    sector's nouns finds that sector's nouns in every customer's documents.
    """
    import json  # noqa: PLC0415

    from ..induct import ModelUnavailable  # noqa: PLC0415

    if not profile.passages:
        # Names the SCOPE that came up empty. Now that the passage read is
        # product-scoped, "connected to this lake" is a claim the query no
        # longer checks — and it sends a product operator to the lake's Data
        # Fabric to look for documents that are already there, just not chosen
        # by this product.
        return {
            "records": [],
            "note": (
                "No documents are in scope for this Context Product. Either the "
                "product has chosen no document sources, or the ones it has "
                "chosen have no extracted passages yet."
                if profile.product_id else
                "No documents are connected to this lake."
            ),
        }

    from ...docs import untrusted  # noqa: PLC0415

    known = ", ".join(sorted(set(known_entities))) or "(none yet)"

    # Empty when no steward has authored a profile, which leaves the prompt
    # naming no industry whatsoever. Absent configuration must not become a
    # default domain.
    profile_block = ""
    if onto_profile is not None:
        try:
            profile_block = (onto_profile.as_prompt() or "").strip()
        except Exception:  # noqa: BLE001
            profile_block = ""
    profile_block = f"\n{profile_block}\n" if profile_block else ""

    out: list[dict[str, Any]] = []
    degraded = 0
    flagged: list[str] = []
    forged: list[str] = []

    # Build every prompt first, single-threaded. Fencing is pure and cheap, and
    # doing it here keeps the concurrent section down to the one thing that
    # actually blocks: the model call.
    prompts: list[str] = []
    for batch in _batches(profile.passages, per_call):
        # Fenced, not concatenated. These are a customer's own files, and until
        # this boundary existed they were joined into the same string as the
        # instructions with nothing between the two — so a passage that
        # addressed the reader of the prompt WAS an instruction.
        fenced = untrusted.fence(batch)
        if not fenced.body:
            continue
        flagged.extend(fenced.flagged)
        forged.extend(fenced.forged)
        prompts.append(_DOC_PROMPT.format(
            passages=fenced.body, known=known,
            guardrail=untrusted.preamble(fenced.token),
            profile=profile_block,
        ))

    if not prompts:
        return {"records": [], "degraded_batches": 0,
                "passages_addressing_the_model": [],
                "passages_containing_the_fence": []}

    def _one(prompt: str) -> tuple[str | None, str | None]:
        """`(text, failure_reason)` — never one without the other.

        ONE slow batch must not discard the whole synthesis. A read timeout on
        the seventh batch of ten was propagating out of here and taking the
        entities, relationships and metrics with it — work that had already
        succeeded in earlier phases and had nothing to do with this call.

        **The reason travels with the count.** It used to be swallowed, so a run
        reported "6 degraded" and nothing else — and six degraded batches out of
        fifteen is 40% of a customer's evidence that never reached the model,
        with no way to tell a timeout from a rate limit from a content refusal.
        Those have opposite fixes: raise the timeout, or lower the concurrency.
        """
        try:
            return complete(prompt), None
        except ModelUnavailable as exc:
            return None, f"ModelUnavailable: {str(exc)[:160]}"
        except Exception as exc:  # noqa: BLE001
            return None, f"{type(exc).__name__}: {str(exc)[:160]}"

    # THE CEILING COMES FROM THE MODEL, not from this module. Six batches at
    # once is right for a paid endpoint and is how a free tier's requests
    # become 429s -- see `model/pacing.py`. An explicit `max_workers` still
    # wins, so a caller that knows better (and every existing test) is
    # unaffected.
    if max_workers is None:
        max_workers = min(
            MAX_CONCURRENT_BATCHES, pacing.pace_of(complete).max_concurrency
        )

    if len(prompts) == 1 or max_workers <= 1:
        raws = [_one(prompts[0])] if len(prompts) == 1 else [_one(p) for p in prompts]
    else:
        with ThreadPoolExecutor(
            max_workers=min(max_workers, len(prompts)),
            thread_name_prefix="helix-docs",
        ) as pool:
            # `map` yields in submission order regardless of completion order,
            # which is exactly the determinism this needs.
            raws = list(pool.map(_one, prompts))

    reasons: list[str] = []
    for raw, why in raws:
        if raw is None:
            degraded += 1
            if why:
                reasons.append(why)
            continue
        # `require` names the object wanted: a reasoning model may emit a
        # fragment while thinking and the real payload after it, and taking the
        # largest span would sometimes take the wrong one.
        obj = parse_object(raw, require=lambda o: "records" in o)
        if obj is None:
            continue
        for r in obj.get("records") or []:
            if isinstance(r, dict):
                out.append(r)
    # Deduplicated with counts: fifteen identical timeouts are one fact, and a
    # list of fifteen identical strings buries the one that differs.
    tally: dict[str, int] = {}
    for r in reasons:
        tally[r] = tally.get(r, 0) + 1

    return {
        "records": out,
        "degraded_batches": degraded,
        "batches": len(prompts),
        # WHY they degraded, not just how many. See `_one`.
        "degraded_reasons": [
            {"reason": r, "batches": n}
            for r, n in sorted(tally.items(), key=lambda kv: -kv[1])
        ],
        # Reported, never acted on. A flagged passage was still read — it is
        # evidence, and a system that silently drops its own evidence cannot be
        # audited. The count gives a reviewer somewhere to look.
        "passages_addressing_the_model": sorted(set(flagged)),
        "passages_containing_the_fence": sorted(set(forged)),
    }


def verify_records(
    records: list[dict], profile: EstateProfile
) -> tuple[list[dict], list[tuple[str, str]]]:
    """Keep only records whose citation resolves. Returns (kept, rejected).

    The passage must exist AND the quote must actually appear in it. Checking
    existence alone would let a real id carry an invented sentence, which is the
    more dangerous failure: it looks cited.
    """
    kept: list[dict] = []
    rejected: list[tuple[str, str]] = []
    seen: dict[str, dict] = {}

    for r in records:
        kind = str(r.get("kind") or "").strip()
        title = str(r.get("title") or "").strip()

        # A RELATIONSHIP HAS NO TITLE — it has a triple. Naming it here rather
        # than special-casing it below means the citation checks that follow
        # (the passage exists, the quote is verbatim in it) apply to it exactly
        # as they apply to a rule. A document-stated relationship is a claim
        # about the business read out of a sentence, and it earns no weaker
        # standard of proof than the other things read out of the same sentence.
        if kind == "relationship" and not title:
            trip = [str(r.get(k) or "").strip() for k in ("from", "verb", "to")]
            if all(trip):
                title = " ".join(trip)
                r["title"] = title
        quote = str(r.get("quote") or "").strip()
        pid = str(r.get("passage_id") or "").strip()
        label = f"{kind}: {title}" if title else "(untitled record)"

        if kind not in ("entity", "glossary_term", "business_rule", "metric",
                        "attribute", "relationship") or not title:
            rejected.append((label, "not a governed kind, or unnamed"))
            continue
        # `cited`, not `passage`: an exact id first, then the quote as the
        # fallback pointer. A record whose sentence is verbatim in exactly one
        # passage is evidenced; only the uuid was mistyped, and discarding the
        # claim for that punishes transcription rather than invention.
        passage = profile.cited(pid, quote)
        if passage is None:
            rejected.append((label, "cites a passage that does not exist"))
            continue
        if not quote:
            rejected.append((label, "carries no quote"))
            continue
        # Verbatim check, whitespace-insensitive. A model that paraphrases while
        # claiming to quote has produced a citation that does not support the
        # claim, and that is worse than no citation at all.
        norm = lambda s: re.sub(r"\s+", " ", s).strip().lower()  # noqa: E731
        if norm(quote) not in norm(passage.text):
            rejected.append((label, "the quote does not appear in the cited passage"))
            continue

        key = f"{kind}|{title.lower()}"
        if key in seen:
            # Same term, another passage. Count the corroboration rather than
            # emitting a duplicate — occurrences are what MIN_OCCURRENCES reads.
            seen[key]["occurrences"] += 1
            seen[key].setdefault("also_cited_in", []).append(pid)
            continue

        rec = {
            "kind": kind,
            "title": title,
            "statement": str(r.get("statement") or "").strip(),
            "passage_id": pid,
            "quote": quote,
            "document": passage.document,
            "occurrences": 1,
        }
        if kind == "relationship":
            # THE TRIPLE IS THE RECORD. Normalising to title/statement alone
            # would keep the sentence and lose the claim — the engine needs the
            # ends and the verb to hand it to the same gate the schema-derived
            # relationships go through.
            for f in ("from", "verb", "to"):
                rec[f] = str(r.get(f) or "").strip()
        if kind == "attribute":
            for f in ("applies_to", "values"):
                if r.get(f):
                    rec[f] = r[f]
        if kind == "business_rule":
            # The structured half of a rule. `severity` is validated against a
            # closed set rather than passed through: an extractor that returns
            # "critical" or "HIGH!!" would otherwise put three spellings of one
            # level into the layer, and a severity nobody can sort by is not a
            # severity. Anything unrecognised is dropped to unset, which reads
            # as "not yet judged" — true, and better than a wrong level.
            sev = str(r.get("severity") or "").strip().lower()
            rec["severity"] = sev if sev in ("high", "medium", "low") else None
            rec["applies_to"] = str(r.get("applies_to") or "").strip() or None
            rec["condition"] = str(r.get("condition") or "").strip() or None
            eff = str(r.get("effective_from") or "").strip()
            rec["effective_from"] = eff if _ISO_DATE.match(eff) else None
        seen[key] = rec
        kept.append(rec)

    for rec in kept:
        # Soft, and visible. A single-mention term is usually an aside, but
        # deciding that silently would drop real one-line definitions — which
        # is precisely what a glossary is made of.
        rec["established"] = rec["occurrences"] >= MIN_OCCURRENCES

    return kept, rejected


def merge_with_schema_entities(
    doc_entities: list[dict], schema_entities: list[dict]
) -> tuple[list[dict], list[dict]]:
    """Reconcile what the documents call something with what the schema calls it.

    Semantica resolves duplicates with a similarity threshold; here the match is
    exact-on-normalised-name, deliberately. A fuzzy merge that is wrong fuses two
    genuinely different concepts into one and there is no later step that
    un-fuses them — whereas a missed merge leaves two concepts a steward can see
    side by side and settle. Given the asymmetry, only certain merges are taken
    automatically; the rest go to the reconciliation queue, which is the
    mechanism that already exists for exactly this question.
    """
    by_name = {re.sub(r"[^a-z0-9]+", "", e["name"].lower()): e for e in schema_entities}
    merged: list[dict] = []
    fresh: list[dict] = []
    for d in doc_entities:
        key = re.sub(r"[^a-z0-9]+", "", d["title"].lower())
        hit = by_name.get(key)
        if hit is not None:
            # The document says what the columns cannot: what it MEANS.
            if d.get("statement") and not hit.get("definition"):
                hit["definition"] = d["statement"]
            hit.setdefault("document_evidence", []).append(
                {"passage_id": d["passage_id"], "quote": d["quote"], "document": d["document"]}
            )
            merged.append(hit)
        else:
            fresh.append(d)
    return fresh, merged
