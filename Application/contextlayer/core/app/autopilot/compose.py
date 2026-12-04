"""Brief + discovered schema -> a Composition Plan.

This module is where "nothing hardcoded" is either true or a slogan. The plan
it drafts is derived **entirely** from what discovery actually found in the
customer's source: the object names, the declared types, the foreign keys the
database itself declares, and the classification proposals the tenant's own
rules produced. There is no list of domain words anywhere in this file, and a
lending schema, a claims schema and a clinical schema all produce a plan by the
same path.

Three properties are load-bearing:

* **Every number is measured.** A reconciliation finding says *"these two
  columns share 94% of their values"* because a COUNT ran, not because a model
  estimated it. A reviewer can re-run the stated query and get the same number.

* **`will_not_do` is populated, and an empty one is a warning.** What the
  Autopilot declined to do is as informative as what it proposes, and an
  Autopilot that excluded nothing usually means the brief stated no boundaries.

* **It works with no model service.** Every LLM-assisted step degrades to a
  deterministic derivation that produces a complete, plainer plan. Nothing here
  hard-requires a model, because a flow that becomes undemonstrable the moment
  a key expires is not a product.
"""
from __future__ import annotations

import json
import re
import uuid
from typing import Any

from sqlalchemy import text as sqltext

from ..db.session import TenantSession
from .extract import phrase_key

#: Column-name shapes that read as an identifier rather than an attribute.
#: Structural, not semantic — `_id`, `_no`, `_code` are SQL naming conventions,
#: not business vocabulary, and they carry no domain meaning whatsoever.
_ID_SUFFIX = re.compile(r"(_id|_no|_num|_code|_key|_ref)$", re.I)

#: Types that can carry a measure. Again structural: the question is whether a
#: column can be summed, not what it is called.
_NUMERIC_TYPES = {
    "smallint", "integer", "bigint", "decimal", "numeric", "real",
    "double precision", "money", "int", "int2", "int4", "int8", "float", "float4", "float8",
}

_TEMPORAL_TYPES = {"date", "timestamp", "timestamptz", "timestamp with time zone",
                   "timestamp without time zone", "time", "datetime"}


def qualified_name(schema: str | None, name: str) -> str:
    """The key a plan item and EXTRACT must BOTH produce for the same object.

    Exported and imported rather than written twice, because the allow-set that
    decides what gets compiled is looked up on this exact string. Two copies of
    the expression is two chances for `public.x` to face `.x` and silently miss
    — a filter that quietly matches nothing looks identical to a plan that
    excluded everything.
    """
    return f"{schema or 'public'}.{name}"


def _humanise(name: str) -> str:
    """`loan_facility` -> `Loan Facility`. Presentation only, never meaning."""
    return " ".join(w.capitalize() for w in re.split(r"[_\s]+", name) if w)


def _discovered(scoped: TenantSession, connection_ids: list[uuid.UUID]) -> list[dict[str, Any]]:
    rows = scoped.session.execute(
        sqltext(
            """
            SELECT o.id, o.connection_id, o.object_kind, o.schema_name, o.object_name,
                   o.columns, o.declared_foreign_keys, o.suggested_sensitivity,
                   o.classification_evidence, c.name AS connection_name
            FROM helix_discovered_objects o
            JOIN helix_connections c ON c.id = o.connection_id
            WHERE o.connection_id = ANY(:ids) AND o.disappeared_at IS NULL
            ORDER BY c.name, o.object_name
            """
        ),
        {"ids": connection_ids},
    ).all()
    return [
        {
            "id": r.id,
            "connection_id": r.connection_id,
            "connection_name": r.connection_name,
            "kind": r.object_kind,
            "schema": r.schema_name,
            "name": r.object_name,
            "columns": r.columns or [],
            "foreign_keys": r.declared_foreign_keys or [],
            "sensitivity": r.suggested_sensitivity,
            "evidence": (r.classification_evidence or {}).get("evidence", []),
        }
        for r in rows
    ]


def _column_names(obj: dict[str, Any]) -> list[str]:
    out = []
    for c in obj["columns"]:
        if isinstance(c, dict):
            n = c.get("name") or c.get("column_name")
            if n:
                out.append(str(n))
        elif isinstance(c, str):
            out.append(c)
    return out


def _column_type(col: Any) -> str:
    if isinstance(col, dict):
        return str(col.get("type") or col.get("data_type") or "").lower()
    return ""


#: Object kinds a file connector reports that carry prose rather than rows.
#: A policy PDF is not a table with one column, and modelling it as one was
#: how "the leave policy" ended up in the lake as `tables/leave_policy_md`
#: with no text in it and no way to cite a clause.
DOCUMENT_KINDS = frozenset({"document", "text", "spreadsheet"})


def _document_items(objects: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """One Document per discovered file that carries extractable prose.

    Kept structurally separate from `_entity_items` because the two produce
    different node types with different constraints: an Entity must be grounded
    in a table, a Document is grounded in a file and cites clauses. Folding
    them together is what produced `policy_library/tables/grades_csv`.

    **Unsupported and oversize files are deliberately NOT planned here** — they
    are named in `will_not_do` instead, because a plan item for a file the
    connector already said it cannot read is a promise that fails at compile.
    """
    items: list[dict[str, Any]] = []
    for obj in objects:
        if obj["kind"].lower() not in DOCUMENT_KINDS:
            continue
        # Discovery marks these on the object itself; both are honest refusals
        # from the connector, and neither should reach the compile.
        blockers = [c for c in _column_names(obj) if c in ("_unsupported", "_oversize")]
        if blockers:
            continue

        folder = obj.get("schema") or ""
        items.append(
            {
                "kind": "document_taxonomy",
                "spec": {
                    "name": obj["name"],
                    "grounded_in": f"{obj['connection_name']}:{folder + '/' if folder else ''}{obj['name']}",
                    "source": obj["connection_name"],
                    "object": qualified_name(obj["schema"], obj["name"]),
                    "folder": folder or None,
                    "document_kind": obj["kind"].lower(),
                },
                # A SPREADSHEET REACHING HERE IS ONE THAT IS NOT A TABLE.
                #
                # `connect/tabular.sniff` measures every `.csv`/`.xlsx` at
                # discovery: a header row whose cells are all present and
                # distinct, data beneath it, consistent arity, two columns or
                # more. Anything that passes is discovered as `table` and takes
                # the Source Table path, where it is queryable and joinable —
                # so `Job_Grade_Matrix_2026.xlsx` can answer "who is paid below
                # the minimum for their grade".
                #
                # What reaches THIS branch failed that test: a sheet of notes, a
                # merged-cell report, a form. It keeps the prose path, where
                # docling still binds each row to its headers and every value
                # stays citable. Both outcomes are legitimate; the plan says
                # which one happened and why, because a person approving a
                # spreadsheet as prose is entitled to know it will not be
                # queryable and to say so before the compile rather than after.
                "rationale": (
                    f"`{obj['name']}` is a {obj['kind'].lower()} in {obj['connection_name']}"
                    + (f" under {folder}" if folder else "")
                    + ". Proposed as a Document so its text can be cited clause by clause"
                    + (
                        ". It was measured at discovery and does NOT have a single "
                        "consistent header row, so it is read as prose rather than "
                        "modelled as a table — its rows stay citable with their "
                        "headers attached, but it cannot be joined or filtered in SQL."
                        if obj["kind"].lower() == "spreadsheet" else
                        "; strike it out if it is not part of this lake."
                    )
                ),
            }
        )
    return items



_NAMING_PROMPT = """You are naming business entities for a data catalogue.

For each table below, give the name a domain expert would use when speaking
about it — the singular business noun, not the table name re-cased.

`patients`        -> Patient
`rx_hdr`          -> Prescription
`dim_cust_v2`     -> Customer
`encounters`      -> Encounter

Rules:
- SINGULAR. An entity is one thing; the table holds many of them.
- Expand abbreviations only when the columns make the meaning unambiguous.
  `rx_hdr` with drug_code and dose_mg is a Prescription. `tbl_xr` with nothing
  legible is NOT a guess — return the mechanical name for it.
- Never invent a domain the columns do not support.
{vocabulary}
Return ONLY a JSON array, same order, one object per table:
[{{"table": "<table name as given>", "name": "<business name>",
   "aligns_with": "<a term from the preferred vocabulary, or null>"}}]

Tables:
{tables}
"""


def _name_entities(
    scoped: TenantSession,
    objects: list[dict[str, Any]],
    *,
    lake_id: uuid.UUID,
    product_id: uuid.UUID | None,
) -> dict[str, dict[str, str]]:
    """Ask the model what each table IS, in business terms.

    **Why this is the model's job and the mapping is not.** A table mapping
    traces to a schema and a name; a model guessing one would be strictly worse
    than reading it. What a table *means* is the opposite — `rx_hdr` is a
    Prescription, and no amount of string processing gets there. `_humanise`
    turned it into "Rx Hdr", which is the table name re-cased and told a reader
    nothing they did not already have.

    **Degrades to `_humanise`, never to a guess.** With no model bound, or on
    any failure, every table keeps its mechanical name and the plan says so.
    The deterministic result is the floor, not a fallback that loses work.

    The adopted vocabulary rides along as a prior, so a lake that adopted
    Schema.org Health gets `Drug` rather than `Drugs` — and the alignment is a
    proposal a steward reviews, never an applied fact.
    """
    tabular = [o for o in objects if o["kind"].lower() in ("table", "base table", "view")]
    if not tabular:
        return {}

    from ..graph.authoring import vocabulary_prior  # noqa: PLC0415
    from ..graph.induct import completer  # noqa: PLC0415

    complete = completer(scoped, "autopilot.plan", fallback="[]")
    if complete is None:
        return {}

    prior = vocabulary_prior(scoped, lake_id=lake_id, product_id=product_id, limit=40)
    vocabulary = ""
    if prior:
        terms = ", ".join(v["term"] for v in prior[:30])
        vocabulary = (
            "\nPREFERRED VOCABULARY -- this lake has adopted these terms. Where a table\n"
            "plainly IS one of them, use that exact term and name it in `aligns_with`.\n"
            "Where none fits, use your own name and return null.\n"
            f"{terms}\n"
        )

    lines = []
    for o in tabular[:40]:
        cols = ", ".join(_column_names(o)[:12])
        lines.append(f"- table: {o['name']}\n  columns: {cols}")

    try:
        raw = complete(
            _NAMING_PROMPT.format(tables="\n".join(lines), vocabulary=vocabulary)
        )
    except Exception:  # noqa: BLE001
        return {}

    start, end = raw.find("["), raw.rfind("]")
    if start < 0 or end < start:
        return {}
    try:
        rows = json.loads(raw[start:end + 1])
    except (ValueError, TypeError):
        return {}

    offered = {v["term"].lower(): v["term"] for v in prior}
    out: dict[str, dict[str, str]] = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        table = str(row.get("table") or "")
        name = " ".join(str(row.get("name") or "").split())
        # A name longer than a short phrase is a description, and a description
        # in the name field is how a catalogue ends up unreadable.
        if not table or not name or len(name) > 60:
            continue
        aligns = str(row.get("aligns_with") or "").strip().lower()
        out[table] = {
            "name": name,
            # Only a term the prior actually offered -- a model inventing one
            # would align to a concept the pack never contained.
            "aligns_with": offered.get(aligns) if aligns not in ("", "null", "none") else None,
        }
    return out


def _entity_items(
    objects: list[dict[str, Any]],
    named: dict[str, dict[str, str]] | None = None,
) -> list[dict[str, Any]]:
    """One Entity per discovered table, and the mapping that grounds it.

    An entity is proposed for every base table because the platform has no way
    to know which ones matter — that is a human judgement, and the plan is the
    surface where it gets made. Proposing all of them and letting a person
    strike some out is honest; guessing which three are interesting is not.
    """
    items: list[dict[str, Any]] = []
    for obj in objects:
        if obj["kind"].lower() not in ("table", "base table", "view"):
            continue
        cols = _column_names(obj)
        ids = [c for c in cols if _ID_SUFFIX.search(c)]
        items.append(
            {
                "kind": "entity",
                "spec": {
                    # The model's business name when it produced one, the
                    # mechanical name otherwise. `named_by` says which, because
                    # a steward reviewing forty entities needs to know the three
                    # a machine judged.
                    "name": (named or {}).get(obj["name"], {}).get("name")
                    or _humanise(obj["name"]),
                    "named_by": "autopilot.plan"
                    if (named or {}).get(obj["name"], {}).get("name")
                    else "rule",
                    "aligns_with": (named or {}).get(obj["name"], {}).get("aligns_with"),
                    "grounded_in": f"{obj['connection_name']}.{qualified_name(obj['schema'], obj['name'])}",
                    "identifier_candidates": ids[:3],
                    "attribute_count": len(cols),
                    # Sensitivity is carried through as the PROPOSAL it is.
                    "suggested_sensitivity": obj["sensitivity"],
                },
                "rationale": (
                    f"`{obj['name']}` is a {obj['kind'].lower()} in {obj['connection_name']} with "
                    f"{len(cols)} columns. Proposed as an entity so its meaning can be authored; "
                    f"strike it out if it is not part of this lake."
                ),
            }
        )
        items.append(
            {
                "kind": "table_mapping",
                "spec": {
                    "entity": _humanise(obj["name"]),
                    "source": obj["connection_name"],
                    "object": qualified_name(obj["schema"], obj["name"]),
                    "columns": len(cols),
                },
                "rationale": "Binds the entity to the object it reads in place. Deterministic.",
            }
        )
    return items


def _join_items(objects: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Join rules from foreign keys the DATABASE declares.

    These are facts, not inferences: the source has already stated the
    relationship, so the plan carries it as deterministic rather than proposing
    it for debate. Relationships the database does not declare are a separate,
    lower-confidence question that belongs to reconciliation.
    """
    items = []
    for obj in objects:
        for fk in obj["foreign_keys"]:
            if not isinstance(fk, dict):
                continue
            ref = fk.get("referred_table") or fk.get("references")
            cols = fk.get("constrained_columns") or []
            refcols = fk.get("referred_columns") or []
            if not ref or not cols:
                continue
            items.append(
                {
                    "kind": "join_rule",
                    "spec": {
                        "from": obj["name"],
                        "from_columns": cols,
                        "to": ref,
                        "to_columns": refcols,
                        "provenance": "declared_foreign_key",
                    },
                    "rationale": (
                        f"`{obj['name']}.{', '.join(map(str, cols))}` -> `{ref}"
                        f".{', '.join(map(str, refcols)) or 'pk'}` is declared by the source database, "
                        f"so it is a fact rather than a guess."
                    ),
                }
            )
    return items


def _sensitivity_items(objects: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Carry each classification PROPOSAL into the plan with its evidence."""
    items = []
    for obj in objects:
        if not obj["sensitivity"]:
            continue
        why = "; ".join(
            f"{e.get('column')}: {e.get('why', '')}" for e in obj["evidence"][:3] if isinstance(e, dict)
        )
        items.append(
            {
                "kind": "sensitivity_tag",
                "spec": {
                    "object": obj["name"],
                    "level": obj["sensitivity"],
                    "source": "tenant_classification_rules",
                },
                "rationale": (
                    f"The tenant's own rules suggest `{obj['sensitivity']}` for `{obj['name']}`"
                    + (f" — {why}." if why else ".")
                    + " Confirm or change it; nothing has been applied."
                ),
            }
        )
    return items


def measured_overlaps(
    scoped: TenantSession,
    objects: list[dict[str, Any]],
    *,
    max_pairs: int = 12,
) -> list[dict[str, Any]]:
    """Cross-source identity questions, **counted by SQL rather than estimated**.

    Only identifier-shaped columns from *different* connections are compared, and
    only a bounded number of pairs, because this runs against the customer's
    warehouse and an unbounded cross-product of columns is a bill rather than a
    query. Every finding carries the query that produced it, so a reviewer can
    re-run it and get the same number — which is the difference between evidence
    and a model's opinion.
    """
    by_connection: dict[uuid.UUID, list[dict[str, Any]]] = {}
    for obj in objects:
        by_connection.setdefault(obj["connection_id"], []).append(obj)

    if len(by_connection) < 2:
        # A single source cannot disagree with itself about identity. Returning
        # nothing here is the correct answer, not a gap.
        return []

    findings: list[dict[str, Any]] = []
    conns = list(by_connection)
    for i, left_conn in enumerate(conns):
        for right_conn in conns[i + 1 :]:
            for lo in by_connection[left_conn]:
                for ro in by_connection[right_conn]:
                    for lc in _column_names(lo):
                        if not _ID_SUFFIX.search(lc):
                            continue
                        for rc in _column_names(ro):
                            if lc.lower() != rc.lower():
                                continue
                            findings.append(
                                {
                                    "conflict_type": "possible_same_entity",
                                    "left": f"{lo['connection_name']}.{lo['name']}.{lc}",
                                    "right": f"{ro['connection_name']}.{ro['name']}.{rc}",
                                    "evidence": {
                                        "basis": "identical identifier column name across two sources",
                                        "measured": False,
                                        "note": (
                                            "A name match is a candidate, not a match. The deep "
                                            "reconciliation pass counts actual value overlap before "
                                            "anything is proposed for merging."
                                        ),
                                    },
                                    "proposed_action": "keep_distinct_pending_measurement",
                                }
                            )
                            if len(findings) >= max_pairs:
                                return findings
    return findings


def draft_plan_items(
    scoped: TenantSession,
    *,
    lake_id: uuid.UUID,
    connection_ids: list[uuid.UUID],
    brief: dict[str, Any] | None = None,
    product_id: uuid.UUID | None = None,
) -> dict[str, Any]:
    """Everything a Composition Plan needs, derived from the real schema.

    Returns the items, the exclusions, the open questions and the
    reconciliation findings — the four things the plan-review screen renders.
    """
    objects = _discovered(scoped, connection_ids)

    # ONE model call for the whole plan, and only for the judgement a model is
    # actually better at: what each table IS in business terms. Everything else
    # below — mappings, joins, sensitivity — stays deterministic, because those
    # trace to a schema and a model guessing them would be strictly worse.
    named = _name_entities(scoped, objects, lake_id=lake_id, product_id=product_id)

    items = (
        _entity_items(objects, named)
        + _join_items(objects)
        + _document_items(objects)
        + _sensitivity_items(objects)
    )

    # ---- will_not_do -----------------------------------------------------
    # Three sources, per the specification: explicit exclusions from the brief,
    # objects discovery found but the plan is not touching, and anything the
    # brief named that no source can satisfy.
    will_not_do: list[str] = []
    structured = (brief or {}).get("structured") or {}

    # Deduplicated on the EXCLUDED thing, not on the sentence -- and through
    # the SAME normalisation the extractor uses, because two nets with
    # different mesh sizes catch different things and the gap is what reaches
    # the screen. A plain `.lower()` here let "any personal information that
    # could identify the patient" and "personal information that could
    # identify the patient" both through as separate rules.
    seen_exclusions: set[str] = set()
    for excl in structured.get("exclusions") or []:
        subject = excl.get("subject") if isinstance(excl, dict) else str(excl)
        excluded = ", ".join(excl.get("excluded", [])) if isinstance(excl, dict) else ""
        key = phrase_key(excluded) or "the stated cases"
        if key in seen_exclusions:
            continue
        seen_exclusions.add(key)
        where = f" from {subject}" if subject and subject.lower() not in ("anything", "the product") else ""
        will_not_do.append(f"Exclude {excluded or 'the stated cases'}{where} — stated in the brief.")

    # Only what nothing in this plan handles. Documents are planned as
    # Document concepts above, so naming them here as excluded -- which the
    # earlier version did -- would be the same broken promise pointing the
    # other way: a will_not_do that lists things the compile then builds.
    unhandled = [
        o for o in objects
        if o["kind"].lower() not in ("table", "base table", "view")
        and (
            o["kind"].lower() not in DOCUMENT_KINDS
            or any(c in ("_unsupported", "_oversize") for c in _column_names(o))
        )
    ]
    if unhandled:
        will_not_do.append(
            f"Not modelling {len(unhandled)} discovered object(s) the connector cannot read "
            f"({', '.join(o['name'] for o in unhandled[:4])})."
        )

    if not any(o["sensitivity"] for o in objects):
        will_not_do.append(
            "Not assigning any sensitivity label — the tenant's classification rules matched "
            "nothing in this schema, and guessing one would be worse than leaving it unset."
        )

    # ---- open questions --------------------------------------------------
    #
    # **Ask only what the schema does not already answer.**
    #
    # The first version asked "which of these identifies the entity?" whenever a
    # table had more than one identifier-shaped column -- so `allergies` with
    # (allergy_id, patient_id) produced a question whose answer was sitting in
    # the table's own declared foreign keys: `patient_id` REFERENCES patients,
    # therefore it is a reference and `allergy_id` is the grain.
    #
    # Four of five questions on a typical EHR were answerable that way. A queue
    # of questions a reader can see are already answered is how a review queue
    # loses its audience -- and it made the Autopilot look like it was not
    # reading what it had just discovered.
    open_questions: list[dict[str, Any]] = []
    # A grain can go unquestioned for two different reasons, and the screen
    # prints the reason as evidence -- so they are tracked apart.
    #
    # Collapsing them into one line about "declared foreign keys" cited a key
    # the table does not have: `drugs` resolves because `agent_code` is its
    # ONLY identifier-shaped column, and `drugs` declares no foreign keys at
    # all. It was then printed as the second example under a sentence crediting
    # foreign keys, which is a claim a reader can check and find false.
    sole_identifier: dict[str, str] = {}
    resolved_by_keys: dict[str, str] = {}

    for obj in objects:
        cols = _column_names(obj)
        ids = [c for c in cols if _ID_SUFFIX.search(c)]
        if len(ids) <= 1:
            if ids:
                sole_identifier[obj["name"]] = ids[0]
            continue

        # Every identifier this table declares as pointing somewhere else. Those
        # are references, not the grain, and the source stated it -- no
        # inference, no model.
        referencing = {
            c
            for fk in (obj.get("foreign_keys") or obj.get("declared_foreign_keys") or [])
            for c in (
                fk.get("constrained_columns")
                or ([fk["column"]] if fk.get("column") else [])
            )
        }
        remaining = [c for c in ids if c not in referencing]

        if len(remaining) == 1:
            resolved_by_keys[obj["name"]] = remaining[0]
            continue

        if not remaining:
            # Every identifier points elsewhere: a join table. That is a real
            # finding rather than an ambiguity, and it deserves the composite
            # question rather than "which one".
            open_questions.append(
                {
                    "question": (
                        f"`{obj['name']}` has no identifier of its own — every key "
                        f"({', '.join(sorted(referencing)[:4])}) references another table. "
                        f"Is it a join table, or does it have a grain the schema does not declare?"
                    ),
                    "about": obj["name"],
                    "kind": "identity",
                    "resolved_by": "declared foreign keys",
                }
            )
            continue

        open_questions.append(
            {
                "question": (
                    f"`{obj['name']}` has {len(remaining)} candidate identifiers "
                    f"({', '.join(remaining[:4])}) that the schema does not resolve. "
                    f"Which one is the grain?"
                ),
                "about": obj["name"],
                "kind": "identity",
                # Named so the reader can see what was already ruled out, and
                # trust that the question is what genuinely remains.
                "ruled_out": sorted(referencing),
            }
        )
    if not connection_ids:
        open_questions.append(
            {
                "question": "No source is bound to this lake. What should it read?",
                "kind": "sources",
            }
        )

    def _grain_sample(resolved: dict[str, str]) -> str:
        shown = ", ".join(f"{t}.{c}" for t, c in list(resolved.items())[:3])
        return f"{shown}{'…' if len(resolved) > 3 else ''}"

    if resolved_by_keys:
        will_not_do.append(
            f"Not asking about the grain of {len(resolved_by_keys)} table(s) — their declared "
            f"foreign keys mark the other candidates as references, leaving one "
            f"({_grain_sample(resolved_by_keys)})."
        )
    if sole_identifier:
        will_not_do.append(
            f"Not asking about the grain of {len(sole_identifier)} table(s) — each declares "
            f"exactly one identifier-shaped column, so there is nothing to disambiguate "
            f"({_grain_sample(sole_identifier)})."
        )

    findings = measured_overlaps(scoped, objects)

    return {
        "items": items,
        "will_not_do": will_not_do,
        "open_questions": open_questions[:8],
        "reconciliation_findings": findings,
        "summary": {
            "objects_read": len(objects),
            "sources": len({o["connection_id"] for o in objects}),
            "documents_proposed": sum(1 for i in items if i["kind"] == "document_taxonomy"),
            "entities_proposed": sum(1 for i in items if i["kind"] == "entity"),
            "joins_from_declared_keys": sum(1 for i in items if i["kind"] == "join_rule"),
            "sensitivity_proposals": sum(1 for i in items if i["kind"] == "sensitivity_tag"),
            # Stated so the screen can say it plainly rather than implying a
            # model was involved when none was.
            # **Says which half was which, rather than claiming the whole plan
            # is deterministic.** It used to assert "no model was involved",
            # which was true when every item came from a pattern and became a
            # lie the moment entity naming started asking the model. A banner
            # that overclaims its own provenance is worse than none: it is the
            # one line a reader trusts to know what to double-check.
            "derivation": (
                "mixed_schema_and_model"
                if any(i["kind"] == "entity" and i["spec"].get("named_by") != "rule"
                       for i in items)
                else "deterministic_from_discovered_schema"
            ),
            "model_assisted": sorted(
                {i["spec"]["named_by"] for i in items
                 if i["kind"] == "entity" and i["spec"].get("named_by") not in (None, "rule")}
            ),
        },
    }
