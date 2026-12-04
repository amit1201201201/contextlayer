"""The structured editors — **nobody edits YAML**.

Frontmatter is a storage format, never a UI. A glossary owner who knows whether
"active employee" is right should not have to learn what a mapping key is to say
so, and the moment they do, the people whose judgement the platform depends on
stop contributing.

So each concept type gets a form shaped like the thing it edits, and this module
is what those forms need that a generic PATCH cannot give them:

* **A schema** per node type — the fields, their kinds, and which are required.
  Served from the type registry rather than hardcoded in the frontend, so
  registering a custom type produces a working editor instead of a raw textarea.
* **Grounded columns** — a Metric's formula builder autocompletes over the
  columns of the tables the concept is actually grounded in, not over a
  free-text field. You cannot reference a column that is not there.
* **A live preview** that runs the formula against the source **before saving**,
  read-only and bounded. A metric that has never been executed is a sentence
  about arithmetic, not a metric.

The write path deliberately funnels through one endpoint, because the rule that
matters — *editing content resets certification* — must hold for a formula
change exactly as it holds for a description change. Two write paths is one
write path plus a hole.
"""
from __future__ import annotations

import re
import uuid
from typing import Any

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy import text as sqltext

from .. import ledger
from ..db.session import TenantSession
from ..errors import editor_field_required, not_found, preview_not_read_only
from .deps import get_principal, get_scoped, requires
from ..db.session import Principal

router = APIRouter(prefix="/helix/api/v1", tags=["editor"])


# --------------------------------------------------------------------------- #
#  The per-type field schemas
# --------------------------------------------------------------------------- #
#: What each editor renders. `kind` drives the control; `key` is where the value
#: lands in frontmatter. Held here rather than in the frontend so that a type
#: registered by a tenant gets a form, and so the validation that runs on save
#: reads from the same declaration the form was built from.
EDITOR_SCHEMAS: dict[str, dict[str, Any]] = {
    "Glossary Term": {
        "label": "Glossary term",
        "blurb": "The business word, in the business's own language. No YAML, no jargon.",
        "fields": [
            {"key": "definition", "label": "Definition", "kind": "richtext", "required": True,
             "hint": "One or two sentences a new joiner would understand.",
             "maps_to": "description"},
            # The hint used to read "Each becomes a synonym_of edge, so a
            # question using the other word still finds this." It does not. The
            # chips are stored on the concept; the ONLY writer of a `synonym_of`
            # edge is reconciliation at MEDIATE (`compile_stages.py`), and query
            # expansion walks the edge, not the field. So the form promised a
            # retrieval behaviour it did not deliver, and the author had no way
            # to discover that — the concept saves, the chips display, and the
            # question quietly fails to route months later.
            #
            # Said accurately instead. Making the field write the edge would be
            # the other repair, and it is the wrong one: `synonym_of` carries
            # `provenance='reconciled'` because a human settled that two names
            # are one thing, and a free-text chip is not that decision.
            {"key": "synonyms", "label": "Also called", "kind": "chips",
             "hint": "Other names for this term, recorded on the concept. These do "
                     "not by themselves route a question — a synonym_of edge is "
                     "written when reconciliation settles that two names are one "
                     "thing."},
            {"key": "domain", "label": "Domain", "kind": "text",
             "hint": "Who owns the meaning of this word."},
            {"key": "not_definitions", "label": "What it is NOT", "kind": "anti_definition",
             "hint": "The correction a model most needs and similarity search reliably discards. Rendered ABOVE the definition."},
            {"key": "related", "label": "Related terms", "kind": "concept_refs"},
        ],
    },
    "Metric": {
        "label": "Metric",
        "blurb": "A number with a formula, a unit, and a table it can actually be computed from.",
        # The recipe fields follow MetricFlow's spec (metric type · measure ·
        # dimensions · grain) — the closest thing to a standard for "certified
        # metric with a composable definition". Speaking it makes a Helix
        # metric exportable to a dbt semantic layer without translation.
        "fields": [
            {"key": "definition", "label": "What it measures", "kind": "richtext", "required": True,
             "maps_to": "description"},
            {"key": "metric_type", "label": "Metric type", "kind": "select",
             "options": ["simple", "ratio", "derived"],
             "hint": "MetricFlow's taxonomy. Simple aggregates one measure; a "
                     "ratio divides two; derived composes other metrics."},
            {"key": "formula", "label": "Formula", "kind": "formula", "required": True,
             "hint": "Autocompletes over the columns of the tables this metric is grounded in. A column that is not there cannot be referenced."},
            {"key": "numerator", "label": "Numerator", "kind": "text",
             "when": {"metric_type": "ratio"},
             "hint": "The measure on top, as its own expression — a ratio whose halves are not separately stated cannot be audited."},
            {"key": "denominator", "label": "Denominator", "kind": "text",
             "when": {"metric_type": "ratio"},
             "hint": "The measure underneath, including what it deliberately excludes."},
            {"key": "unit", "label": "Unit", "kind": "select",
             "options": ["count", "percent", "ratio", "currency", "days", "hours", "score", "mmol/L", "mg"]},
            {"key": "currency", "label": "Currency", "kind": "select",
             "options": ["INR", "USD", "GBP", "EUR", "AUD", "SGD", "AED"],
             "when": {"unit": "currency"}},
            {"key": "grain", "label": "Grain", "kind": "text",
             "hint": "One row per what? e.g. per employee per month."},
            {"key": "dimensions", "label": "Dimensions", "kind": "chips",
             "hint": "The group-bys this metric is meaningful over (department, "
                     "month…). A consumer slicing by anything else is off the "
                     "certified recipe."},
            {"key": "not_definitions", "label": "What it is NOT", "kind": "anti_definition"},
        ],
    },
    "Business Rule": {
        "label": "Business rule",
        "blurb": "A rule that governs an answer. It carries its authority and its dates, or it is an opinion.",
        "fields": [
            {"key": "plain_language", "label": "In plain language", "kind": "richtext",
             "required": True,
             "hint": "Mandatory. A rule nobody outside the drafting team can read does not govern anything.",
             "maps_to": "description"},
            {"key": "conditions", "label": "Conditions", "kind": "clauses",
             "hint": "Structured clauses, not prose. Each is subject / operator / value."},
            {"key": "effective_from", "label": "Effective from", "kind": "date", "required": True},
            {"key": "effective_to", "label": "Effective to", "kind": "date",
             "hint": "Leave empty while it is in force."},
            {"key": "authority", "label": "Authority", "kind": "text",
             "hint": "Who may change this — a role or a committee, never a person's name."},
            {"key": "citation", "label": "Statute or policy citation", "kind": "citation",
             "hint": "The clause this comes from. A rule with no citation is a preference."},
            {"key": "not_definitions", "label": "What it is NOT", "kind": "anti_definition"},
        ],
    },
    "Entity": {
        "label": "Entity",
        "blurb": "A thing the business recognises, and the tables that ground it.",
        "fields": [
            {"key": "definition", "label": "Definition", "kind": "richtext", "required": True,
             "maps_to": "description"},
            {"key": "identifier", "label": "Identifier", "kind": "column_ref",
             "hint": "The column that identifies one of these."},
            {"key": "authoritative_for", "label": "Authoritative for", "kind": "authority_matrix",
             "hint": "Per ATTRIBUTE, not per entity. Workday may be authoritative for grade while the salary register is authoritative for amounts actually paid — whole-entity ownership cannot express that."},
            {"key": "join_rules", "label": "Join rules", "kind": "joins"},
            {"key": "not_definitions", "label": "What it is NOT", "kind": "anti_definition"},
        ],
    },
    "Document": {
        "label": "Document",
        "blurb": "The source on the left, what we extracted on the right. Corrections are made on the extraction, never by retyping the document.",
        "fields": [
            {"key": "summary", "label": "Summary", "kind": "richtext",
             "hint": "Citable, and shown atop the reading view. Correct it here if the extract missed the point.",
             "maps_to": "description"},
            {"key": "doc_type", "label": "Document type", "kind": "text"},
            {"key": "effective_from", "label": "Effective from", "kind": "date"},
            {"key": "owner", "label": "Owner", "kind": "text"},
            {"key": "extracted_fields", "label": "Extracted fields", "kind": "kv",
             "hint": "Structured facts pulled from the text. Each carries the excerpt it came from."},
        ],
    },
    "Anti-Pattern": {
        "label": "Anti-pattern",
        "blurb": "Negative knowledge — what must never be done, and why. The thing a model will do unless something says not to.",
        "fields": [
            {"key": "definition", "label": "What must not be done", "kind": "richtext",
             "required": True, "maps_to": "description"},
            {"key": "why", "label": "Why it goes wrong", "kind": "richtext",
             "hint": "The failure it causes. Without this it reads as a preference and gets overruled."},
            {"key": "instead", "label": "Do this instead", "kind": "richtext",
             "hint": "A prohibition with no alternative is ignored under deadline."},
            {"key": "observed_in", "label": "Observed in", "kind": "chips",
             "hint": "Where this actually happened. An anti-pattern nobody has hit is a theory."},
            {"key": "severity", "label": "Severity", "kind": "select",
             "options": ["advisory", "serious", "critical"]},
        ],
    },
    "Process": {
        "label": "Process",
        "blurb": "How work flows, step by step. A Process MAPS — it does not reason and it does not evaluate.",
        "fields": [
            {"key": "definition", "label": "What this process does", "kind": "richtext",
             "required": True, "maps_to": "description"},
            {"key": "trigger", "label": "Triggered by", "kind": "text"},
            {"key": "steps", "label": "Steps", "kind": "clauses",
             "hint": "Each step is actor / does / to what. Prose hides the handoffs, which is where processes actually fail."},
            {"key": "owner", "label": "Owner", "kind": "text",
             "hint": "A role or a team, never a person's name — people move."},
            {"key": "not_definitions", "label": "What it is NOT", "kind": "anti_definition"},
        ],
    },
    "Skill": {
        "label": "Skill",
        "blurb": "Expertise as a governed asset. Markdown carries WHEN and WHY; the bound artifact carries the deterministic HOW — which is what preserves the no-LLM-math law.",
        "fields": [
            {"key": "capability_statement", "label": "Capability statement", "kind": "richtext",
             "required": True,
             "hint": "What someone with this skill can do. Required by the type registry.",
             "maps_to": "description"},
            {"key": "serves", "label": "Serves these personas", "kind": "chips", "required": True,
             "hint": "A Skill that serves nobody is a note. The registry refuses it at promotion."},
            {"key": "invokes", "label": "Invokes these artifacts", "kind": "concept_refs",
             "required": True,
             "hint": "At least one deterministic artifact. Reasoning with no bound artifact is an opinion — and this is the constraint that keeps arithmetic out of the model."},
            {"key": "when_to_use", "label": "When to use it", "kind": "richtext"},
            {"key": "not_definitions", "label": "What it is NOT", "kind": "anti_definition"},
        ],
    },
    "Source Table": {
        "label": "Source table",
        "blurb": "Structure comes from Connect and is not editable here — what a column MEANS is.",
        "read_only_reason": (
            "Schema truth comes from discovery. Editing it here would let the Atlas and the "
            "source disagree, and the source always wins."
        ),
        "fields": [
            {"key": "definition", "label": "What this table holds", "kind": "richtext",
             "maps_to": "description"},
            {"key": "not_definitions", "label": "What it is NOT", "kind": "anti_definition"},
        ],
    },
}

#: Types with no bespoke editor fall back to this rather than to a raw YAML box.
DEFAULT_SCHEMA: dict[str, Any] = {
    "label": "Concept",
    "blurb": "No structured editor is registered for this type yet.",
    "fields": [
        {"key": "definition", "label": "Definition", "kind": "richtext", "maps_to": "description"},
        {"key": "not_definitions", "label": "What it is NOT", "kind": "anti_definition"},
    ],
}


def _one(scoped: TenantSession, sql: str, **params: Any):
    return scoped.session.execute(sqltext(sql), params).first()


def _concept(scoped: TenantSession, lake_id: uuid.UUID, concept_id: uuid.UUID):
    row = _one(
        scoped,
        """
        SELECT c.id, c.path, c.title, c.description, c.body_md, c.namespace,
               c.frontmatter, c.not_definitions, c.sensitivity,
               c.lifecycle, c.product_id, nt.key AS node_type
        FROM helix_concepts c
        JOIN helix_node_type_registry nt ON nt.id = c.node_type_id
        WHERE c.id = :c AND c.lake_id = :l AND c.recorded_to IS NULL
        """,
        c=concept_id,
        l=lake_id,
    )
    if row is None:
        raise not_found(message="No such concept in this lake.")
    return row


@router.get("/lakes/{lake_id}/concepts/{concept_id}/editor")
def concept_editor(
    lake_id: uuid.UUID, concept_id: uuid.UUID, scoped: TenantSession = Depends(get_scoped)
) -> dict[str, Any]:
    """The form definition **and** the current values, in one call.

    One call rather than two because a form rendered before its values arrive
    flashes empty and then fills, and on a governance surface that reads as
    "there was nothing here" for the half second somebody screenshots.
    """
    c = _concept(scoped, lake_id, concept_id)
    schema = EDITOR_SCHEMAS.get(c.node_type, DEFAULT_SCHEMA)
    fm = c.frontmatter or {}

    values: dict[str, Any] = {}
    for field in schema["fields"]:
        key = field["key"]
        if field.get("maps_to") == "description":
            values[key] = c.description
        elif key == "not_definitions":
            values[key] = c.not_definitions or []
        else:
            values[key] = fm.get(key)

    return {
        "concept": {
            "id": str(c.id),
            "path": c.path,
            "title": c.title,
            "node_type": c.node_type,
            "namespace": c.namespace,
            "sensitivity": c.sensitivity,
            "lifecycle": c.lifecycle,
            "layer": "product" if c.product_id else "lake",
            "body_md": c.body_md,
        },
        "schema": schema,
        "values": values,
    }


@router.get("/lakes/{lake_id}/passages/{passage_id}", tags=["evidence"])
def passage_detail(
    lake_id: uuid.UUID,
    passage_id: uuid.UUID,
    product_id: uuid.UUID | None = None,
    scoped: TenantSession = Depends(get_scoped),
) -> dict[str, Any]:
    """ONE passage, by the id a citation names.

    Every proposal the engine makes cites passage ids, and until now the only
    way to read one was to fetch its whole document and search the array. So a
    reviewer deciding a proposal either navigated away from the queue — losing
    their place and their filters — or accepted a claim without reading the
    sentence behind it. The second is what actually happened, because it is
    one click cheaper, and that is the failure this endpoint exists to remove.

    Returns the passage WITH its neighbours' identity but not their text: a
    clause is read in context, and `heading_path` plus the ordinal position is
    the context that makes it legible. Shipping the neighbouring text as well
    would make an inline card a document viewer.

    The overlay applies, because a passage carries `product_id`: a product sees
    its own layer plus the lake-shared documents it inherits, never a sibling
    product's.
    """
    from ..graph.api import _layer_predicate  # noqa: PLC0415

    layer_sql, layer_params = _layer_predicate(product_id, alias="p")

    row = scoped.session.execute(
        sqltext(
            f"""
            SELECT p.id, p.ordinal, p.text, p.kind, p.page_from, p.page_to,
                   p.section, p.heading_path, p.token_count, p.char_count,
                   p.extraction, (p.embedding IS NOT NULL OR p.embedding_2048 IS NOT NULL) AS embedded,
                   p.document_concept_id,
                   c.title AS document_title, c.path AS document_path
              FROM helix_passages p
              LEFT JOIN helix_concepts c
                ON c.id = p.document_concept_id AND c.org_id = p.org_id
               AND c.recorded_to IS NULL
             WHERE p.org_id = :org AND p.lake_id = :lake AND p.id = :pid
               AND {layer_sql}
            """
        ),
        {"org": scoped.org_id, "lake": lake_id, "pid": passage_id, **layer_params},
    ).first()

    if row is None:
        raise not_found(
            message="No such passage in this scope.",
            remediation=(
                "The citation names a passage this scope cannot resolve. That "
                "usually means the document belongs to another product's layer, "
                "or the passage was superseded by a re-ingest of its document."
            ),
            details={"passage_id": str(passage_id)},
        )

    # Where it sits in its document. A reviewer needs to know a clause is the
    # third of forty, not that it exists.
    position = scoped.session.execute(
        sqltext(
            "SELECT count(*) FILTER (WHERE ordinal < :ord) + 1 AS at, count(*) AS of "
            "  FROM helix_passages "
            " WHERE org_id = :org AND document_concept_id = :doc"
        ),
        {"org": scoped.org_id, "doc": row.document_concept_id, "ord": row.ordinal},
    ).first()

    return {
        "passage": {
            "id": str(row.id),
            "ordinal": row.ordinal,
            "text": row.text,
            "kind": row.kind,
            "page_from": row.page_from,
            "page_to": row.page_to,
            "section": row.section,
            "heading_path": list(row.heading_path or []),
            "token_count": row.token_count,
            "char_count": row.char_count,
            "extraction": row.extraction,
            "embedded": row.embedded,
        },
        "document": {
            "id": str(row.document_concept_id) if row.document_concept_id else None,
            "title": row.document_title,
            "path": row.document_path,
        },
        "position": {"at": position.at if position else None,
                     "of": position.of if position else None},
        # Said on the card, not in a log. A reader is entitled to know the
        # sentence they are trusting came off a scan rather than out of a file.
        "transcription_note": (
            "This text was read by OCR. Check it against the page before "
            "relying on an exact figure."
            if "ocr" in (row.extraction or "") else None
        ),
    }


@router.get("/lakes/{lake_id}/concepts/{concept_id}/passages")
def concept_passages(
    lake_id: uuid.UUID,
    concept_id: uuid.UUID,
    scoped: TenantSession = Depends(get_scoped),
) -> dict[str, Any]:
    """A document's passages, in reading order — what the viewer renders.

    This is the read side of the evidence layer. Three things it deliberately
    returns that a naive "give me the chunks" endpoint would not:

    * **`heading_path` on every passage**, because that is what makes a clause
      legible. A passage reading "dental treatment unless arising from an
      accident" means the opposite of itself without "4.2 Exclusions" attached.
    * **`extraction` per passage**, so a reader can see which text came from OCR.
      Transcription risk is real and it is not the same across one document — a
      scanned annexure bound into a digital policy differs page by page.
    * **`embedded`**, so "why did search not find this?" has an answer on the
      screen rather than in a log.

    Ordering is by `ordinal`, which is READING order and not always page order —
    a sidebar on page 3 can belong after the body text of page 4.
    """
    c = _concept(scoped, lake_id, concept_id)

    rows = scoped.session.execute(
        sqltext(
            """
            SELECT id, ordinal, text, kind, page_from, page_to, section,
                   heading_path, token_count, char_count, extraction,
                   (embedding IS NOT NULL OR embedding_2048 IS NOT NULL) AS embedded
              FROM helix_passages
             WHERE org_id = :org AND document_concept_id = :doc
             ORDER BY ordinal
             LIMIT 2000
            """
        ),
        {"org": scoped.org_id, "doc": concept_id},
    ).all()

    passages = [
        {
            "id": str(r.id),
            "ordinal": r.ordinal,
            "text": r.text,
            "kind": r.kind,
            "page_from": r.page_from,
            "page_to": r.page_to,
            "section": r.section,
            "heading_path": list(r.heading_path or []),
            "token_count": r.token_count,
            "char_count": r.char_count,
            "extraction": r.extraction,
            "embedded": r.embedded,
        }
        for r in rows
    ]

    pages = [p for r in passages for p in (r["page_from"], r["page_to"]) if p]
    ocr = sorted({p["extraction"] for p in passages if "ocr" in (p["extraction"] or "")})

    return {
        "concept": {
            "id": str(c.id),
            "title": c.title,
            "path": c.path,
            "node_type": c.node_type,
            "sensitivity": c.sensitivity,
        },
        "passages": passages,
        "summary": {
            "count": len(passages),
            # `null` rather than 0 when a format has no pagination. A DOCX has no
            # fixed pages until it is rendered, and printing "page 0" would be a
            # citation nobody can follow.
            "page_from": min(pages) if pages else None,
            "page_to": max(pages) if pages else None,
            "tokens": sum(p["token_count"] for p in passages),
            "by_kind": {
                k: sum(1 for p in passages if p["kind"] == k)
                for k in sorted({p["kind"] for p in passages})
            },
            "embedded": sum(1 for p in passages if p["embedded"]),
            # Named honestly: a reader should be told the document was OCR'd
            # rather than having to infer it from the extraction string.
            "ocr_extractions": ocr,
            "used_ocr": bool(ocr),
        },
        # Not an error — a Document concept that predates the passage pipeline,
        # or a non-document concept, legitimately has none. The UI says which.
        "empty_reason": (
            None if passages
            else "This concept has no stored passages. Documents ingested before the "
                 "passage pipeline carry their text on the concept body instead; "
                 "re-running the compile will split them."
        ),
    }


@router.get("/lakes/{lake_id}/concepts/{concept_id}/grounded-columns")
def grounded_columns(
    lake_id: uuid.UUID, concept_id: uuid.UUID, scoped: TenantSession = Depends(get_scoped)
) -> dict[str, Any]:
    """Columns of the tables this concept is grounded in.

    The formula builder autocompletes over exactly this, so a formula cannot
    name a column that does not exist. The alternative — a free-text formula
    field — produces metrics that fail the first time anyone runs them, months
    after the person who wrote them stopped thinking about it.
    """
    c = _concept(scoped, lake_id, concept_id)

    # Follow grounded_in to the Source Table concepts, then back to the
    # discovered objects those name. Two hops, because the graph is the record
    # of what grounds what and re-deriving it from the path would guess.
    rows = scoped.session.execute(
        sqltext(
            """
            SELECT DISTINCT o.object_name, o.schema_name, o.columns,
                   cn.name AS connection_name, cn.id AS connection_id
            FROM helix_edges e
            JOIN helix_concepts t ON t.id = e.to_concept_id AND t.recorded_to IS NULL
            JOIN helix_edge_type_registry et ON et.id = e.edge_type_id
            JOIN helix_discovered_objects o
              ON  o.object_name = t.title
              AND o.disappeared_at IS NULL
            JOIN helix_connections cn ON cn.id = o.connection_id
            WHERE e.from_concept_id = :c AND e.recorded_to IS NULL
              AND et.key = 'grounded_in'
            """
        ),
        {"c": concept_id},
    ).all()

    # A concept with no grounding edge yet still needs somewhere to start, so
    # fall back to every table in the same namespace — clearly labelled, because
    # "everything in the namespace" is a wider surface than "what grounds this".
    fallback = False
    if not rows:
        fallback = True
        rows = scoped.session.execute(
            sqltext(
                """
                SELECT DISTINCT o.object_name, o.schema_name, o.columns,
                       cn.name AS connection_name, cn.id AS connection_id
                FROM helix_discovered_objects o
                JOIN helix_connections cn ON cn.id = o.connection_id
                WHERE o.disappeared_at IS NULL
                  AND cn.status = 'active'
                  AND lower(regexp_replace(cn.name, '[^a-zA-Z0-9]+', '_', 'g')) = :ns
                """
            ),
            {"ns": (c.namespace or "").lower()},
        ).all()

    tables = []
    for r in rows:
        cols = []
        for col in r.columns or []:
            if isinstance(col, dict):
                name = col.get("name") or col.get("column_name")
                if name and not str(name).startswith("_"):
                    cols.append({"name": str(name), "type": str(col.get("type") or "")})
        tables.append(
            {
                "connection": r.connection_name,
                "connection_id": str(r.connection_id),
                "schema": r.schema_name,
                "table": r.object_name,
                "qualified": f"{r.schema_name or 'public'}.{r.object_name}",
                "columns": cols,
            }
        )

    return {
        "tables": tables,
        "from_grounding_edges": not fallback,
        "note": (
            "Columns of the tables this concept is grounded in."
            if not fallback
            else "This concept has no grounded_in edge yet, so every table in its namespace is "
                 "offered. Ground it first and this list narrows to what it actually reads."
        ),
    }


# --------------------------------------------------------------------------- #
#  Live preview
# --------------------------------------------------------------------------- #
#: A preview must be unable to do anything but read. This is belt-and-braces
#: over the connection's own read-only grant: the grant is the control, and this
#: is the assertion that we never even asked for more.
_FORBIDDEN = re.compile(
    r"\b(insert|update|delete|drop|alter|create|truncate|grant|revoke|copy|"
    r"vacuum|call|do|merge|comment|reindex|cluster|listen|notify)\b",
    re.I,
)


class PreviewIn(BaseModel):
    connection_id: uuid.UUID
    table: str = Field(min_length=1)
    #: The aggregate expression only — never a whole statement. The FROM and the
    #: LIMIT are ours, so a preview cannot be turned into an exfiltration by
    #: appending a UNION.
    expression: str = Field(min_length=1, max_length=2000)
    where: str | None = Field(default=None, max_length=2000)


@router.post("/lakes/{lake_id}/metrics:preview", dependencies=[Depends(requires("lake.read"))])
def preview_metric(
    lake_id: uuid.UUID,
    body: PreviewIn,
    principal: Principal = Depends(get_principal),
    scoped: TenantSession = Depends(get_scoped),
) -> dict[str, Any]:
    """Compute a formula against the source **before** it is saved.

    A metric nobody has executed is a sentence about arithmetic. Running it in
    the editor is what turns *"average tenure in months"* from something that
    sounds right into something that returned 41.3 against 12,400 rows — and
    the number is the fastest possible review of the formula.

    Three constraints, all enforced here rather than trusted:

    * the caller supplies an **expression**, never a statement — the `SELECT`,
      the `FROM` and the `LIMIT` are ours;
    * a keyword denylist refuses anything that is not a read, on top of the
      connection's read-only grant, which remains the actual control;
    * the executed SQL is **returned**, so what ran is visible rather than
      described.
    """
    for label, sql in (("expression", body.expression), ("filter", body.where or "")):
        if _FORBIDDEN.search(sql) or ";" in sql:
            raise preview_not_read_only(
                message=f"The {label} may only read.",
                details={"offending": sql[:200], "field": label},
            )

    conn = _one(
        scoped,
        "SELECT id, name, connector_kind, config, credential_ref, status "
        "FROM helix_connections WHERE id = :id",
        id=body.connection_id,
    )
    if conn is None:
        raise not_found(message="No such connection.")

    from ..connect import get_connector, vault

    config = dict(conn.config or {})
    if conn.credential_ref:
        config |= vault.get(scoped, conn.credential_ref)

    safe_table = re.sub(r"[^A-Za-z0-9_.\"]", "", body.table)
    statement = f"SELECT {body.expression} AS value FROM {safe_table}"
    if body.where:
        statement += f" WHERE {body.where}"
    statement += " LIMIT 1"

    connector = get_connector(conn.connector_kind)
    reader = getattr(connector, "run_readonly", None)
    if reader is None:
        return {
            "ok": False,
            "executed_sql": statement,
            "detail": (
                f"The {conn.connector_kind} connector does not expose a read-only query path, "
                "so this formula cannot be previewed here."
            ),
            "remediation": "Save it and verify against the Playground instead.",
        }

    try:
        result = reader(config, statement)
    except Exception as exc:  # noqa: BLE001
        return {
            "ok": False,
            "executed_sql": statement,
            # The engine's own message, verbatim. Rewriting it into something
            # friendlier is how "column does not exist" becomes "something went
            # wrong" and the author loses the one clue they needed.
            "detail": f"{type(exc).__name__}: {exc}",
        }

    ledger.write(
        scoped,
        event_type="atlas.metric.previewed",
        actor=ledger.Actor.user(principal.user_id) if principal.user_id else ledger.Actor.process("editor"),
        subject_kind="connection",
        subject_id=conn.id,
        lake_id=lake_id,
        payload={"executed_sql": statement, "table": body.table},
    )

    return {
        "ok": True,
        "value": result.get("value") if isinstance(result, dict) else result,
        "row_count": result.get("row_count") if isinstance(result, dict) else None,
        # Echoed so the author sees what ran, not a description of it.
        "executed_sql": statement,
        "connection": conn.name,
    }


# --------------------------------------------------------------------------- #
#  The write path — ONE endpoint for every editor
# --------------------------------------------------------------------------- #
class SaveIn(BaseModel):
    """Values keyed by the schema's field keys. Unknown keys are refused."""

    title: str | None = None
    values: dict[str, Any] = Field(default_factory=dict)
    body_md: str | None = None


@router.patch("/lakes/{lake_id}/concepts/{concept_id}/editor", dependencies=[Depends(requires("concept.write"))])
def save_editor(
    lake_id: uuid.UUID,
    concept_id: uuid.UUID,
    body: SaveIn,
    principal: Principal = Depends(get_principal),
    scoped: TenantSession = Depends(get_scoped),
) -> dict[str, Any]:
    """Save a structured edit.

    Every editor writes through here, so the one rule that must not have a hole
    holds for all of them: **changing meaning resets certification**. A formula
    change is a meaning change exactly as a definition change is, and a second
    write path that skipped the reset would certify text nobody read.

    Renaming the *title* alone does not reset it. The title is a label, and
    resetting on a typo fix trains stewards to leave typos alone.
    """
    c = _concept(scoped, lake_id, concept_id)
    schema = EDITOR_SCHEMAS.get(c.node_type, DEFAULT_SCHEMA)
    by_key = {f["key"]: f for f in schema["fields"]}

    unknown = sorted(set(body.values) - set(by_key))
    if unknown:
        raise editor_field_required(
            message="This concept type has no such field.",
            details={"unknown_fields": unknown, "node_type": c.node_type},
            remediation=(
                "The editor schema is served by `GET .../editor`. Sending a field it does "
                "not declare would write frontmatter no form can ever show again."
            ),
        )

    missing = [
        f["label"]
        for f in schema["fields"]
        if f.get("required")
        and f["key"] in body.values
        and not str(body.values.get(f["key"]) or "").strip()
    ]
    if missing:
        raise editor_field_required(
            message=f"{', '.join(missing)} cannot be empty on a {schema['label']}.",
            details={"fields": missing},
        )

    frontmatter = dict(c.frontmatter or {})
    description = c.description
    not_definitions = c.not_definitions
    content_changed = False

    for key, value in body.values.items():
        field = by_key[key]
        if field.get("maps_to") == "description":
            if value != description:
                content_changed = True
            description = value
        elif key == "not_definitions":
            if value != (not_definitions or []):
                content_changed = True
            not_definitions = value
        else:
            if frontmatter.get(key) != value:
                # Frontmatter carries formulas, conditions and effective dates —
                # all of which ARE the meaning, not decoration about it.
                content_changed = True
            if value in (None, "", [], {}):
                frontmatter.pop(key, None)
            else:
                frontmatter[key] = value

    if body.body_md is not None and body.body_md != c.body_md:
        content_changed = True

    scoped.session.execute(
        sqltext(
            """
            UPDATE helix_concepts
               SET title = COALESCE(:title, title),
                   description = :desc,
                   body_md = COALESCE(:body, body_md),
                   frontmatter = CAST(:fm AS jsonb),
                   not_definitions = CAST(:nd AS jsonb),
                   authored_by_user_id = :by,
                   updated_at = now()
             WHERE id = :c AND recorded_to IS NULL
            """
        ),
        {
            "title": body.title, "desc": description, "body": body.body_md,
            "fm": __import__("json").dumps(frontmatter, default=str),
            "nd": __import__("json").dumps(not_definitions or [], default=str), "by": principal.user_id, "c": concept_id,
        },
    )

    ledger.write(
        scoped,
        event_type="atlas.concept.edited",
        actor=ledger.Actor.user(principal.user_id) if principal.user_id else ledger.Actor.process("editor"),
        subject_kind="concept",
        subject_id=concept_id,
        lake_id=lake_id,
        payload={
            "path": c.path,
            "node_type": c.node_type,
            "fields": sorted(body.values),
            "content_changed": content_changed,
        },
    )

    return {
        "saved": True,
        "content_changed": content_changed,
    }


# --------------------------------------------------------------------------- #
#  Authoring — a steward writing meaning the sources do not contain
# --------------------------------------------------------------------------- #
#: Types a person may author by hand. `Source Table` is absent deliberately:
#: schema truth comes from Connect, and a hand-written table concept would let
#: the Atlas and the source disagree about what exists.
AUTHORABLE = (
    "Glossary Term", "Metric", "Business Rule", "Entity",
    "Anti-Pattern", "Process", "Skill",
)


class CreateIn(BaseModel):
    node_type: str
    title: str = Field(min_length=2, max_length=200)
    description: str | None = None
    namespace: str | None = None
    #: Set to author into a product's own layer instead of the lake's shared
    #: one. The same overlay rule as everywhere else: product wins on the path.
    product_id: uuid.UUID | None = None
    values: dict[str, Any] = Field(default_factory=dict)


#: The folder each type lands in. Written out rather than pluralised by adding
#: an "s", which produced `entitys` and `anti-patterns` alongside `metrics` —
#: paths appear in citations an auditor reads, and a typo there is permanent
#: because the path is the concept's identity.
_FOLDERS: dict[str, str] = {
    "Glossary Term": "glossary",
    "Metric": "metrics",
    "Business Rule": "rules",
    "Entity": "entities",
    "Anti-Pattern": "anti-patterns",
    "Process": "processes",
    "Skill": "skills",
    "Document": "documents",
    "Source Table": "tables",
}


def _slugify(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-") or "concept"


@router.post("/lakes/{lake_id}/concepts", dependencies=[Depends(requires("concept.write"))])
def create_concept(
    lake_id: uuid.UUID,
    body: CreateIn,
    principal: Principal = Depends(get_principal),
    scoped: TenantSession = Depends(get_scoped),
) -> dict[str, Any]:
    """Author a concept the sources cannot produce.

    Extraction can tell you a `salary` column exists. It cannot tell you that
    *"attrition excludes interns"*, that the gratuity rule cites a statute, or
    what the business means by "active customer" — those are Glossary Terms,
    Business Rules and Metrics that a person writes. Without this endpoint the
    structured editors could only ever edit what a compile happened to produce,
    which is the smaller and less valuable half of a meaning layer.

    **It starts `draft` and `uncertified`.** A concept created and immediately
    certified would make the ladder a formality; a concept created `active`
    would be retrievable before anyone read it.
    """
    if body.node_type not in AUTHORABLE:
        raise editor_field_required(
            message=f"{body.node_type} concepts are not authored by hand.",
            details={"node_type": body.node_type, "authorable": list(AUTHORABLE)},
            remediation=(
                "Source Tables and Documents come from Connect and a compile — writing one "
                "here would let the Atlas and the source disagree about what exists, and the "
                "source always wins that argument."
            ),
        )

    schema = EDITOR_SCHEMAS.get(body.node_type, DEFAULT_SCHEMA)
    by_key = {f["key"]: f for f in schema["fields"]}

    namespace = body.namespace or None
    folder = _FOLDERS.get(body.node_type) or (_slugify(schema["label"]) + "s")
    path = f"{namespace + '/' if namespace else ''}{folder}/{_slugify(body.title)}"

    clash = _one(
        scoped,
        "SELECT id FROM helix_concepts WHERE lake_id = :l AND path = :p "
        "AND recorded_to IS NULL AND product_id IS NOT DISTINCT FROM :prod",
        l=lake_id, p=path, prod=body.product_id,
    )
    if clash is not None:
        raise editor_field_required(
            message=f"A concept already lives at {path}.",
            details={"path": path, "existing_id": str(clash.id)},
            remediation="Open the existing concept and edit it, or choose a different title.",
        )

    frontmatter: dict[str, Any] = {}
    description = body.description
    not_definitions: list[dict[str, Any]] = []
    for key, value in body.values.items():
        field = by_key.get(key)
        if field is None or value in (None, "", [], {}):
            continue
        if field.get("maps_to") == "description":
            description = value
        elif key == "not_definitions":
            not_definitions = value
        else:
            frontmatter[key] = value

    frontmatter["generated"] = {
        "by": f"human:{principal.user_id}",
        "at": __import__("datetime").datetime.now(__import__("datetime").timezone.utc).isoformat(),
    }

    from ..graph.repository import ConceptWrite, write_concept

    actor = (
        ledger.Actor.user(principal.user_id) if principal.user_id
        else ledger.Actor.process("editor")
    )
    concept_id = write_concept(
        scoped,
        lake_id=lake_id,
        product_id=body.product_id,
        spec=ConceptWrite(
            path=path,
            node_type=body.node_type,
            namespace=namespace,
            title=body.title,
            description=description,
            frontmatter=frontmatter,
            not_definitions=not_definitions,
            # Draft, always. Authoring is not publishing, and a concept that is
            # retrievable the instant it is typed has skipped the whole ladder.
            lifecycle="draft",
            sensitivity="internal",
            owner_user_id=principal.user_id,
        ),
        actor=actor,
    )

    return {
        "id": str(concept_id),
        "path": path,
        "node_type": body.node_type,
        "lifecycle": "draft",
        "layer": "product" if body.product_id else "lake",
        "note": (
            "Created as a draft. It becomes retrievable when you set it active, and "
            "carries a certificate only once somebody other than its author verifies it."
        ),
    }


# ---------------------------------------------------------------------------
#  Serving the original file
# ---------------------------------------------------------------------------
@router.get("/lakes/{lake_id}/concepts/{concept_id}/file")
def concept_file(
    lake_id: uuid.UUID,
    concept_id: uuid.UUID,
    download: bool = False,
    scoped: TenantSession = Depends(get_scoped),
):
    """Stream the document this concept was extracted from.

    **A reviewer cannot check an extraction against another extraction.** The
    whole job on the review screen is *"does this passage say what the source
    says?"*, and answering it needs the source. Showing only our own parse and
    asking somebody to confirm it is asking them to confirm our work with our
    work.

    Three things this refuses to do, in order of how badly they would end:

    * **Escape the connection's root.** The stored path is joined to the root
      and the result is then checked to still be *inside* it. A concept row is
      not a trusted input — it is data, and `../../etc/passwd` is a string a
      connector could have written. `Path.resolve()` before the comparison,
      because the check is meaningless against a path containing `..`.
    * **Serve a type nobody asked for.** Only the extensions the files connector
      itself accepts are served, so this endpoint cannot become a general file
      server pointed at a customer's disk.
    * **Guess the content type.** An unknown type is served as
      `application/octet-stream` and downloads. Guessing `text/html` for
      something a customer uploaded is a stored-XSS delivery mechanism.
    """
    import mimetypes  # noqa: PLC0415
    from pathlib import Path  # noqa: PLC0415

    from fastapi.responses import FileResponse  # noqa: PLC0415

    from ..connect.files import SUPPORTED  # noqa: PLC0415
    from ..errors import invalid_action  # noqa: PLC0415

    c = _concept(scoped, lake_id, concept_id)
    fm = c.frontmatter if isinstance(getattr(c, "frontmatter", None), dict) else {}

    # `resource` reads "<Connection name>:<relative path>" and the source entry
    # carries `connection://<id>/<name>`. The id is the reliable half — a
    # connection can be renamed, and a lookup by name would then serve the
    # wrong root or nothing.
    conn_id = None
    for src in (fm.get("sources") or []):
        res = str((src or {}).get("resource") or "")
        if res.startswith("connection://"):
            conn_id = res[len("connection://"):].split("/", 1)[0]
            break

    rel = str(fm.get("resource") or "")
    if ":" in rel:
        rel = rel.split(":", 1)[1]
    rel = rel.lstrip("./").strip()

    if not conn_id or not rel:
        raise not_found(
            message="This concept does not record a file it came from.",
        )

    row = scoped.session.execute(
        sqltext(
            "SELECT config FROM helix_connections "
            " WHERE org_id = :org AND id = CAST(:c AS uuid)"
        ),
        {"org": scoped.org_id, "c": conn_id},
    ).scalar_one_or_none()
    root_raw = (row or {}).get("root_path")
    if not root_raw:
        raise not_found(message="The connection this file came from is gone.")

    root = Path(str(root_raw)).resolve()
    target = (root / rel).resolve()

    # The containment check, AFTER resolving both sides. `..` inside `rel`
    # is normalised away by resolve(), so a prefix comparison here is a real
    # check rather than a string that looks like one.
    if root not in target.parents and target != root:
        raise invalid_action(
            message="That path is outside the connection's root.",
            details={"hint": "A file is only served from the folder its "
                             "connection was pointed at."},
        )
    if target.suffix.lower() not in SUPPORTED:
        raise invalid_action(
            message=f"{target.suffix or 'This file type'} is not a servable document.",
            details={"servable": sorted(SUPPORTED)},
        )
    if not target.is_file():
        raise not_found(message="The file is recorded but no longer on disk.")

    media, _ = mimetypes.guess_type(target.name)
    return FileResponse(
        target,
        media_type=media or "application/octet-stream",
        filename=target.name if download else None,
        # Inline for a PDF the browser can render; attachment when asked.
        content_disposition_type="attachment" if download else "inline",
    )


# --------------------------------------------------------------------------- #
#  Draft governed objects from documents — the LLM reads, a human keeps
# --------------------------------------------------------------------------- #
class DraftFromDocsIn(BaseModel):
    #: Document concept paths to read; empty means every document in the lake.
    document_paths: list[str] = Field(default_factory=list)
    product_id: uuid.UUID | None = None


@router.post("/lakes/{lake_id}/authoring/from-documents", dependencies=[Depends(requires("concept.write"))])
def draft_from_documents(
    lake_id: uuid.UUID,
    body: DraftFromDocsIn,
    scoped: TenantSession = Depends(get_scoped),
) -> dict[str, Any]:
    """Read the lake's ingested documents and DRAFT typed objects from them.

    Writes nothing. Returns glossary terms, business rules, metrics and
    entities the model extracted, each with the exact sentence it came from,
    for a human to accept or reject. The business user uploads files (through
    the Files connector); this turns them into governed drafts instead of
    blank forms.
    """
    from ..graph import document_authoring  # noqa: PLC0415

    return document_authoring.draft_from_documents(
        scoped, lake_id=lake_id,
        document_paths=body.document_paths or None,
        product_id=body.product_id,
    )


class AcceptDraftsIn(BaseModel):
    #: The drafts the human ticked, in the shape `from-documents` returned.
    drafts: list[dict[str, Any]]
    product_id: uuid.UUID | None = None


@router.post("/lakes/{lake_id}/authoring/accept-drafts", dependencies=[Depends(requires("concept.write"))])
def accept_drafts(
    lake_id: uuid.UUID,
    body: AcceptDraftsIn,
    principal: Principal = Depends(get_principal),
    scoped: TenantSession = Depends(get_scoped),
) -> dict[str, Any]:
    """Create the accepted drafts as `draft`, `uncertified` concepts."""
    from ..graph import document_authoring  # noqa: PLC0415

    return document_authoring.accept_drafts(
        scoped, lake_id=lake_id, drafts=body.drafts,
        product_id=body.product_id, principal_user_id=principal.user_id,
    )
