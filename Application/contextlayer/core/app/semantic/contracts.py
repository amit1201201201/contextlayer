"""Reading the column contract NORMALIZE declared, so that something honours it.

`normalize.py` writes `helix_column_normalizations` and stops there — correctly,
because the sources are read-only and the declaration is a *contract* rather
than a rewrite. But a contract with no reader is a comment stored in a table.
The stage ran on every build, wrote a row per column, opened review items for
the columns nobody could settle — and the SQL planner went on seeing
`amount numeric` with no idea that nothing in the estate says which currency it
holds. Measured on this branch: one writer, zero readers, and no mention of the
word `normalization` anywhere in `app/api/` or the frontend.

This module is the reader. It does two things, and deliberately refuses a third.

* **It tells the planner what a column IS** before the query is written —
  canonical form, dimension, and, where money or naive time is involved,
  whether the thing is settled at all. A planner cannot respect a contract it
  was never shown, which is the same lesson `Source.column_types` already
  records: the catalogue held the types all along and handed the model a list
  of bare names.

* **It says, after a query has been validated, when the numbers that query is
  about to produce cannot be trusted.** `SUM(amount)` over a column whose
  currency nobody has named adds two currencies together and returns a number.
  That is worse than an error: an error stops, and a number gets quoted in a
  meeting. The declaration exists precisely to make that visible, so this is
  where it becomes visible.

* It does **not** rewrite anyone's SQL. An automatic `CAST`, an injected
  `GROUP BY currency`, a silent `AT TIME ZONE` — each would be Helix answering
  a question other than the one asked, and the standing rule is that inference
  proposes while a person decides. The advisory travels beside the answer; the
  ambiguity already travels to Atlas as a review item. Neither one edits the
  query.

**Why notes are rationed.** Every column has a declaration, and rendering all of
them onto the planner's catalogue card would add a line of noise per column to
buy nothing: `id bigint dimensionless/decimal` tells the planner strictly less
than `id bigint` already did. Only a declaration that would change what a
correct planner writes earns a note — the same discipline `normalize._open_review`
applies to the review queue, and for the same reason. A card where every line
carries an annotation is a card whose annotations get skipped.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Iterable

from sqlalchemy import text as sqltext

if TYPE_CHECKING:  # pragma: no cover
    from ..db.session import TenantSession

#: Warning codes `normalize.classify` raises that change what correct SQL looks
#: like. Named here rather than matched on `state` alone because `state` says
#: *whether a human is needed* and these say *what the query must not do* — a
#: column can be settled (`declared`) and still carry a per-row currency that
#: makes an ungrouped SUM wrong.
CURRENCY_PER_ROW = "currency_from_sibling"
CURRENCY_UNRESOLVED = "unresolved_currency"
NAIVE_TIMESTAMP = "naive_timestamp"
UNPARSED_VALUES = "unparsed_values"


@dataclass(frozen=True)
class ColumnContract:
    """One column's declared contract, as a consumer needs to see it."""

    column_name: str
    family: str
    dimension: str
    canonical_form: str
    state: str
    source_timezone: str | None = None
    canonical_timezone: str | None = None
    source_currency: str | None = None
    canonical_currency: str | None = None
    currency_evidence: str | None = None
    unparsed_rows: int = 0
    sample_rows: int = 0
    warnings: tuple[dict[str, Any], ...] = field(default_factory=tuple)

    @property
    def codes(self) -> set[str]:
        return {str(w.get("code") or "") for w in self.warnings}

    @property
    def is_money(self) -> bool:
        return self.dimension == "money"

    @property
    def currency_is_unresolved(self) -> bool:
        """Money, and nothing anywhere says which currency."""
        return self.is_money and CURRENCY_UNRESOLVED in self.codes

    @property
    def currency_is_per_row(self) -> bool:
        """Money, with the currency carried in a sibling column per row."""
        return self.is_money and CURRENCY_PER_ROW in self.codes

    @property
    def currency_column(self) -> str | None:
        """The sibling column that carries the currency, when one does."""
        for w in self.warnings:
            if w.get("code") == CURRENCY_PER_ROW:
                col = (w.get("evidence") or {}).get("column")
                return str(col) if col else None
        return None


def for_objects(
    scoped: "TenantSession",
    *,
    lake_id: uuid.UUID,
    product_id: uuid.UUID | None,
    object_ids: Iterable[uuid.UUID],
) -> dict[uuid.UUID, dict[str, ColumnContract]]:
    """Every declaration for these discovered objects, in ONE query.

    Keyed by `object_id` then by column name, because that is how the catalogue
    holds a table: the caller has already resolved concept → discovered object
    and should not have to resolve it again per column.

    **Product-scoped rows win over lake-scoped ones.** `helix_column_normalizations`
    is unique on `(org, connection, object, column, product_id)`, so a column
    can carry a lake-wide declaration *and* one made while building this
    product. The product's own is the more specific answer and `DISTINCT ON`
    picks it; without the ordering, which of the two a query returned would
    depend on physical row order — the same non-determinism `docs/router.py`
    was written to remove from passage selection.
    """
    ids = [i for i in object_ids if i is not None]
    if not ids:
        return {}

    rows = scoped.session.execute(
        sqltext(
            """
            SELECT DISTINCT ON (object_id, column_name)
                   object_id, column_name, family, dimension, canonical_form,
                   state, source_timezone, canonical_timezone, source_currency,
                   canonical_currency, currency_evidence, unparsed_rows,
                   sample_rows, warnings
              FROM helix_column_normalizations
             WHERE org_id = helix_current_org()
               AND lake_id = :lake
               AND object_id = ANY(:ids)
               AND (product_id IS NOT DISTINCT FROM :pid OR product_id IS NULL)
             ORDER BY object_id, column_name, (product_id IS NOT NULL) DESC
            """
        ),
        {"lake": lake_id, "pid": product_id, "ids": ids},
    ).all()

    out: dict[uuid.UUID, dict[str, ColumnContract]] = {}
    for r in rows:
        out.setdefault(r.object_id, {})[r.column_name] = ColumnContract(
            column_name=r.column_name,
            family=r.family or "",
            dimension=r.dimension or "",
            canonical_form=r.canonical_form or "",
            state=r.state or "declared",
            source_timezone=r.source_timezone,
            canonical_timezone=r.canonical_timezone,
            source_currency=r.source_currency,
            canonical_currency=r.canonical_currency,
            currency_evidence=r.currency_evidence,
            unparsed_rows=int(r.unparsed_rows or 0),
            sample_rows=int(r.sample_rows or 0),
            warnings=tuple(r.warnings or ()),
        )
    return out


def planner_note(contract: ColumnContract | None) -> str | None:
    """The one phrase about this column the planner needs, or None.

    None is the common case and is the point. See the module docstring: a note
    is earned by a declaration that changes what correct SQL looks like, not by
    the existence of a declaration.
    """
    if contract is None:
        return None
    codes = contract.codes

    if contract.currency_is_unresolved:
        return ("money, but NO currency is declared anywhere — rows may hold "
                "different currencies, so do not SUM, AVG, MIN or MAX it")
    if contract.currency_is_per_row:
        sibling = contract.currency_column or "the currency column"
        return (f"money, currency carried per row in `{sibling}` — any total "
                f"must GROUP BY {sibling}")
    if contract.is_money and contract.canonical_currency:
        return f"money in {contract.canonical_currency}"

    if NAIVE_TIMESTAMP in codes:
        return ("timestamp with NO declared time zone — its instants cannot be "
                "compared with another source's; do not convert it")

    if UNPARSED_VALUES in codes and contract.sample_rows:
        bad = contract.unparsed_rows
        return (f"{bad} of {contract.sample_rows} sampled value(s) are not "
                f"valid {contract.canonical_form} — the column's contents do "
                f"not fully match its declared type")

    return None


def advisories(
    query: Any,
    column_sources: dict[int, Any],
    contract_for: Any,
) -> list[str]:
    """What is wrong with the numbers this validated query will return.

    Called from inside `validate_sql`, where the column → source resolution has
    *already* been done. Re-parsing the statement here to redo that work would
    be a second reader of the same SQL that could disagree with the first, which
    is the `_normalise_fk` defect — one dataset, two readers, one of them
    silently wrong.

    Advisories, never refusals. A total that mixes currencies is wrong, but the
    person asking may know something the estate does not record, and this system
    answers with a stated caveat rather than a locked door. The refusal that
    *does* exist for this column is the review item NORMALIZE already opened.
    """
    from sqlglot import exp  # noqa: PLC0415

    grouped: set[str] = set()
    group = query.args.get("group")
    if group is not None:
        grouped = {c.name.lower() for c in group.find_all(exp.Column)}

    out: list[str] = []
    seen: set[str] = set()
    for agg in query.find_all(exp.AggFunc):
        # COUNT is the one aggregate a currency cannot corrupt: counting rows
        # of mixed currency returns the number of rows, which is what was asked.
        if isinstance(agg, exp.Count):
            continue
        for column in agg.find_all(exp.Column):
            source = column_sources.get(id(column))
            if source is None:
                continue
            contract = contract_for(source, column.name)
            if contract is None:
                continue

            where = f"{source.table}.{column.name}"
            if contract.currency_is_unresolved and where not in seen:
                seen.add(where)
                out.append(
                    f"`{where}` reads as a monetary column and no currency is "
                    f"declared for it, so this aggregate may be adding "
                    f"different currencies together. The question of which "
                    f"currency it holds is open in Atlas."
                )
            elif contract.currency_is_per_row:
                sibling = (contract.currency_column or "").lower()
                if sibling and sibling not in grouped and where not in seen:
                    seen.add(where)
                    out.append(
                        f"`{where}` carries its currency per row in "
                        f"`{contract.currency_column}`, and this aggregate does "
                        f"not group by it — the result adds different "
                        f"currencies together."
                    )
    return out
