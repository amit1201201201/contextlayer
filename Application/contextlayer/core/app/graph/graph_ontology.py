"""The ontology a context graph is built to: proposed, edited, then frozen.

**The schema is agreed before anything is extracted.** A GraphRAG pipeline that
reads documents and writes whatever entities it happened to find produces a
different graph every run, from the same corpus, with no way to tell drift from
discovery. So this proposes a schema, a person shapes it, and the extraction is
then *constrained* to it — which makes the build reproducible and makes the
graph answerable to somebody who never saw the documents.

Three properties this module is responsible for, each because the alternative
fails quietly:

* **A relationship can never name an entity the ontology does not define.**
  Validated on every write, not at build time — an ontology that fails at build
  time fails after the human has already agreed to it.
* **Every key is safe as a Neo4j label or relationship type.** They are
  interpolated into Cypher by `neo4j_store`, which validates again; catching it
  here means an operator is told while they are editing rather than an hour
  later when the build refuses.
* **Freezing supersedes rather than mutates.** The schema a past build used
  stays readable, so "what was this graph built to?" survives the next proposal.

**Nothing here writes concepts.** The ontology is a type system for the graph,
not a set of assertions about the world; `helix_concepts` is untouched by this
path and by the build that follows it.
"""

from __future__ import annotations

import json
import re
import uuid
from typing import TYPE_CHECKING, Any

from sqlalchemy import text as sqltext

if TYPE_CHECKING:  # pragma: no cover
    from ..db.session import TenantSession

#: Neo4j labels and relationship types are interpolated into Cypher, so a key
#: must be a plain identifier. Checked here AND in `neo4j_store.rel_type`: this
#: one is the helpful error, that one is the guard.
_SAFE_KEY = re.compile(r"\A[A-Za-z_][A-Za-z0-9_]{0,63}\Z")

#: How much evidence the proposal reads.
#:
#: A schema is derived from the SHAPE of a corpus, not from all of it — the
#: hundredth paragraph about the same three entity types adds nothing to the
#: type system and costs tokens linearly. Bounded so a 10,000-passage lake
#: proposes as quickly as a 10-passage one; the BUILD reads everything, because
#: that is where completeness matters.
MAX_PROPOSAL_PASSAGES = 60
MAX_PASSAGE_CHARS = 1_200

MAX_ENTITIES = 60
MAX_RELATIONSHIPS = 120


class OntologyError(RuntimeError):
    """A refusal a person can act on, carrying what was wrong."""

    def __init__(self, message: str, *, problems: list[str] | None = None):
        super().__init__(message)
        self.problems = problems or []


# --------------------------------------------------------------------------- #
#  Shape
# --------------------------------------------------------------------------- #
def _key_from(label: str) -> str:
    """A stable identifier from a human label.

    Deterministic, so re-proposing the same corpus produces the same keys and a
    diff between two proposals is about MEANING rather than about naming.
    """
    key = re.sub(r"[^A-Za-z0-9]+", "_", (label or "").strip()).strip("_")
    if key and key[0].isdigit():
        key = f"n_{key}"
    return key[:64] or "Unnamed"


def _grounding(raw: Any) -> list[dict[str, Any]]:
    """Where an entity is realised in the sources, in one shape.

    Accepts the three forms this arrives in — a model's list of dotted strings
    (`"sales.customers.id"`), a model's list of objects, and the form a UI posts
    back — because rejecting any of them would mean an operator's correct edit
    was refused for a reason about serialisation.
    """
    out: list[dict[str, Any]] = []
    for item in (raw or [])[:40]:
        if isinstance(item, str):
            parts = [p for p in item.split(".") if p]
            if not parts:
                continue
            # `schema.table.column`, `table.column`, or `table`. The LAST part is
            # a column only when there are three; guessing otherwise turns a
            # two-part table reference into a column of a table that is not there.
            if len(parts) >= 3:
                out.append({"schema": parts[-3], "table": parts[-2], "columns": [parts[-1]]})
            elif len(parts) == 2:
                out.append({"schema": None, "table": parts[0], "columns": [parts[1]]})
            else:
                out.append({"schema": None, "table": parts[0], "columns": []})
        elif isinstance(item, dict):
            table = str(item.get("table") or item.get("object") or "").strip()
            if not table:
                continue
            cols = item.get("columns") or item.get("column") or []
            if isinstance(cols, str):
                cols = [cols]
            out.append({
                "connection": str(item.get("connection") or "") or None,
                "schema": str(item.get("schema") or "") or None,
                "table": table,
                "columns": [str(c) for c in cols if str(c).strip()][:60],
            })

    # Collapse duplicates, merging their columns: a model that names four
    # columns of one table as four entries describes one grounding, and storing
    # it as four would render as four sources on the screen.
    merged: dict[tuple, dict] = {}
    for g in out:
        sig = (g.get("connection"), g.get("schema"), g.get("table"))
        slot = merged.setdefault(sig, {**g, "columns": []})
        for c in g.get("columns") or []:
            if c not in slot["columns"]:
                slot["columns"].append(c)
    return list(merged.values())


def _join(raw: Any) -> dict[str, Any] | None:
    """The column pair that realises a relationship, if there is one.

    `{left: "orders.customer_id", right: "customers.id"}`. Stored as text
    rather than resolved ids because the source may be re-discovered under new
    ids and the join is still the same join.
    """
    if isinstance(raw, str) and "=" in raw:
        left, _, right = raw.partition("=")
        raw = {"left": left, "right": right}
    if not isinstance(raw, dict):
        return None
    left = str(raw.get("left") or raw.get("from") or "").strip()
    right = str(raw.get("right") or raw.get("to") or "").strip()
    if not (left and right):
        return None
    return {"left": left[:200], "right": right[:200]}


def normalise(entities: Any, relationships: Any) -> tuple[list[dict], list[dict]]:
    """Coerce whatever came from a model or a form into the stored shape.

    Tolerant on the way in and strict on the way out: a model returns `name` or
    `label` or `type` depending on the day, and rejecting the payload for that
    would make the pipeline fragile in the one place a person cannot debug it.
    """
    ents: list[dict] = []
    seen: set[str] = set()
    for raw in (entities or [])[:MAX_ENTITIES]:
        if not isinstance(raw, dict):
            continue
        label = str(raw.get("label") or raw.get("name") or raw.get("type") or "").strip()
        if not label:
            continue
        key = str(raw.get("key") or "").strip() or _key_from(label)
        if key in seen:
            continue
        seen.add(key)
        props = []
        for p in (raw.get("properties") or raw.get("attributes") or [])[:40]:
            if isinstance(p, dict):
                name = str(p.get("name") or p.get("key") or "").strip()
                if name:
                    props.append({
                        "name": name,
                        "type": str(p.get("type") or "string"),
                        "description": str(p.get("description") or "")[:400],
                    })
            elif isinstance(p, str) and p.strip():
                props.append({"name": p.strip(), "type": "string", "description": ""})
        ents.append({
            "key": key,
            "label": label,
            "description": str(raw.get("description") or raw.get("definition") or "")[:600],
            "properties": props,
            # WHERE THIS ENTITY ACTUALLY LIVES, and the reason this is a context
            # layer rather than a vocabulary.
            #
            # `[{connection, schema, table, columns: [...]}]` — an entity may be
            # realised by more than one table, and a table may realise more than
            # one entity, so this is a list rather than a field. Empty is
            # legitimate: an entity derived from documents is grounded in
            # passages, not in a schema, and saying so beats inventing a table.
            "grounding": _grounding(raw.get("grounding") or raw.get("grounded_in")),
        })

    known = {e["key"] for e in ents}
    rels: list[dict] = []
    rseen: set[tuple[str, str, str]] = set()
    for raw in (relationships or [])[:MAX_RELATIONSHIPS]:
        if not isinstance(raw, dict):
            continue
        label = str(
            raw.get("label") or raw.get("verb") or raw.get("type") or raw.get("name") or ""
        ).strip()
        src = str(raw.get("from") or raw.get("source") or raw.get("start") or "").strip()
        dst = str(raw.get("to") or raw.get("target") or raw.get("end") or "").strip()
        if not (label and src and dst):
            continue
        # A model names endpoints by LABEL; a form names them by KEY. Both are
        # accepted and stored as keys, so the two producers cannot disagree.
        src_key = src if src in known else _key_from(src)
        dst_key = dst if dst in known else _key_from(dst)
        key = str(raw.get("key") or "").strip() or _key_from(label).upper()
        sig = (src_key, key, dst_key)
        if sig in rseen:
            continue
        rseen.add(sig)
        rels.append({
            "key": key.upper(),
            "label": label,
            "from": src_key,
            "to": dst_key,
            "description": str(raw.get("description") or "")[:400],
            # HOW THIS RELATIONSHIP IS REALISED — a join, and where it came
            # from. `declared` is a foreign key the database itself states;
            # `inferred` is one a model proposed from naming or from prose.
            #
            # The distinction is kept because it is the difference between a
            # fact and a suggestion, and a context layer that cannot tell a
            # reader which is which has made every relationship equally
            # trustworthy — which is to say, equally untrustworthy.
            "join": _join(raw.get("join") or raw.get("via")),
            "evidence": str(raw.get("evidence") or "")[:200] or None,
            "origin": "declared" if (raw.get("join") or raw.get("via")) else "inferred",
        })
    return ents, rels


def validate(entities: list[dict], relationships: list[dict]) -> list[str]:
    """Everything wrong with this ontology, as sentences. Empty means valid.

    Returns ALL problems rather than the first: an editor that reports one
    error per save makes fixing five a five-round-trip exercise.
    """
    problems: list[str] = []
    if not entities:
        problems.append("An ontology needs at least one entity.")

    known: set[str] = set()
    for e in entities:
        if not _SAFE_KEY.match(e.get("key", "")):
            problems.append(
                f"Entity key {e.get('key')!r} is not usable as a Neo4j label — "
                f"letters, digits and underscores only, not starting with a digit."
            )
        if e.get("key") in known:
            problems.append(f"Entity key {e.get('key')!r} appears more than once.")
        known.add(e.get("key", ""))

    for r in relationships:
        if not _SAFE_KEY.match(r.get("key", "")):
            problems.append(
                f"Relationship key {r.get('key')!r} is not usable as a Neo4j "
                f"relationship type."
            )
        for end in ("from", "to"):
            if r.get(end) not in known:
                problems.append(
                    f"Relationship {r.get('key')!r} points at {r.get(end)!r}, "
                    f"which this ontology does not define."
                )
    return problems


# --------------------------------------------------------------------------- #
#  Storage
# --------------------------------------------------------------------------- #
def live(scoped: "TenantSession", *, lake_id, product_id) -> dict[str, Any] | None:
    """The current ontology for this scope, draft or frozen."""
    row = scoped.session.execute(
        sqltext(
            """
            SELECT id, graph_id, state, entities, relationships,
                   proposed_by_model, built_by_model, frozen_at, built_at,
                   build_stats, created_at, updated_at
              FROM helix_graph_ontologies
             WHERE org_id = helix_current_org()
               AND lake_id = :l
               AND product_id IS NOT DISTINCT FROM :p
               AND superseded_at IS NULL
            """
        ),
        {"l": lake_id, "p": product_id},
    ).mappings().first()
    return dict(row) if row else None


def save(
    scoped: "TenantSession",
    *,
    lake_id,
    product_id,
    graph_id: str,
    entities: list[dict],
    relationships: list[dict],
    proposed_by_model: str | None = None,
    created_by=None,
) -> dict[str, Any]:
    """Write a DRAFT, superseding whatever was live. Validated first.

    Supersede-and-insert rather than update, so a frozen ontology that produced
    a graph is never rewritten in place. The row a build used stays exactly as
    it was when the build read it.
    """
    entities, relationships = normalise(entities, relationships)
    problems = validate(entities, relationships)
    if problems:
        raise OntologyError("This ontology cannot be saved.", problems=problems)

    graph_id = (graph_id or "").strip()
    if not graph_id:
        raise OntologyError(
            "A graph id is required.",
            problems=["Name the graph this will be written into."],
        )

    scoped.session.execute(
        sqltext(
            "UPDATE helix_graph_ontologies SET superseded_at = now() "
            " WHERE org_id = helix_current_org() AND lake_id = :l "
            "   AND product_id IS NOT DISTINCT FROM :p AND superseded_at IS NULL"
        ),
        {"l": lake_id, "p": product_id},
    )
    row = scoped.session.execute(
        sqltext(
            """
            INSERT INTO helix_graph_ontologies
                (lake_id, product_id, graph_id, state, entities, relationships,
                 proposed_by_model, created_by, updated_at)
            VALUES (:l, :p, :g, 'draft', CAST(:e AS jsonb), CAST(:r AS jsonb),
                    :m, :by, now())
            RETURNING id, graph_id, state, entities, relationships, created_at
            """
        ),
        {
            "l": lake_id, "p": product_id, "g": graph_id,
            "e": json.dumps(entities), "r": json.dumps(relationships),
            "m": proposed_by_model, "by": created_by,
        },
    ).mappings().one()
    return dict(row)


def freeze(scoped: "TenantSession", *, lake_id, product_id, frozen_by) -> dict[str, Any]:
    """Lock the live draft. The build refuses anything else.

    Re-validated at the gate rather than trusted from the save: an ontology can
    be made invalid by an edit that was itself valid — dropping an entity two
    relationships pointed at — and the freeze is the last moment that can be
    caught before a build asserts it.
    """
    current = live(scoped, lake_id=lake_id, product_id=product_id)
    if current is None:
        raise OntologyError("There is no ontology to freeze yet.")
    if current["state"] == "frozen":
        return current

    problems = validate(current["entities"] or [], current["relationships"] or [])
    if problems:
        raise OntologyError("This ontology cannot be frozen.", problems=problems)

    scoped.session.execute(
        sqltext(
            "UPDATE helix_graph_ontologies "
            "   SET state = 'frozen', frozen_at = now(), frozen_by = :by, updated_at = now() "
            " WHERE org_id = helix_current_org() AND id = :i"
        ),
        {"i": current["id"], "by": frozen_by},
    )
    return live(scoped, lake_id=lake_id, product_id=product_id) or current


def unfreeze(scoped: "TenantSession", *, lake_id, product_id) -> dict[str, Any] | None:
    """Back to draft, so it can be edited again.

    Kept deliberately simple and kept AVAILABLE: a frozen ontology that turns
    out to be wrong is the normal case, not an exception, and a gate with no way
    back is one people route around. The built graph is left alone — the next
    build replaces it.
    """
    scoped.session.execute(
        sqltext(
            "UPDATE helix_graph_ontologies "
            "   SET state = 'draft', frozen_at = NULL, frozen_by = NULL, updated_at = now() "
            " WHERE org_id = helix_current_org() AND lake_id = :l "
            "   AND product_id IS NOT DISTINCT FROM :p AND superseded_at IS NULL"
        ),
        {"l": lake_id, "p": product_id},
    )
    return live(scoped, lake_id=lake_id, product_id=product_id)


# --------------------------------------------------------------------------- #
#  Proposal
# --------------------------------------------------------------------------- #
_PROMPT = """\
You are designing the SCHEMA for a CONTEXT LAYER over the sources below.

The graph you are designing describes WHAT EXISTS and WHERE IT LIVES. It does
not hold the data itself — a query for values goes to the source. So return
entity TYPES and relationship TYPES, never individual records: "Customer" is a
type; "Acme Ltd" is a record and must not appear.

Rules:
- 3 to 15 entity types. Prefer the few the sources are mostly about.
- Name them in BUSINESS language, not table names: `Customer`, not `cust_mstr`.
- One entity may span several tables, and one table may serve several entities.
- Ground every entity: list the tables and columns that realise it.
- Every relationship must connect two entity types you define.
- Where a FOREIGN KEY realises a relationship, give the join. Where you inferred
  it instead, omit the join — do not invent one.
- Give each entity the properties the sources actually carry, with the column
  each maps to.

Return ONLY this JSON, no prose and no code fence:
{{"entities":[{{"label":"Customer","description":"one sentence",
  "grounding":[{{"schema":"sales","table":"customers","columns":["id","name"]}}],
  "properties":[{{"name":"name","type":"string","description":"…"}}]}}],
 "relationships":[{{"label":"places","from":"Customer","to":"Order",
  "join":{{"left":"orders.customer_id","right":"customers.id"}},
  "description":"one sentence"}}]}}

{sections}
"""


def schema_evidence(scoped: "TenantSession", *, lake_id, product_id) -> list[str]:
    """The discovered structure of this product's sources, as text for a prompt.

    **This is the primary evidence for a structured source, and it is free.**
    Tables, columns, types and DECLARED foreign keys are already in the
    catalogue from discovery — no rows are read, nothing is sampled, and no
    model call is needed to obtain them. A context layer over a database is
    derived from what the database says about itself; the model's job is to name
    the business meaning of that structure, not to discover the structure.

    Row data is deliberately absent. The graph this produces describes what
    exists and where it lives, and a query for the values themselves goes to the
    source — which is what keeps a billion-row table a single node.
    """
    from ..api.product_routes import product_connection_ids

    try:
        connection_ids = product_connection_ids(scoped, product_id) if product_id else None
    except Exception:  # noqa: BLE001 - a resolution failure must not widen scope
        connection_ids = []
    if connection_ids is not None and not connection_ids:
        return []

    sql = (
        "SELECT c.name AS connection, o.schema_name, o.object_name, o.object_kind, "
        "       o.columns, o.declared_foreign_keys, o.row_count_estimate "
        "  FROM helix_discovered_objects o "
        "  JOIN helix_connections c ON c.id = o.connection_id "
        " WHERE o.org_id = helix_current_org() AND o.disappeared_at IS NULL "
    )
    params: dict[str, Any] = {}
    if connection_ids is not None:
        sql += " AND o.connection_id = ANY(:conns) "
        params["conns"] = connection_ids
    sql += " ORDER BY c.name, o.schema_name, o.object_name LIMIT 300"

    out: list[str] = []
    for r in scoped.session.execute(sqltext(sql), params).all():
        if (r.object_kind or "") in {"text", "document", "pdf", "email"}:
            continue  # documents are evidence, but of the other kind
        cols = []
        for col in (r.columns or [])[:60]:
            if isinstance(col, dict) and col.get("name"):
                cols.append(f"{col['name']} {col.get('type') or ''}".strip())
        qualified = ".".join(p for p in (r.schema_name, r.object_name) if p)
        line = f"TABLE {qualified}"
        if r.row_count_estimate:
            line += f"  (~{r.row_count_estimate} rows)"
        line += "\n  columns: " + ", ".join(cols)
        for fk in (r.declared_foreign_keys or [])[:30]:
            if isinstance(fk, dict):
                line += (
                    f"\n  FK: {fk.get('column')} -> "
                    f"{fk.get('references_table')}.{fk.get('references_column')}"
                )
        out.append(line)
    return out


def _evidence(scoped: "TenantSession", *, lake_id, product_id) -> list[str]:
    rows = scoped.session.execute(
        sqltext(
            """
            SELECT p.text
              FROM helix_passages p
              JOIN helix_concepts c ON c.id = p.document_concept_id
             WHERE p.org_id = helix_current_org()
               AND c.lake_id = :l
               AND c.product_id IS NOT DISTINCT FROM :p
               AND c.recorded_to IS NULL
             ORDER BY p.ordinal
             LIMIT :lim
            """
        ),
        {"l": lake_id, "p": product_id, "lim": MAX_PROPOSAL_PASSAGES},
    ).all()
    return [str(r.text or "")[:MAX_PASSAGE_CHARS] for r in rows if (r.text or "").strip()]


def parse_model_json(raw: str) -> dict[str, Any]:
    """The model's answer, however it chose to wrap it.

    Models fence JSON, prefix it with "Here is", and occasionally emit a
    trailing comma. Recovering the outermost object is cheap and turns a
    perfectly good answer into a usable one; refusing it would show the operator
    a failure that is not theirs.
    """
    text = (raw or "").strip()
    if text.startswith("```"):
        text = re.sub(r"^```[a-zA-Z]*\s*", "", text)
        text = re.sub(r"\s*```$", "", text)
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass
    # Shared extractor: a reasoning model's working discusses the JSON it is
    # about to emit, so a first-brace-to-last-brace span takes in prose and
    # parses as neither. See `model/jsonish`.
    from ..model.jsonish import parse_object  # noqa: PLC0415

    found = parse_object(text)
    if found is not None:
        return found
    raise OntologyError(
        "The model's answer was not valid JSON, so no ontology was proposed.",
        problems=[text[:300]],
    )


def propose(
    scoped: "TenantSession",
    *,
    lake_id,
    product_id,
    graph_id: str,
    created_by=None,
    job_id=None,
) -> dict[str, Any]:
    """Read the evidence, propose a schema, save it as a draft.

    Refuses rather than guesses. No evidence and no model are different
    situations with different remedies, and both are named — a lexical fallback
    dressed up as inference is what makes a derived ontology untrustworthy.
    """
    from ..model import usage
    from .induct import ModelUnavailable
    from .ontology_engine import passes

    # BOTH KINDS OF EVIDENCE, and the structured kind first.
    #
    # A context layer over a database is derived from the database's own
    # description of itself — free, exact, and already in the catalogue.
    # Documents add meaning that no schema states. A product may have either or
    # both, and requiring passages was what made this refuse to model a
    # perfectly well-described SQL source that had no documents at all.
    schema = schema_evidence(scoped, lake_id=lake_id, product_id=product_id)
    passages = _evidence(scoped, lake_id=lake_id, product_id=product_id)
    if not schema and not passages:
        raise OntologyError(
            "There is nothing to read yet.",
            problems=[
                "This product has no discovered tables and no document passages. "
                "Choose a source and run discovery; for documents, read them "
                "first — discovery finds the files, it does not open them."
            ],
        )

    sections = []
    if schema:
        sections.append("SOURCE SCHEMA:\n" + "\n\n".join(schema))
    if passages:
        sections.append("DOCUMENTS:\n" + "\n\n---\n\n".join(passages))
    evidence = schema + passages

    complete = passes.completer_for(
        scoped, lake_id=lake_id, product_id=product_id, job_id=job_id
    )
    if complete is None:
        raise OntologyError(
            "No model is reachable, so nothing was proposed.",
            problems=[
                "Choose one in the model picker, or register one in "
                "Catalogue → Models."
            ],
        )

    prompt = _PROMPT.format(sections="\n\n".join(sections))
    try:
        answer = complete(prompt)
    except ModelUnavailable as exc:
        raise OntologyError(
            "The model did not answer, so nothing was proposed.",
            problems=[str(exc)],
        ) from exc
    finally:
        # Accounting is flushed whether or not the call succeeded: the provider
        # billed for what it produced before it stopped, and recording only
        # successes understates spend exactly when something is going wrong.
        try:
            usage.flush(scoped, complete, stage="graph.ontology_propose")
        except Exception:  # noqa: BLE001 - accounting must not fail the work
            pass

    payload = parse_model_json(answer)
    entities, relationships = normalise(
        payload.get("entities"), payload.get("relationships")
    )
    if not entities:
        raise OntologyError(
            "The model proposed no entity types from this evidence.",
            problems=["Try a different model, or add more documents."],
        )

    model_name = None
    model_name = usage.model_of(complete) or model_name

    saved = save(
        scoped,
        lake_id=lake_id,
        product_id=product_id,
        graph_id=graph_id,
        entities=entities,
        relationships=relationships,
        proposed_by_model=model_name,
        created_by=created_by,
    )
    saved["evidence_passages"] = len(evidence)
    return saved
