"""Answering from the context graph — what the sandbox tests.

**A context layer answers a different question from a document store, and
pretending otherwise is what makes one look broken.** Ask "how many customers
churned in March" of a graph that deliberately holds no rows and the honest
answer is not a number: it is *"Customer is `sales.customers`, churn is
`lifecycle_state`, join it to `orders` on `customer_id`, and here is the caveat
that `state='X'` means dormant rather than churned."* That is the answer an
analyst or an agent needs, and the query that follows goes to the database.

So this returns three things and keeps them apart, because they are different
kinds of claim:

    MEANING     the entity types that bear on the question
    GROUNDING   the tables and columns to actually read, with their caveats
    RECORDS     what documents in scope stated, where any did

**It never invents a value.** A graph with no rows in it cannot answer a
question about rows, and a model asked to try will produce a plausible number
that nobody can check. The prompt forbids it and the refusal is the useful
answer.

**Nothing here touches the OKF path.** The Playground routes to this only for a
product compiling with `neo4j_graphrag`; every other product runs exactly the
hybrid path it ran before, unchanged.
"""

from __future__ import annotations

import json
import re
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:  # pragma: no cover
    from ..db.session import TenantSession

_TOKEN = re.compile(r"[A-Za-z][A-Za-z0-9_]{2,}")

#: Words that match everything and therefore locate nothing. Kept short and
#: generic — a domain stop-list would be a place for somebody's vocabulary to
#: leak into the engine.
_STOP = frozenset(
    """the a an and or of in on for to from with by is are was were be been
    what which who whom how many much when where why do does did can could
    show list find give tell me my our all any some this that these those
    please need want know about into over under between within""".split()
)


class NoGraph(RuntimeError):
    """The product has no built graph to answer from."""


def terms_of(question: str) -> list[str]:
    seen: list[str] = []
    for word in _TOKEN.findall(question or ""):
        low = word.lower()
        if low in _STOP or low in seen:
            continue
        seen.append(low)
    return seen[:12]


_PROMPT = """\
You answer from a CONTEXT GRAPH. It records what a data estate MEANS and WHERE
the data lives. It does not contain the rows themselves.

So:
- If the question asks WHAT something means, or WHERE it is kept, or HOW two
  things relate — answer it from the context below, naming the tables and
  columns.
- If the question asks for VALUES, COUNTS or specific records that would come
  from the rows, do NOT invent them. Say plainly that the graph holds context
  rather than data, then give the reader exactly what they need to get the
  answer themselves: the tables, the columns, the joins, and any caveat that
  would mislead them.
- Use ONLY the context below. If it does not cover the question, say so and
  name what is missing.
- Mention a caveat whenever one applies to a table you have named.
- Never describe the SHAPE of what you were given. The headings below, the word
  CONTEXT, and phrases like "found under" or "in the records section" are this
  system's plumbing, not something the reader can see. Say "the documents state"
  or "the graph records", never where in the prompt it appeared.

{breadth_note}
QUESTION:
{question}

CONTEXT — entity types this estate models:
{entities}

CONTEXT — where that data lives:
{sources}

CONTEXT — how they join:
{joins}

CONTEXT — records stated in documents:
{records}
"""


def _fmt_entities(rows: list[dict[str, Any]]) -> str:
    if not rows:
        return "(nothing matched)"
    out = []
    for r in rows:
        line = f"- {r.get('entity_type')}: {r.get('description') or r.get('name')}"
        props = r.get("properties") or []
        if props:
            line += f"\n    properties: {', '.join(str(p) for p in props[:12])}"
        out.append(line)
    return "\n".join(out)


def _fmt_sources(rows: list[dict[str, Any]]) -> str:
    if not rows:
        return "(nothing matched)"
    out = []
    for r in rows:
        table = ".".join(p for p in (r.get("schema"), r.get("table")) if p)
        line = f"- {table} (realises {r.get('realises')})"
        if r.get("connection"):
            line += f" on connection '{r['connection']}'"
        if r.get("purpose"):
            line += f"\n    holds: {r['purpose']}"
        if r.get("grain"):
            line += f"\n    one row is: {r['grain']}"
        if r.get("columns"):
            line += f"\n    columns for this entity: {', '.join(str(c) for c in r['columns'][:16])}"
        if r.get("update_pattern"):
            line += f"\n    updates: {r['update_pattern']}"
        for caveat in (r.get("caveats") or [])[:4]:
            line += f"\n    CAVEAT: {caveat}"
        out.append(line)
    return "\n".join(out)


def _fmt_joins(rows: list[dict[str, Any]]) -> str:
    if not rows:
        return "(none recorded between these entities)"
    out = []
    for r in rows:
        line = f"- ({r.get('from_type')})-[{r.get('rel_type')}]->({r.get('to_type')})"
        if r.get("join_left") and r.get("join_right"):
            line += f"  ON {r['join_left']} = {r['join_right']}"
        line += f"  [{r.get('origin')}]"
        out.append(line)
    return "\n".join(out)


def _fmt_records(rows: list[dict[str, Any]]) -> str:
    if not rows:
        return "(no documents in scope stated any)"
    return "\n".join(
        f"- {r.get('entity_type')}: {r.get('name')}"
        + (f" (mentioned {r['mentions']}×)" if (r.get("mentions") or 0) > 1 else "")
        for r in rows
    )


def ask(
    scoped: "TenantSession",
    *,
    lake_id,
    product_id,
    question: str,
    limit: int = 12,
) -> dict[str, Any]:
    """Answer a question from the built context graph.

    Returns the answer AND the context it was drawn from, because an answer
    nobody can check is not a test of anything — the sandbox exists to show
    whether the graph carries what an answer needs.
    """
    from ..compile import neo4j_store
    from ..model import usage
    from . import graph_ontology as go
    from .induct import ModelUnavailable
    from .ontology_engine import passes

    ontology = go.live(scoped, lake_id=lake_id, product_id=product_id)
    if ontology is None:
        raise NoGraph("This product has no ontology yet, so there is no graph to ask.")

    store = neo4j_store.open_store(scoped)
    if store is None:
        raise NoGraph("No active Neo4j connection is registered.")
    ok, why = store.available()
    if not ok:
        raise NoGraph(f"Neo4j is not reachable: {why}")

    scope = neo4j_store.scope_key(lake_id, product_id)
    graph_id = ontology["graph_id"]

    terms = terms_of(question)
    found = store.search_context(scope, graph_id, terms, limit=limit)

    # ---- when the words miss, fall back to the graph's SHAPE ----------------
    #
    # Lexical matching answers "where do we keep churn" and is useless for a
    # question about the corpus as a whole. "What is this document about" yields
    # the term `document`; nothing is called that, so a graph carrying the whole
    # answer reported that nothing bore on the question.
    #
    # A question with no lexical purchase is not unanswerable — it is a question
    # about what the graph HOLDS. `overview` returns the same three lists, so
    # neither the prompt nor the screen learns a second shape, and the answer is
    # still grounded in the graph rather than invented around it.
    #
    # Refusal is kept for the one case it is true of: a graph with nothing in it.
    breadth = "matched"
    if not (found["entities"] or found["sources"] or found["instances"]):
        found = store.overview(scope, graph_id, limit=limit)
        breadth = "overview"

    # Joins between the entities actually in play, rather than the whole schema:
    # a planner needs the edges relevant to THIS question, and the rest is noise
    # that crowds out the part that matters.
    types = [r["entity_type"] for r in found["entities"] if r.get("entity_type")]
    types += [r["realises"] for r in found["sources"] if r.get("realises")]
    joins = store.joins_between(scope, graph_id, sorted(set(types)))

    context = {
        "entities": found["entities"],
        "sources": found["sources"],
        "records": found["instances"],
        "joins": joins,
        "graph_id": graph_id,
        "terms": terms,
        # `matched` = these nodes answer the words asked. `overview` = the words
        # matched nothing, so this is what the graph holds. A reader weighing an
        # answer needs to know which of the two they were given.
        "breadth": breadth,
    }

    if not (found["entities"] or found["sources"] or found["instances"]):
        return {
            "answer": (
                "This graph is empty — there is nothing to answer from. Freeze an "
                "ontology and build it on the Build Context Graph tab; if you "
                "already have, the build wrote no nodes and its narration will "
                "say why."
            ),
            "grounded": False,
            "context": context,
        }

    complete = passes.completer_for(
        scoped, lake_id=lake_id, product_id=product_id
    )
    if complete is None:
        # The context still answers, and showing it beats refusing: a reader can
        # act on "here are the tables" without a model having written a sentence
        # about them.
        return {
            "answer": (
                "No model is reachable, so this is the raw context rather than a "
                "written answer. The tables and joins below are what the graph "
                "holds for that question."
            ),
            "grounded": True,
            "degraded": "no_model",
            "context": context,
        }

    # The model is told WHICH context it was handed. Without this it answers a
    # broad question as though these nodes had been selected for it, and quietly
    # implies a precision the retrieval never had.
    breadth_note = (
        "NOTE: the question matched nothing by name, so the context below is "
        "what this graph HOLDS rather than a targeted match. Answer by "
        "describing what the estate covers, and say that is what you are doing."
        if breadth == "overview"
        else "NOTE: the context below was selected as bearing on the question."
    )

    prompt = _PROMPT.format(
        breadth_note=breadth_note,
        question=question.strip()[:2000],
        entities=_fmt_entities(found["entities"]),
        sources=_fmt_sources(found["sources"]),
        joins=_fmt_joins(joins),
        records=_fmt_records(found["instances"]),
    )
    try:
        answer = complete(prompt)
    except ModelUnavailable as exc:
        return {
            "answer": (
                "The model did not answer, so this is the raw context. "
                f"({exc})"
            ),
            "grounded": True,
            "degraded": "model_unavailable",
            "context": context,
        }
    finally:
        try:
            usage.flush(scoped, complete, stage="graph.answer")
        except Exception:  # noqa: BLE001 - accounting must not fail the answer
            pass

    return {
        "answer": (answer or "").strip(),
        "grounded": True,
        "context": context,
        "model": usage.model_of(complete),
    }
