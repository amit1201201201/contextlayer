"""Resolve a name somebody typed to the row it means.

`resolve_terms` answers *what does "Basic Pay" mean* — a word to a definition.
Nothing answered *which employee is "Ananya"* — a word to a ROW. They are
different problems and the second one had no home, so a half-remembered proper
noun reached the planner and became `full_name = 'Ananya'` against a column
holding `Ananya Pillai`. Valid SQL, zero rows, and an answer that said no such
payslip exists. A false negative reads as a fact; it is the worst thing this
layer can produce, because nothing about it looks uncertain.

**This returns CANDIDATES, never a decision.** Several rows matching is a fact
about the question, not a problem to tidy away by taking the first one — an
amount attached to the wrong person is worse than an unanswered question. The
caller picks, or reports the ambiguity to whoever asked.

NOT `gateway/identity.py`, which is the consumer's OWN identity — service
accounts, tokens and scopes. This resolves identities *inside the data*. The
two are unrelated and sharing a name would put a row-matching helper in the
module that mints credentials.

Governance is `dataquery`'s, reused rather than restated: the same sensitivity
gate, the same row filters, the same field masking, the same ledger entry. A
resolver that could see a row `query_table` refuses would be the cheapest way
past a masking policy.
"""
from __future__ import annotations

import logging
from typing import Any

from sqlalchemy import text as sqltext

from .. import ledger
from ..db.session import TenantSession
from ..graph import api as graph_api
from .dataquery import _columns, _execute, _resource
from .pep import Grant, MaskingPolicy, apply_masking, sql_predicate

log = logging.getLogger(__name__)

#: Rows returned per concept, and concepts searched. Bounded because this runs
#: on a question nobody has answered yet: it must cost a predictable amount
#: whether the term matches one row, all of them, or none.
MAX_CANDIDATES = 10
MAX_CONCEPTS = 12

#: The shortest term worth probing. Two characters match half a table, and a
#: candidate list that long is not a resolution.
MIN_TERM = 3


def _names_first(columns: list[str]) -> list[str]:
    """The columns most likely to hold what a person would say out loud.

    The same ranking `_identity_projection` uses in `hybrid`, for the same
    reason: somebody joining on an id wants a NAME back. Kept as its own
    function rather than imported across modules — `hybrid` ranks to project,
    this ranks to SEARCH, and the two will drift apart the first time either
    needs a column the other does not.
    """
    def rank(col: str) -> tuple[int, str]:
        low = col.lower()
        if any(w in low for w in ("full_name", "display_name")):
            return (0, col)
        if any(w in low for w in ("name", "title", "label")):
            return (1, col)
        if any(w in low for w in ("email", "code", "key", "ref")):
            return (2, col)
        return (3, col)

    return sorted(columns, key=rank)


def _searchable(columns: list[str], types: dict[str, str]) -> list[str]:
    """Text columns worth searching, best first, at most three per table.

    Three, not all of them: a wide table would otherwise cost one query per
    column and return the same row under several headings.
    """
    textual = [
        c for c in _names_first(columns)
        if "char" in (types.get(c) or "") or (types.get(c) or "") == "text"
    ]
    return textual[:3]


def _source_tables(scoped: TenantSession, *, grant: Grant) -> list[Any]:
    """Every Source Table concept this grant's layer exposes.

    `_layer_predicate`, exactly as `dataquery._concept` does it: a consumer
    holding a grant for one product must not resolve names against another
    product's tables in the same lake.
    """
    layer_sql, layer_params = graph_api._layer_predicate(grant.product_id)
    return list(scoped.session.execute(
        sqltext(
            "SELECT DISTINCT ON (c.path) c.id, c.path, c.title, c.sensitivity, "
            "       c.frontmatter "
            "  FROM helix_concepts c "
            "  JOIN helix_node_type_registry nt ON nt.id = c.node_type_id "
            " WHERE c.lake_id = :l AND c.recorded_to IS NULL "
            "   AND c.lifecycle = 'active' AND nt.key = 'Source Table' "
            f"   AND {layer_sql} "
            " ORDER BY c.path, (c.product_id IS NOT NULL) DESC"
        ),
        {"l": grant.lake_id, **layer_params},
    ).all())


def resolve(
    scoped: TenantSession,
    *,
    grant: Grant,
    row_filters: list[dict[str, Any]],
    actor: ledger.Actor,
    term: str,
    concept_path: str | None = None,
    request_id: str | None = None,
) -> dict[str, Any]:
    """Candidate rows whose name contains `term`, under this grant's policy."""
    text = (term or "").strip()
    if len(text) < MIN_TERM:
        return {
            "term": term,
            "candidates": [],
            "note": (
                f"A term shorter than {MIN_TERM} characters is not searched: it "
                f"would match most of a table. Give more of the name."
            ),
        }

    masking = MaskingPolicy(grant.masking_policy)
    concepts = [c for c in _source_tables(scoped, grant=grant) if masking.may_read(c)]
    if concept_path:
        concepts = [c for c in concepts if c.path == concept_path]
    concepts = concepts[:MAX_CONCEPTS]

    # The row filters belong in the statement exactly as they do for a query.
    # `sql_predicate` raises rather than dropping a filter it cannot express,
    # and that is deliberately not caught: a filter that quietly disappears is
    # the failure that discloses everything.
    predicate, filter_params = sql_predicate(row_filters)

    candidates: list[dict[str, Any]] = []
    searched: list[str] = []
    actions: list[Any] = []

    for concept in concepts:
        try:
            connection_id, schema_name, object_name = _resource(concept)
        except Exception:  # noqa: BLE001 -- a malformed concept is not authority
            continue
        known = _columns(
            scoped, connection_id=connection_id,
            schema_name=schema_name, object_name=object_name,
        )
        if not known:
            continue
        declared = (concept.frontmatter or {}).get("column_types") or {}
        types = {c: str(declared.get(c, "text")) for c in known}
        columns = _searchable(known, types)
        if not columns:
            continue
        searched.append(concept.path)

        relation = (
            f'"{schema_name}"."{object_name}"' if schema_name
            else f'"{object_name}"'
        )
        projection = ", ".join('"' + c + '"' for c in _names_first(known)[:6])

        # Every column here came from the discovered list, so quoting is the
        # second control rather than the only one. The TERM is a bind
        # parameter: it is the one value in this statement that came from
        # outside, and it never reaches the SQL as text.
        #
        # LOWER(...) LIKE LOWER(...) rather than ILIKE, so the same resolution
        # works on the sources that are not PostgreSQL.
        for column in columns:
            statement = (
                f'SELECT DISTINCT {projection} FROM {relation} '
                f'WHERE LOWER("{column}") LIKE LOWER(:__term)'
            )
            if predicate:
                statement += f" AND {predicate}"
            try:
                rows = _execute(
                    scoped, connection_id=connection_id, statement=statement,
                    params={"__term": f"%{text}%", **filter_params},
                    limit=MAX_CANDIDATES,
                )
            except Exception as exc:  # noqa: BLE001 -- one table is not the answer
                log.info("entity probe failed on %s.%s: %s",
                         concept.path, column, type(exc).__name__)
                continue
            for row in rows:
                candidates.append({
                    "concept_path": concept.path,
                    "table": (f"{schema_name}.{object_name}" if schema_name
                              else object_name),
                    "matched_column": column,
                    "row": apply_masking(
                        row, grant.masking_policy or {}, actions=actions),
                })
            if rows:
                # One matching column per table is enough to identify the row.
                # Searching the rest returns the same person under `email` too.
                break
        if len(candidates) >= MAX_CANDIDATES:
            break

    ledger.write(
        scoped,
        event_type="gateway.entity_resolved",
        actor=actor,
        subject_kind="product",
        subject_id=grant.product_id,
        lake_id=grant.lake_id,
        product_version_id=grant.product_version_id,
        payload={
            "mode": "entity_resolution",
            "grant_id": str(grant.id),
            "searched": searched,
            "candidates": len(candidates),
            # The TERM is ledgered; the matched values are not. What somebody
            # searched for is the auditable act. What came back is data, and
            # `gateway.queried` already covers reading it.
            "term": text,
        },
        correlation_id=request_id,
    )

    if not candidates:
        return {
            "term": text,
            "candidates": [],
            "searched": searched,
            "note": (
                "No row in this product has a name containing that. This is NOT "
                "evidence the thing does not exist -- it may be spelled "
                "differently, or live in a table this product does not expose. "
                "Say so rather than reporting an absence."
            ),
        }

    return {
        "term": text,
        "candidates": candidates[:MAX_CANDIDATES],
        "searched": searched,
        "note": (
            "CANDIDATES, not a decision. Where more than one row is returned "
            "the name is ambiguous: say so and let the person choose. Do not "
            "pick one and answer as though it were certain."
            if len(candidates) > 1 else
            "One candidate. Use its identifier in the question you ask next, "
            "rather than the partial name."
        ),
    }
