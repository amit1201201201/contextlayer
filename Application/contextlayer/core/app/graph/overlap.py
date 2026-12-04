"""
Value overlap, counted — the evidence that makes an identity question decidable.

A reconciliation proposal saying *"these two probably describe the same thing"*
is a vibe. A proposal saying *"1,412 of 1,500 CRM email values appear in the HIS
patient table — 94.1%, and here is the query"* is a fact a reviewer can check by
re-running it. That difference is the whole basis of the review: **a person can
check a number and cannot check a hunch.**

Three properties this module exists to hold.

**Counted, never estimated.** Every percentage here comes from a `SELECT` against
the customer's own database. No model is consulted, and there is no code path by
which one could be — the module does not import one.

**Cross-database by design.** The two sides usually live in different databases
with no network route between them, so a single SQL `JOIN` is not available. The
honest answer is two bounded reads and an intersection computed here, with both
statements reported. Pretending a federated join exists would mean either
opening one database to the other or silently sampling.

**Bounded, and it says when it truncated.** An unbounded `SELECT DISTINCT` on a
production table is a denial of service against a customer during a review.
Reads stop at :data:`MAX_VALUES` and the result carries ``truncated``, because a
percentage measured on a truncated read is an estimate wearing a number's
clothes, and a reviewer must be told which one they are looking at.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

#: Per-side read ceiling. High enough that most reference tables are covered
#: whole, low enough that no single review can hurt a production database.
MAX_VALUES = 20_000

#: Below this many values on either side, a percentage is not worth reporting.
#: Two values overlapping one another is 50% and means nothing.
MIN_VALUES = 8

#: Column names that identify a row across systems. Ranked, because when several
#: pair up the strongest identifier should decide the match.
#:
#: This is a list of IDENTIFIER SHAPES, not of business vocabulary — no domain,
#: no industry, no table naming convention. It works the same on a hospital and
#: on a bank, and it is why there is no `_PREFIX = ("hr_", "fin_")` here.
IDENTIFIER_RANK = (
    "email", "mail", "e_mail",
    # Registered identifiers: issued by an authority, unique by construction,
    # and the same string in every system that holds them. The strongest
    # cross-system evidence there is.
    "gstin", "vat", "tin", "duns", "lei", "cin",
    "aadhaar", "ssn", "nric", "national_id", "tax_id", "pan",
    "phone", "mobile", "msisdn", "contact_number",
    "passport", "licence", "license",
    "uuid", "guid", "external_ref", "external_id", "source_id",
    "mrn", "code", "number", "ref", "id",
)

#: Column names that are SURROGATE keys — an auto-increment sequence local to
#: one database.
#:
#: These must never carry a cross-system match. Two sequences overlap by
#: coincidence: `person_id` 1..8 and `payslip_id` 1..24 share seven values and
#: mean nothing by it. Worse, when they DON'T overlap the result is a confident
#: 0%, which reads as "we looked and these tables share nothing" — the strongest
#: possible statement, drawn from the weakest possible evidence.
#:
#: So a pair whose only comparable columns are surrogates is reported
#: **unmeasured**, which is the honest answer: we could not look at anything
#: that would have told us.
_SURROGATE = re.compile(r"^(id|[a-z]+_id|pk|row_?id|seq(uence)?(_id)?)$", re.I)

#: Integer types. A surrogate key is almost always one of these; a natural key
#: that happens to end in `_id` (like `external_id`) usually is not.
_INTEGERISH = re.compile(r"^(int|bigint|smallint|serial|bigserial)", re.I)


def _norm(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", (name or "").lower()).strip("_")


def _rank(column: str) -> int:
    """How strong an identifier this column name looks like. Lower is stronger."""
    n = _norm(column)
    for i, token in enumerate(IDENTIFIER_RANK):
        if n == token or n.endswith("_" + token) or n.startswith(token + "_"):
            return i
    return len(IDENTIFIER_RANK)


def is_surrogate(column: dict) -> bool:
    """Whether this column is a database-local sequence rather than an identifier.

    Name AND type together: `external_id` is a text column carrying somebody
    else's key and is genuinely comparable, while `person_id` is an integer
    sequence that means nothing outside its own database.
    """
    name = _norm(column.get("name", ""))
    declared = str(column.get("type") or column.get("data_type") or "")
    return bool(_SURROGATE.match(name)) and bool(_INTEGERISH.match(declared))


#: Types whose values can be meaningfully intersected. A float overlap is
#: numerology — two tables both containing 0.0 tells you nothing — and a
#: timestamp overlap measures how busy a Tuesday was.
_COMPARABLE = re.compile(
    r"^(char|varchar|text|citext|uuid|int|bigint|smallint|numeric|decimal|bpchar)",
    re.I,
)


@dataclass
class ColumnPair:
    """Two columns that might carry the same identifier."""

    left: str
    right: str
    rank: int
    exact_name_match: bool


@dataclass
class OverlapResult:
    """A measured percentage, and everything needed to re-measure it."""

    pct: float
    matched: int
    left_values: int
    right_values: int
    column_pair: str
    #: Both statements, verbatim. A reviewer who cannot re-run the query is
    #: being asked to trust the platform, which is the opposite of the point.
    sql: str
    truncated: bool = False
    exceptions: list[str] = field(default_factory=list)
    note: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {
            "pct": round(self.pct, 1), "matched": self.matched,
            "left_values": self.left_values, "right_values": self.right_values,
            "column_pair": self.column_pair, "sql": self.sql,
            "truncated": self.truncated, "exceptions": self.exceptions[:10],
            "note": self.note,
        }


def candidate_columns(
    left_columns: list[dict], right_columns: list[dict], *, limit: int = 3
) -> list[ColumnPair]:
    """Column pairs worth measuring, strongest identifier first.

    Pairs on **normalised name plus comparable type**. `patient_email` and
    `email_address` both normalise toward `email`; `created_at` and `updated_at`
    are excluded by type before they can waste a read.
    """
    def usable(col: dict) -> bool:
        # `type` is what discovery emits; `data_type` is what an information_schema
        # row calls it. Reading only one silently rejects EVERY column from the
        # other shape, which does not fail — it reports "no comparable column"
        # and the whole hypothesis comes back unmeasured.
        declared = col.get("type") or col.get("data_type") or ""
        return bool(_COMPARABLE.match(str(declared)))

    # Surrogates are dropped before pairing, not scored low and kept. A weak
    # pair that survives to measurement produces a number, and a number is
    # believed.
    left = [c for c in left_columns if usable(c) and not is_surrogate(c)]
    right = [c for c in right_columns if usable(c) and not is_surrogate(c)]

    pairs: list[ColumnPair] = []
    for lc in left:
        ln, lr = _norm(lc["name"]), _rank(lc["name"])
        if lr == len(IDENTIFIER_RANK):
            continue  # not identifier-shaped; intersecting it measures nothing
        for rc in right:
            rn, rr = _norm(rc["name"]), _rank(rc["name"])
            if rr == len(IDENTIFIER_RANK):
                continue
            # Same identifier FAMILY -- `email` pairs with `email_address`, and
            # never with `phone`, however similar the two column names look.
            if lr != rr:
                continue
            pairs.append(ColumnPair(lc["name"], rc["name"], lr, ln == rn))

    # Exact name match wins within a family, then the stronger identifier.
    pairs.sort(key=lambda p: (p.rank, not p.exact_name_match, p.left, p.right))
    return pairs[:limit]


def _read_values(engine, schema: str, table: str, column: str) -> tuple[set[str], bool, str]:
    """Distinct non-null values of one column, bounded.

    Identifiers are compared case- and whitespace-insensitively, because
    `R.Sharma@example.com` and `r.sharma@example.com ` are the same person in every
    system that ever mattered, and a byte comparison reports 0% overlap between
    two tables that agree completely.
    """
    from sqlalchemy import text as sqltext

    # Identifiers are quoted rather than parameterised: PostgreSQL does not
    # accept a bind parameter in a table or column position. They come from the
    # platform's own discovery output, never from user input, and the quoting
    # doubles any embedded quote so a hostile name cannot break out.
    def q(ident: str) -> str:
        return '"' + str(ident).replace('"', '""') + '"'

    sql = (f'SELECT DISTINCT lower(btrim({q(column)}::text)) AS v '
           f'FROM {q(schema)}.{q(table)} '
           f'WHERE {q(column)} IS NOT NULL AND btrim({q(column)}::text) <> \'\' '
           f'LIMIT {MAX_VALUES + 1}')

    with engine.connect() as c:
        rows = c.execute(sqltext(sql)).scalars().all()

    truncated = len(rows) > MAX_VALUES
    return set(rows[:MAX_VALUES]), truncated, sql


def measure(
    *,
    left_engine,
    right_engine,
    left: dict,
    right: dict,
    pairs: list[ColumnPair] | None = None,
) -> OverlapResult | None:
    """Measure value overlap between two source tables.

    ``left`` and ``right`` are ``{schema, table, columns}``. Returns ``None``
    when nothing measurable pairs up — which is a real answer and is reported as
    *unmeasured*, never as 0%. Zero percent means "we looked and they share
    nothing"; unmeasured means "we could not look". Collapsing the two would let
    an unmeasurable pair read as a refuted one.
    """
    pairs = pairs or candidate_columns(left.get("columns") or [],
                                       right.get("columns") or [])
    if not pairs:
        return None

    best: OverlapResult | None = None
    for pair in pairs:
        try:
            lv, ltrunc, lsql = _read_values(
                left_engine, left["schema"], left["table"], pair.left)
            rv, rtrunc, rsql = _read_values(
                right_engine, right["schema"], right["table"], pair.right)
        except Exception as exc:  # noqa: BLE001
            # A column that cannot be read is a fact about grants, not about the
            # hypothesis. Try the next pair rather than reporting 0%.
            best = best or OverlapResult(
                pct=0.0, matched=0, left_values=0, right_values=0,
                column_pair=f"{pair.left} ~ {pair.right}", sql="",
                note=f"could not read: {str(exc)[:120]}")
            continue

        if len(lv) < MIN_VALUES or len(rv) < MIN_VALUES:
            continue

        matched = len(lv & rv)
        # Denominated on the SMALLER side. A 50-row reference table fully
        # contained in a 50,000-row fact table is 100% contained, and dividing
        # by the larger side would report 0.1% and refute a true match.
        denom = min(len(lv), len(rv))
        pct = matched / denom * 100

        result = OverlapResult(
            pct=pct, matched=matched, left_values=len(lv), right_values=len(rv),
            column_pair=f"{pair.left} ~ {pair.right}",
            sql=f"-- left\n{lsql}\n\n-- right\n{rsql}",
            truncated=ltrunc or rtrunc,
            # Named examples that did NOT match. A reviewer checking a 94%
            # claim wants the 6% -- that is where the real modelling question
            # usually is, and a percentage alone hides it.
            exceptions=sorted(lv - rv)[:10],
        )
        if result.truncated:
            result.note = (f"Read stopped at {MAX_VALUES:,} values per side; this "
                           f"percentage is measured on a sample, not the whole table.")
        if best is None or result.pct > best.pct:
            best = result

    return best
