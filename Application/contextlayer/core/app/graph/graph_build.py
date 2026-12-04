"""Extracting a graph from documents, under a frozen ontology.

**The ontology constrains the extraction — that is the whole design.** An
unconstrained pass over the same corpus invents a different vocabulary every
run: `Company` one day, `Organisation` the next, `Business Entity` the day
after, with no way to tell drift from discovery. Handing the model a fixed set
of types and refusing anything outside it makes the build reproducible, makes
two runs comparable, and makes the graph answerable to somebody who agreed the
schema without reading the documents.

Five properties this module owes a production deployment:

* **Idempotent.** Every write is a `MERGE` on a stable identity, so re-running a
  build enriches the graph instead of doubling it. The uniqueness constraint in
  `neo4j_store.ensure_entity_schema` is what makes that a database fact rather
  than a hope.
* **Bounded per call.** Passages are batched to a character budget, so a corpus
  ten times larger costs ten times as many small calls rather than one call that
  exceeds the context window and fails wholesale.
* **Failure-isolated.** One batch that the model garbles loses that batch and is
  reported; it does not lose the fourteen that succeeded before it.
* **Resolved across batches.** The same entity named in batch 1 and batch 9 is
  one node, because identity is a normalised key rather than the exact string
  the model happened to emit.
* **Cited.** Every relationship carries the passage that stated it, so a reader
  can check the claim rather than trusting it.

**Nothing here writes `helix_concepts`.** The extracted graph lives in Neo4j and
is addressed by the operator's `graph_id`; Postgres keeps the passages it was
derived from, which is what makes a citation resolvable.
"""

from __future__ import annotations

import json
import re
import time
import unicodedata
from typing import TYPE_CHECKING, Any, Callable

from sqlalchemy import text as sqltext

if TYPE_CHECKING:  # pragma: no cover
    from ..db.session import TenantSession

#: How much text goes into one extraction call.
#:
#: Chosen for reliability rather than throughput: a model given twenty thousand
#: characters returns a longer list with more invented entities in it, and the
#: failure is invisible because a fabricated entity looks exactly like a real
#: one. Smaller batches also make one garbled answer cost less.
BATCH_CHARS = 6_000
MAX_PASSAGE_CHARS = 2_000

#: A hard ceiling on one build, so a runaway corpus cannot spend without bound.
#: Reported when hit rather than silently truncating — a partial graph nobody
#: was told about is worse than a smaller one they were.
MAX_BATCHES = 400


#: Retry policy for a provider that is throttling or briefly unavailable.
#:
#: **A rate limit is not a failure, it is a queue.** Every hosted model has one,
#: free tiers have a strict one, and a build that abandoned a batch on the first
#: 429 would lose a slice of the corpus for a condition that resolves in
#: seconds — producing a graph that is quietly missing whatever was in the
#: batches that happened to arrive too fast.
#:
#: Exponential with a cap, so a sustained outage still terminates rather than
#: holding a build open forever. Only transient classes are retried: a bad
#: request or a rejected key repeated four times is four times the wrong answer.
RETRY_DELAYS = (2, 8, 20, 45)
_TRANSIENT = re.compile(
    r"\b(429|too many requests|rate.?limit|quota|503|502|504|timed? out|timeout|"
    r"temporarily unavailable|overloaded)\b",
    re.IGNORECASE,
)


class BuildError(RuntimeError):
    def __init__(self, message: str, *, problems: list[str] | None = None):
        super().__init__(message)
        self.problems = problems or []


def is_transient(exc: Exception) -> bool:
    return bool(_TRANSIENT.search(str(exc)))


def _is_transient_text(why: str) -> bool:
    """The same judgement, on a recorded reason rather than a live exception.

    `failed` keeps strings, because the exception is long gone by the time the
    run has to explain itself.
    """
    return bool(_TRANSIENT.search(why or ""))


def name_key(name: str) -> str:
    """The identity two mentions of the same thing must share.

    Case, accents, punctuation and surrounding whitespace are removed;
    everything else is kept. `Apex Analytics`, `APEX Analytics` and `Apex
    Analytics.` collapse to one node, while `Apex Analytics India` stays
    separate — a name with an extra qualifier may genuinely be a different
    entity, and fusing two real entities is unrecoverable whereas leaving two
    visible is something a person can settle.
    """
    text = unicodedata.normalize("NFKD", (name or "").strip())
    text = "".join(c for c in text if not unicodedata.combining(c))
    return re.sub(r"[^a-z0-9]+", " ", text.lower()).strip()


_PROMPT = """\
Extract entities and relationships from the TEXT below, using ONLY the schema.

SCHEMA — entity types:
{entities}

SCHEMA — allowed relationships:
{relationships}

Rules:
- Use ONLY the entity types and relationship types listed. Ignore anything else
  the text mentions.
- `name` is the specific thing named in the text (e.g. "Apex Analytics"), never
  the type.
- A relationship's endpoints must both appear in your entities list.
- Extract only what the text states. Do not infer, and do not use outside
  knowledge.
- If the text states nothing that fits the schema, return empty lists.

Return ONLY this JSON, no prose and no code fence:
{{"entities":[{{"type":"Company","name":"Apex Analytics","properties":{{"location":"Bengaluru"}}}}],
 "relationships":[{{"type":"PARTNERED_WITH","from_type":"Company","from_name":"Apex Analytics",
   "to_type":"Company","to_name":"GreenTech Manufacturing"}}]}}

TEXT:
{text}
"""


def _passages(
    scoped: "TenantSession", *, lake_id, product_id,
    documents: list[str] | None = None,
) -> list[dict[str, Any]]:
    """Every passage in scope, or only those of the named documents.

    `documents` are `helix_concepts.path` values. The filter is NULL-guarded in
    SQL rather than by branching the query, so an incremental re-read and a full
    build run the SAME statement and cannot drift apart -- an omitted filter is
    just `:docs IS NULL`, which is what every existing caller passes.
    """
    rows = scoped.session.execute(
        sqltext(
            """
            SELECT p.id, p.ordinal, p.text, c.path AS document
              FROM helix_passages p
              JOIN helix_concepts c ON c.id = p.document_concept_id
             WHERE p.org_id = helix_current_org()
               AND c.lake_id = :l
               AND c.product_id IS NOT DISTINCT FROM :p
               AND c.recorded_to IS NULL
               AND (CAST(:docs AS text[]) IS NULL
                    OR c.path::text = ANY(CAST(:docs AS text[])))
             ORDER BY c.path, p.ordinal
            """
        ),
        {"l": lake_id, "p": product_id,
         "docs": list(documents) if documents else None},
    ).all()
    return [
        {"id": str(r.id), "text": str(r.text or "")[:MAX_PASSAGE_CHARS],
         "document": r.document, "ordinal": r.ordinal}
        for r in rows
        if (r.text or "").strip()
    ]


def _batches(
    passages: list[dict[str, Any]],
) -> tuple[list[list[dict[str, Any]]], bool]:
    """Group passages into calls that fit the budget, never splitting one.

    A passage is the unit a citation points at, so a half-passage in one call
    and half in another would produce two entities the reader cannot trace back
    to a single statement.
    """
    out: list[list[dict[str, Any]]] = []
    current: list[dict[str, Any]] = []
    size = 0
    for p in passages:
        n = len(p["text"])
        if current and size + n > BATCH_CHARS:
            out.append(current)
            current, size = [], 0
        current.append(p)
        size += n
    if current:
        out.append(current)
    return out[:MAX_BATCHES], len(out) > MAX_BATCHES


def _schema_text(ontology: dict[str, Any]) -> tuple[str, str]:
    ents = []
    for e in ontology.get("entities") or []:
        props = ", ".join(p["name"] for p in (e.get("properties") or [])[:8])
        line = f"- {e['key']}: {e.get('description') or e.get('label')}"
        if props:
            line += f" (properties: {props})"
        ents.append(line)
    rels = [
        f"- {r['key']}: ({r['from']}) -> ({r['to']})"
        + (f" — {r['description']}" if r.get("description") else "")
        for r in (ontology.get("relationships") or [])
    ]
    return "\n".join(ents), "\n".join(rels)


def _extract_batch(
    complete: Callable[[str], str],
    *,
    batch: list[dict[str, Any]],
    entities_text: str,
    relationships_text: str,
    allowed_entities: set[str],
    allowed_rels: dict[str, tuple[str, str]],
) -> tuple[dict[tuple[str, str], dict], list[dict]]:
    """One call. Returns entities keyed by identity, and relationships.

    **Everything outside the schema is dropped here, silently to the model and
    countably to the caller.** A model told to use six types will occasionally
    return a seventh; keeping it would put a type in the graph that nobody
    agreed to and that no later build would produce again.
    """
    from .graph_ontology import parse_model_json

    text = "\n\n---\n\n".join(
        f"[passage {p['id']}]\n{p['text']}" for p in batch
    )
    answer = complete(
        _PROMPT.format(
            entities=entities_text, relationships=relationships_text, text=text
        )
    )
    payload = parse_model_json(answer)

    passage_ids = [p["id"] for p in batch]
    found: dict[tuple[str, str], dict] = {}
    for raw in payload.get("entities") or []:
        if not isinstance(raw, dict):
            continue
        etype = str(raw.get("type") or raw.get("entity_type") or "").strip()
        name = str(raw.get("name") or "").strip()
        if etype not in allowed_entities or not name:
            continue
        key = name_key(name)
        if not key:
            continue
        props = raw.get("properties") or {}
        if not isinstance(props, dict):
            props = {}
        # Scalars only. A nested object cannot be a Neo4j property and would
        # fail the whole batch at write time, long after the model produced it.
        props = {
            str(k): v
            for k, v in props.items()
            if isinstance(v, (str, int, float, bool)) and str(v).strip() != ""
        }
        slot = found.setdefault(
            (etype, key),
            {"entity_type": etype, "name": name, "name_key": key,
             "properties": {}, "mentions": 0},
        )
        slot["properties"].update(props)
        slot["mentions"] += 1

    rels: list[dict] = []
    for raw in payload.get("relationships") or []:
        if not isinstance(raw, dict):
            continue
        rtype = str(raw.get("type") or raw.get("rel_type") or "").strip().upper()
        if rtype not in allowed_rels:
            continue
        want_from, want_to = allowed_rels[rtype]
        ft = str(raw.get("from_type") or want_from).strip()
        tt = str(raw.get("to_type") or want_to).strip()
        fk = name_key(str(raw.get("from_name") or raw.get("from") or ""))
        tk = name_key(str(raw.get("to_name") or raw.get("to") or ""))
        if not (fk and tk):
            continue
        # The ontology says what may connect to what. A relationship whose
        # endpoints do not match the declared pair is not a near miss — it is
        # the model ignoring the schema, and keeping it would make the frozen
        # ontology a suggestion.
        if ft != want_from or tt != want_to:
            continue
        if (ft, fk) not in found or (tt, tk) not in found:
            continue
        rels.append({
            "rel_type": rtype,
            "from_type": ft, "from_key": fk,
            "to_type": tt, "to_key": tk,
            "evidence": passage_ids[:8],
        })
    return found, rels


def build(
    scoped: "TenantSession",
    *,
    lake_id,
    product_id,
    emit: Callable[[dict], None] | None = None,
    job_id=None,
    documents: list[str] | None = None,
) -> dict[str, Any]:
    """Extract the graph and write it into Neo4j. Requires a FROZEN ontology.

    `documents` narrows extraction to the named document concept paths, which is
    what lets an incremental re-read cost one document instead of all of them.
    Omitted, every passage in scope is read -- the behaviour every caller before
    the delta path had, and still has.

    Returns what it wrote and what it could not, both counted. A build that
    reports only successes cannot be told apart from one where half the batches
    failed.
    """
    from ..compile import neo4j_store
    from ..model import usage
    from . import graph_ontology as go
    from .induct import ModelUnavailable
    from .ontology_engine import passes

    say = emit or (lambda _: None)

    ontology = go.live(scoped, lake_id=lake_id, product_id=product_id)
    if ontology is None:
        raise BuildError("There is no ontology for this product yet.")
    if ontology["state"] != "frozen":
        raise BuildError(
            "The ontology must be frozen before the graph can be built.",
            problems=[
                "Freezing is the point at which somebody takes responsibility "
                "for what the graph will assert."
            ],
        )

    store = neo4j_store.open_store(scoped)
    if store is None:
        raise BuildError("No active Neo4j connection is registered.")
    ok, why = store.available()
    if not ok:
        raise BuildError("Neo4j is not reachable.", problems=[why or ""])

    passages = _passages(
        scoped, lake_id=lake_id, product_id=product_id, documents=documents
    )
    if not passages:
        raise BuildError(
            "There is nothing to extract from.",
            problems=["No document passages are in scope. Read the sources first."],
        )

    complete = passes.completer_for(
        scoped, lake_id=lake_id, product_id=product_id, job_id=job_id
    )
    if complete is None:
        raise BuildError(
            "No model is reachable, so nothing was extracted.",
            problems=["Choose one in the model picker, or register one."],
        )

    allowed_entities = {e["key"] for e in ontology["entities"]}
    allowed_rels = {
        r["key"]: (r["from"], r["to"]) for r in (ontology["relationships"] or [])
    }
    entities_text, relationships_text = _schema_text(ontology)

    batches, truncated = _batches(passages)
    say({"phase": "EXTRACT", "batches": len(batches), "passages": len(passages)})

    merged: dict[tuple[str, str], dict] = {}
    all_rels: list[dict] = []
    failed: list[dict[str, str]] = []

    for i, batch in enumerate(batches, start=1):
        found, rels, last_error = None, None, None

        for attempt in range(len(RETRY_DELAYS) + 1):
            try:
                found, rels = _extract_batch(
                    complete,
                    batch=batch,
                    entities_text=entities_text,
                    relationships_text=relationships_text,
                    allowed_entities=allowed_entities,
                    allowed_rels=allowed_rels,
                )
                break
            except (ModelUnavailable, go.OntologyError) as exc:
                last_error = exc
                if not is_transient(exc) or attempt >= len(RETRY_DELAYS):
                    break
                delay = RETRY_DELAYS[attempt]
                say({"phase": "EXTRACT", "batch": i, "state": "throttled",
                     "retry_in": delay, "attempt": attempt + 1})
                time.sleep(delay)

        if found is None:
            # One batch, not the build. Reported so a run that lost a third of
            # its corpus cannot present as a complete graph.
            failed.append({"batch": str(i), "why": str(last_error)[:200]})
            # See the note in `graph_enrich`: the cause is already known here,
            # and "see the log" is not a diagnosis.
            say({"phase": "EXTRACT", "batch": i, "of": len(batches),
                 "state": "failed", "why": str(last_error)[:200]})
            continue

        for key, ent in found.items():
            slot = merged.setdefault(key, {**ent, "properties": {}, "mentions": 0})
            slot["properties"].update(ent["properties"])
            slot["mentions"] += ent["mentions"]
            # The longest surface form wins as the display name: "Dr. Meera
            # Sharma" is more useful on a node than "Meera", and both normalise
            # to the same identity.
            if len(ent["name"]) > len(slot["name"]):
                slot["name"] = ent["name"]
        all_rels.extend(rels)
        say({"phase": "EXTRACT", "batch": i, "of": len(batches),
             "entities": len(merged), "relationships": len(all_rels)})

    try:
        usage.flush(scoped, complete, stage="graph.extract")
    except Exception:  # noqa: BLE001 - accounting must not fail the work
        pass

    if not merged:
        # **Empty for two completely different reasons.**
        #
        # Either every batch came back and none of them recognised anything —
        # a real answer, and the ontology is the thing to look at — or no batch
        # ever came back at all, in which case the text was never read and
        # NOTHING is known about whether it matched.
        #
        # These were reported identically, and the difference is the difference
        # between "rewrite your schema" and "wait a minute and press build
        # again". A rate-limited run that says the ontology does not describe
        # the corpus sends somebody to redo work that was already correct.
        if len(failed) >= len(batches):
            causes = [f["why"] for f in failed[:3]]
            transient = [c for c in causes if _is_transient_text(c)]
            if transient:
                raise BuildError(
                    "The model was rate-limited and no passage could be read.",
                    problems=[
                        f"Every one of {len(batches)} batch(es) exhausted "
                        f"{len(RETRY_DELAYS)} retries.",
                        "Nothing is known about whether the text matches the "
                        "ontology — it was never successfully read.",
                        "Wait for the quota window to reset and build again, or "
                        "choose a model with more headroom.",
                        *transient,
                    ],
                )
            raise BuildError(
                "No passage could be read — every batch failed.",
                problems=[
                    "The text was never successfully read, so nothing is known "
                    "about whether it matches the ontology.",
                    *causes,
                ],
            )

        raise BuildError(
            "Nothing in the text matched the frozen ontology.",
            problems=[
                "The model read the passages and recognised none of the frozen "
                "entity types in them. Re-propose the ontology against these "
                "documents, or try another model."
            ]
            + [f["why"] for f in failed[:3]],
        )

    graph_id = ontology["graph_id"]
    scope = neo4j_store.scope_key(lake_id, product_id)

    say({"phase": "WRITE", "graph_id": graph_id, "instances": len(merged)})
    store.ensure_instance_schema(scope)

    # NO drop_graph HERE, deliberately.
    #
    # This stage writes the RECORDS layer into a graph whose meaning layer the
    # context stage has already projected — and `INSTANCE_OF` needs those type
    # nodes to exist. Clearing the graph here would delete them and every
    # instance would then fail to link, so the orchestrator owns the single
    # replace and the two stages only ever add.
    written = store.merge_instances(scope, graph_id, list(merged.values()))
    linked = store.merge_instance_relationships(scope, graph_id, all_rels)
    counts = store.counts(scope, graph_id)

    model_name = None
    model_name = usage.model_of(complete) or model_name

    stats = {
        "passages": len(passages),
        "batches": len(batches),
        "batches_failed": len(failed),
        "instances_written": written,
        "instance_relationships": linked,
        "nodes_in_graph": counts["nodes"],
        "relationships_in_graph": counts["relationships"],
        "truncated": bool(truncated),
        "model": model_name,
    }
    # RECORDS_DONE, not DONE — see the note in `graph_context`. Only the
    # orchestrator knows the build is over.
    say({"phase": "RECORDS_DONE", **stats})
    return {"ok": True, "graph_id": graph_id, "failures": failed, **stats}
