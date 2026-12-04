"""What a schema means — the half of a context layer a catalogue cannot supply.

Discovery gives names, types and declared keys. That is exact, free, and almost
useless on its own: it cannot say that `cust_mstr` holds Customers, that a table
is one row per order LINE rather than per order, that `status='X'` means deleted,
or that two columns join although nobody declared a key. Every one of those is
what an agent needs to use the estate, and every one is judgement.

**Cached against a fingerprint of the structure it describes.** Enrichment is
the only expensive part of building a context graph over a database, and a
nightly rebuild that re-derived the same sentences about the same unchanged
tables would pay for them nightly and produce slightly different prose each time
— a model asked twice answers twice. Unchanged schema means the cached answer
is reused and no model is called at all.

The fingerprint covers names, types and declared keys, and deliberately ignores
row counts and freshness: a table that grew overnight has not changed what it
MEANS, and a hash that moved on volume would re-enrich the estate daily for no
semantic gain.

**Batched by table, and failure-isolated.** One table the model garbles loses
that table's prose and is reported; the other ninety-nine keep theirs, and the
graph is still built. A build that failed wholesale because one table confused a
model would be a context layer nobody could rely on.

**No values are read.** Enrichment reasons over STRUCTURE — names, types, keys,
and the ontology's own descriptions. Sampling actual data is a separate,
policy-gated decision in `graph_context.GroundingPolicy`, because reading rows
is a governance question and describing a schema is not.
"""

from __future__ import annotations

import hashlib
import json
from typing import TYPE_CHECKING, Any, Callable

if TYPE_CHECKING:  # pragma: no cover
    from ..db.session import TenantSession

#: Tables per model call. Small enough that one garbled answer is cheap and that
#: the model keeps every table's detail in view; large enough that a 300-table
#: warehouse is a few dozen calls rather than 300.
TABLES_PER_CALL = 8

#: A ceiling on one enrichment run, so a very large estate cannot spend without
#: bound on its first build. Reported when hit — a partially enriched graph
#: nobody was told about is worse than a smaller one they were.
MAX_CALLS = 120


def fingerprint(catalogue: dict[str, dict[str, Any]]) -> str:
    """A hash of the STRUCTURE, stable across everything that is not meaning.

    Sorted so dictionary order cannot move it, and built from names, types and
    declared keys only. Row counts and timestamps are excluded on purpose: they
    change constantly and change nothing about what the schema means.
    """
    parts: list[str] = []
    for key in sorted(catalogue):
        entry = catalogue[key]
        cols = ",".join(
            f"{name}:{entry['column_types'].get(name) or ''}"
            for name in sorted(entry.get("columns") or [])
        )
        fks = ",".join(
            sorted(
                f"{fk.get('column')}->{fk.get('references_table')}.{fk.get('references_column')}"
                for fk in (entry.get("foreign_keys") or [])
                if isinstance(fk, dict)
            )
        )
        parts.append(f"{key}|{cols}|{fks}")
    return hashlib.sha256("\n".join(parts).encode()).hexdigest()


_PROMPT = """\
You are documenting a data estate so that an analyst or an agent can use it
without opening the tables.

For each TABLE below, state what a catalogue cannot:

- `purpose`: what this table holds, in one sentence of business language.
- `grain`: what ONE ROW is. Be exact — "one row per order line", not "orders".
- `update_pattern`: append-only, mutable, snapshot, or unknown.
- `caveats`: anything that would mislead someone querying it — soft-delete
  flags, status codes with non-obvious meanings, duplicated rows, test data.
  Omit if there is nothing worth warning about.
- `columns`: for the columns that carry meaning, a short business description
  and a role from: identifier, foreign_key, temporal, monetary, quantity,
  status, category, free_text, geo, other.
- `inferred_joins`: joins this table clearly has that are NOT declared as
  foreign keys — matching names and types, obvious conventions. Give your
  confidence as high, medium or low. Omit the field entirely if none.

Say `"unknown"` rather than guessing. A confident wrong sentence about a table
is worse than an admission, because nobody will check it.

{ontology_hint}
Return ONLY this JSON, no prose and no code fence:
{{"tables":{{"sales.orders":{{"purpose":"…","grain":"one row per order",
  "update_pattern":"append-only","caveats":["status='X' means cancelled"],
  "columns":{{"customer_id":{{"description":"…","role":"foreign_key"}}}},
  "inferred_joins":[{{"left":"sales.orders.cust_ref","right":"sales.customers.id",
    "confidence":"medium","why":"name and type match"}}]}}}}}}

TABLES:
{tables}
"""


def _describe(entry: dict[str, Any]) -> str:
    cols = ", ".join(
        f"{name} {entry['column_types'].get(name) or ''}".strip()
        for name in (entry.get("columns") or [])[:80]
    )
    qualified = ".".join(p for p in (entry.get("schema"), entry.get("table")) if p)
    line = f"TABLE {qualified}"
    if entry.get("rows"):
        line += f"  (~{entry['rows']} rows)"
    line += f"\n  columns: {cols}"
    for fk in (entry.get("foreign_keys") or [])[:30]:
        if isinstance(fk, dict):
            line += (
                f"\n  declared FK: {fk.get('column')} -> "
                f"{fk.get('references_table')}.{fk.get('references_column')}"
            )
    return line


def enrich(
    scoped: "TenantSession",
    *,
    catalogue: dict[str, dict[str, Any]],
    ontology: dict[str, Any],
    lake_id=None,
    product_id=None,
    emit: Callable[[dict], None] | None = None,
    job_id=None,
) -> dict[str, Any]:
    """Describe every table in the catalogue. Returns the enrichment document.

    Never raises for a model problem: enrichment makes a graph richer and its
    absence must not stop one being built. A run that could not reach a model
    returns an empty document with the reason on it, and the projection carries
    on with the structure it already has.
    """
    from ..model import usage
    from .induct import ModelUnavailable
    from .ontology_engine import passes
    from .graph_ontology import parse_model_json, OntologyError

    say = emit or (lambda _: None)

    # One entry per real table. The index is keyed several ways for lookup, so
    # it is de-duplicated here or a table would be described repeatedly.
    unique: dict[str, dict[str, Any]] = {}
    for entry in catalogue.values():
        qualified = ".".join(p for p in (entry.get("schema"), entry.get("table")) if p)
        unique.setdefault(qualified.lower(), entry)

    if not unique:
        return {"tables": {}, "note": "no structured objects to describe"}

    complete = passes.completer_for(
        scoped, lake_id=lake_id, product_id=product_id, job_id=job_id
    )
    if complete is None:
        return {
            "tables": {},
            "note": (
                "No model is reachable, so the graph carries structure without "
                "the semantics a model supplies. Choose one in the model picker "
                "and rebuild to enrich it."
            ),
        }

    # The agreed vocabulary, so descriptions use the business's own words rather
    # than inventing a parallel set of names for the same things.
    hint = ""
    if ontology.get("entities"):
        names = ", ".join(
            f"{e['key']} ({e.get('label')})" for e in ontology["entities"][:30]
        )
        hint = (
            f"The business vocabulary agreed for this estate is: {names}.\n"
            f"Use these names where a table corresponds to one.\n\n"
        )

    keys = sorted(unique)
    batches = [
        keys[i : i + TABLES_PER_CALL] for i in range(0, len(keys), TABLES_PER_CALL)
    ][:MAX_CALLS]
    truncated = len(keys) > MAX_CALLS * TABLES_PER_CALL

    tables: dict[str, Any] = {}
    failures: list[dict[str, str]] = []

    for i, batch in enumerate(batches, start=1):
        text = "\n\n".join(_describe(unique[k]) for k in batch)
        try:
            answer = complete(_PROMPT.format(ontology_hint=hint, tables=text))
            payload = parse_model_json(answer)
        except (ModelUnavailable, OntologyError) as exc:
            failures.append({"batch": str(i), "why": str(exc)[:200]})
            # The reason travels WITH the event. It was being recorded into
            # `failures` and dropped from the narration, so the screen said
            # "see the log" for a cause that was already in hand.
            say({"phase": "ENRICH", "batch": i, "of": len(batches),
                 "state": "failed", "why": str(exc)[:200]})
            continue

        got = payload.get("tables")
        if isinstance(got, dict):
            for name, body in got.items():
                if isinstance(body, dict):
                    # Keyed on OUR name, not the model's echo of it: a model that
                    # returns `orders` for `sales.orders` would otherwise create a
                    # second entry describing a table nothing is grounded in.
                    match = _match_table(name, unique)
                    if match:
                        tables[match] = body
        say({"phase": "ENRICH", "batch": i, "of": len(batches), "described": len(tables)})

    try:
        usage.flush(scoped, complete, stage="graph.enrich")
    except Exception:  # noqa: BLE001 - accounting must not fail the work
        pass

    model_name = None
    model_name = usage.model_of(complete) or model_name

    return {
        "tables": tables,
        "described": len(tables),
        "of": len(unique),
        "failures": failures,
        "truncated": truncated,
        "model": model_name,
    }


def _match_table(name: str, unique: dict[str, dict[str, Any]]) -> str | None:
    """Resolve the model's name for a table back to ours.

    A model asked about `sales.orders` answers about `sales.orders`, `orders`, or
    `Sales.Orders` depending on the day. All three mean the same table and
    refusing two of them would discard good work.
    """
    key = (name or "").strip().lower()
    if key in unique:
        return key
    tail = key.rsplit(".", 1)[-1]
    for candidate in unique:
        if candidate == tail or candidate.rsplit(".", 1)[-1] == tail:
            return candidate
    return None
