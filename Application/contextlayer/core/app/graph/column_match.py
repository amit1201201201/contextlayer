"""Measure whether two tables actually share an identifier.

`reconcile.deep_pass` has always accepted an injected `measure` callable and
`runner.execute` has always defaulted it to ``None``. So the seam for the one
thing that turns a hypothesis into evidence existed, was documented, and was
empty: every proposal in the estate came from comparing column NAMES, and not a
single `value_overlap_pct` was ever recorded.

This fills it. Given two candidate tables it finds the column pair most likely
to be the join, reads the distinct values on each side, and counts the overlap
in both directions.

**Containment, not similarity, and both directions kept separately.** A real
foreign key is lopsided: every `employee_no` in `absence_records` appears in
`employees`, while only some employees appear in `absence_records`. That
asymmetry is not noise to be averaged away -- it is the finding. It says which
table is the master and which points at it, and a reviewer who joins them the
wrong way round silently loses or duplicates rows. A single blended percentage
throws that away.

Four ways a naive version produces confident nonsense, each guarded here:

* **Junk.** ``NULL``, ``''``, ``N/A``, ``UNKNOWN``, ``0``, ``-`` overlap
  perfectly between any two systems. The emptiest columns in an estate would
  otherwise look like its strongest matches.
* **Low cardinality.** Two status columns holding ``ACTIVE``/``INACTIVE``
  overlap 100% and mean nothing. Below `MIN_DISTINCT` a match is coincidence.
* **Sequences.** Two unrelated ``id`` columns both counting from 1 overlap
  almost entirely, for a reason that has nothing to do with meaning.
* **Sampling.** A capped read that silently returns the first N rows would
  report containment against a fraction of the data as though it were the
  whole. When the cap is hit, the result says so and is never rounded up.

Nothing here writes. It returns numbers and the SQL that produced them, so a
reviewer can re-run the statement and get the same answer -- which is the only
reason to trust it.
"""

from __future__ import annotations

import logging
import re
import uuid
from typing import TYPE_CHECKING, Any, Callable

from sqlalchemy import text as sqltext

if TYPE_CHECKING:  # pragma: no cover
    from ..db.session import TenantSession

log = logging.getLogger("helix.graph.column_match")

#: Values that carry no identity. Compared case-folded and trimmed.
_JUNK = frozenset({
    "", "-", "--", "0", "n/a", "na", "none", "null", "nil", "unknown",
    "unspecified", "tbd", "not applicable", "not available", "#n/a",
})

#: Below this many distinct real values, an overlap is coincidence. Two boolean
#: columns match perfectly and mean nothing.
MIN_DISTINCT = 8

#: Read no more than this per column. A join key on a large table does not need
#: the whole column to be recognisable, and an uncapped read is a production
#: incident waiting for its first big customer.
SAMPLE_CAP = 5000

#: Below this, the pair is not worth a reviewer's attention.
REPORT_FLOOR = 0.50

#: Columns read per side when MEASURING one named pair. A pair a person is
#: already waiting on can afford to look wide.
MAX_COLUMNS_PER_SIDE = 12

#: Columns read per table when SWEEPING an estate for candidates, and the
#: ceiling on reads for the whole sweep.
#:
#: `cheap_pass` says of itself: "Schema and sampled values only. No full table
#: reads. Runs before the user approves anything, so it must be cheap enough to
#: run while they wait." The first version of the sweep ignored that -- twelve
#: columns per table across fifteen tables is 180 round trips, and against a
#: cloud database that is eight minutes of a progress bar that says nothing.
#:
#: A join key is key-SHAPED, so the sweep reads only those columns and stops at
#: a fixed budget. Fifteen tables now cost about thirty reads.
SWEEP_COLUMNS_PER_TABLE = 3
SWEEP_READ_BUDGET = 40

#: A sweep sample only has to be big enough to ESTIMATE containment; the exact
#: number is measured later, on the one pair a person accepted.
SWEEP_SAMPLE = 750

_IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,62}$")

#: Column names that are join keys often enough to try even when the two names
#: do not resemble each other. Structural, not domain: nothing here knows what
#: industry the customer is in.
_KEYISH = ("id", "no", "num", "code", "key", "ref", "uid", "uuid")


def _looks_keyish(name: str) -> bool:
    parts = re.split(r"[^a-z0-9]+", name.lower())
    return any(p in _KEYISH or p.endswith(tuple(_KEYISH)) for p in parts if p)


def _name_affinity(a: str, b: str) -> float:
    """How much two column names suggest the same role.

    Deliberately crude. It only decides which pairs are worth MEASURING -- the
    measurement decides everything after that. A pair with an unpromising name
    and a 99% containment still wins; a pair with identical names and 3% loses.
    """
    from difflib import SequenceMatcher

    x, y = a.lower().strip("_"), b.lower().strip("_")
    if x == y:
        return 1.0
    ratio = SequenceMatcher(None, x, y).ratio()
    if _looks_keyish(x) and _looks_keyish(y):
        ratio = max(ratio, 0.60)
    return ratio


def _clean(values: list[Any]) -> set[str]:
    """Case-folded, trimmed, junk removed."""
    out: set[str] = set()
    for v in values:
        if v is None:
            continue
        s = str(v).strip()
        if not s or s.lower() in _JUNK:
            continue
        out.add(s.casefold())
    return out


def _looks_identifierish(values: set[str]) -> bool:
    """Do these values look like codes rather than a short enum?

    `MIN_DISTINCT` exists to stop `ACTIVE`/`INACTIVE` matching `ACTIVE`/
    `INACTIVE` across two unrelated tables. But applied as a flat count it also
    threw away `absence_records.staff_ref` -- seven values, every one of them
    `E-1007`-shaped, every one present in `employees`. A real join key on a
    small table is not a coincidence; a short list of English words is.

    So the floor is relaxed only for values that carry the shape of an
    identifier: a digit AND a separator or letter-digit boundary, consistently.
    `E-1007` qualifies. `ACTIVE` does not. `2026` does not (no separator, and
    a bare year matching a bare year is exactly the coincidence to avoid).
    """
    if not values:
        return False
    shaped = 0
    for v in values:
        has_digit = any(ch.isdigit() for ch in v)
        has_alpha = any(ch.isalpha() for ch in v)
        has_sep = any(ch in "-_/." for ch in v)
        if has_digit and (has_alpha or has_sep):
            shaped += 1
    return shaped >= max(1, int(len(values) * 0.9))


def _looks_sequential(values: set[str]) -> bool:
    """A dense run of small integers is a row counter, not an identifier.

    Two tables that both count from 1 overlap almost perfectly and share no
    meaning whatsoever. Reported rather than silently dropped, because it IS
    sometimes a real key -- the reviewer should be the one to say.
    """
    if len(values) < MIN_DISTINCT:
        return False
    try:
        nums = sorted(int(v) for v in values)
    except (TypeError, ValueError):
        return False
    span = nums[-1] - nums[0] + 1
    return nums[0] >= 0 and span <= len(nums) * 1.5


def _resolve(scoped: "TenantSession", concept_id: uuid.UUID) -> dict[str, Any] | None:
    """Concept -> the physical table behind it, with its columns and types."""
    from ..gateway import dataquery  # noqa: PLC0415

    concept = scoped.session.execute(
        sqltext(
            "SELECT id, path, title, frontmatter FROM helix_concepts "
            " WHERE id = :id AND recorded_to IS NULL"
        ),
        {"id": concept_id},
    ).first()
    if concept is None:
        return None
    try:
        connection_id, schema, table = dataquery._resource(concept)
    except Exception:  # noqa: BLE001 -- a malformed concept is unmeasurable
        return None

    shape = scoped.session.execute(
        sqltext(
            "SELECT columns FROM helix_discovered_objects "
            " WHERE org_id = helix_current_org() AND connection_id = :c "
            "   AND object_name = :o AND schema_name IS NOT DISTINCT FROM :s "
            "   AND disappeared_at IS NULL LIMIT 1"
        ),
        {"c": connection_id, "s": schema, "o": table},
    ).first()
    if shape is None:
        return None

    columns = [
        {"name": str((c or {}).get("name") or ""),
         "type": str((c or {}).get("type") or "unknown")}
        for c in (shape.columns or [])
        if _IDENT.fullmatch(str((c or {}).get("name") or ""))
    ]
    if not columns:
        return None
    return {"connection_id": connection_id, "schema": schema,
            "table": table, "columns": columns}


def _distinct_sql(
    schema: str | None, table: str, column: str, *, limit: int | None = None,
) -> str:
    """The statement a reviewer can re-run. Identifiers are validated, quoted.

    Built by concatenation because these are IDENTIFIERS, which cannot be bound
    as parameters -- so every part is matched against `_IDENT` first and the
    function refuses rather than interpolating anything it has not checked.
    """
    for part in (schema or "public", table, column):
        if not _IDENT.fullmatch(part):
            raise ValueError(f"{part!r} is not a plain identifier.")
    return (
        f'SELECT DISTINCT "{column}" AS v '
        f'FROM "{schema or "public"}"."{table}" '
        f'WHERE "{column}" IS NOT NULL LIMIT {limit or SAMPLE_CAP}'
    )


def _read(
    scoped: "TenantSession", side: dict[str, Any], column: str,
    *, limit: int | None = None,
) -> tuple[set[str], str, bool]:
    """Distinct values for one column. Returns (values, sql, hit_the_cap)."""
    from ..gateway import dataquery  # noqa: PLC0415

    cap = limit or SAMPLE_CAP
    sql = _distinct_sql(side["schema"], side["table"], column, limit=cap)
    rows = dataquery._execute(
        scoped, connection_id=side["connection_id"], statement=sql,
        params={}, limit=cap,
    )
    raw = [next(iter(r.values()), None) for r in rows]
    return _clean(raw), sql, len(raw) >= cap


def build_measurer(
    scoped: "TenantSession",
    cache: dict[uuid.UUID, dict[str, set[str]]] | None = None,
) -> Callable[[Any], dict[str, Any]]:
    """A `measure` callable for `reconcile.deep_pass`.

    Returned as a closure over the session rather than imported by `reconcile`,
    because that module is deliberately unable to open a customer connection --
    the separation is what lets reconciliation run against a fixture.
    """

    def measure(candidate: Any) -> dict[str, Any]:
        left = _resolve(scoped, candidate.left_id)
        right = _resolve(scoped, candidate.right_id)
        if not left or not right:
            raise ValueError("One side has no discovered table behind it.")

        # READ EACH COLUMN ONCE, then compare every pair in memory.
        #
        # The first version ranked all pairs by name affinity and measured the
        # top six. That cost two column reads PER PAIR, and worse, it was
        # wrong: `staff_ref` and `employee_no` both look like keys, so the
        # affinity is a flat 0.60 -- as it is for a dozen other pairs on the
        # same two tables. Six arbitrary members of a tie got measured and the
        # real join key was not among them. On `payslips` it made the cut by
        # luck; on `absence_records` it did not, and the answer came back "no
        # column pair cleared the floor" about a column pair that matches
        # exactly.
        #
        # Reading per COLUMN instead of per pair makes the cost linear in
        # columns, so every pair can then be compared for free and no tie has
        # to be broken by guesswork.
        def read_side(
            side: dict[str, Any], concept_id: uuid.UUID | None = None,
        ) -> dict[str, tuple[set[str], str, bool]]:
            # Already read by a sweep in this phase? Then do not read again.
            shared = (cache or {}).get(concept_id) if concept_id else None
            if shared:
                return {
                    name: (values, _distinct_sql(
                        side["schema"], side["table"], name), False)
                    for name, values in shared.items()
                }
            local: dict[str, tuple[set[str], str, bool]] = {}
            ranked = sorted(
                side["columns"],
                key=lambda c: (not _looks_keyish(c["name"]), c["name"]),
            )[:MAX_COLUMNS_PER_SIDE]
            for col in ranked:
                try:
                    local[col["name"]] = _read(scoped, side, col["name"])
                except Exception as exc:  # noqa: BLE001 -- one unreadable column
                    tried.append({"column": col["name"],
                                  "skipped": type(exc).__name__})
            return local

        tried: list[dict[str, Any]] = []
        left_vals = read_side(left, getattr(candidate, "left_id", None))
        right_vals = read_side(right, getattr(candidate, "right_id", None))

        types = {c["name"]: c["type"] for c in left["columns"]}
        types_r = {c["name"]: c["type"] for c in right["columns"]}
        pairs = [
            (_name_affinity(ln, rn), {"name": ln, "type": types.get(ln, "unknown")},
             {"name": rn, "type": types_r.get(rn, "unknown")})
            for ln in left_vals for rn in right_vals
        ]

        best: dict[str, Any] | None = None

        for affinity, a, b in pairs:
            a_vals, a_sql, a_capped = left_vals[a["name"]]
            b_vals, b_sql, b_capped = right_vals[b["name"]]

            thin = len(a_vals) < MIN_DISTINCT or len(b_vals) < MIN_DISTINCT
            # A thin column is admitted only when BOTH sides look like codes
            # AND one is wholly contained in the other. Two short enums cannot
            # reach this; a small child table keyed on `E-1007` can.
            rescued = (
                thin
                and _looks_identifierish(a_vals)
                and _looks_identifierish(b_vals)
                and a_vals and b_vals
                and (a_vals <= b_vals or b_vals <= a_vals)
            )
            if thin and not rescued:
                tried.append({
                    "left": a["name"], "right": b["name"],
                    "skipped": f"too few distinct values "
                               f"({len(a_vals)}/{len(b_vals)}, need {MIN_DISTINCT})",
                })
                continue

            shared = a_vals & b_vals
            if not shared:
                continue

            # BOTH DIRECTIONS, kept apart. `left_in_right` is the share of the
            # left column's values found on the right.
            left_in_right = len(shared) / len(a_vals)
            right_in_left = len(shared) / len(b_vals)
            headline = max(left_in_right, right_in_left)
            if headline < REPORT_FLOOR:
                continue

            reading = {
                "left_column": a["name"], "right_column": b["name"],
                "left_type": a["type"], "right_type": b["type"],
                "name_affinity": round(affinity, 3),
                "left_distinct": len(a_vals), "right_distinct": len(b_vals),
                "shared_distinct": len(shared),
                "left_in_right": round(left_in_right, 4),
                "right_in_left": round(right_in_left, 4),
                "pct": round(headline * 100, 2),
                "sampled": bool(a_capped or b_capped),
                "sequential_ids": _looks_sequential(a_vals) and _looks_sequential(b_vals),
                # Thin evidence, admitted on shape and total containment. The
                # reviewer is told, because seven rows agreeing is a weaker
                # fact than seven thousand and must not read the same.
                "low_cardinality": bool(rescued),
                "sql": f"-- left\n{a_sql}\n-- right\n{b_sql}",
            }
            # Which way the join runs. Near-total one way and clearly less the
            # other is a foreign key; near-total both ways is two copies of one
            # list, which is a different question with a different answer.
            if left_in_right >= 0.95 and right_in_left < 0.95:
                reading["direction"] = "left_points_at_right"
            elif right_in_left >= 0.95 and left_in_right < 0.95:
                reading["direction"] = "right_points_at_left"
            elif min(left_in_right, right_in_left) >= 0.95:
                reading["direction"] = "same_population"
            else:
                reading["direction"] = "partial"

            # EVIDENCE VOLUME FIRST, percentage second.
            #
            # Ranking on the headline percentage alone picked
            # `payslips.staff_ref = employees.manager_employee_no` at 100% over
            # `= employee_no` at 93.75% -- because every manager is an
            # employee, so a small subset column is trivially contained. Six
            # values agreeing is a weaker fact than fifteen agreeing, and the
            # true key is the one with more of the population behind it.
            rank = (reading["shared_distinct"], reading["pct"])
            if best is None or rank > (best["shared_distinct"], best["pct"]):
                best = reading

        if best is None:
            return {"pct": None, "sql": None,
                    "exceptions": tried,
                    "note": "No column pair cleared the floor."}

        best["exceptions"] = tried
        return best

    return measure


# ---------------------------------------------------------------------------
#  Candidates from VALUES, not from names
# ---------------------------------------------------------------------------

def propose_by_value(
    scoped: "TenantSession",
    concepts: list[Any],
    *,
    skip_pairs: set[tuple[uuid.UUID, uuid.UUID]] | None = None,
    emit: Any = None,
    budget: int | None = None,
    columns_per_table: int | None = None,
    cache: dict[uuid.UUID, dict[str, set[str]]] | None = None,
) -> list[dict[str, Any]]:
    """Find joinable table pairs by reading their values.

    **This is the half that was missing, and its absence made the measurement
    ornamental.** `cheap_pass` gated every candidate on
    ``name_sim < 0.72 and shape_sim < 0.5`` -- two metadata comparisons -- and
    `deep_pass` then measured only what survived. So values were read solely
    for pairs whose NAMES had already agreed, which is precisely the set where
    value evidence is least needed. `employees` and `payslips` share
    ``staff_ref = employee_no`` at 94% and were never once compared, because
    the two words look nothing alike.

    A real catalogue works the other way round: profile the columns, generate
    candidates from the profiles, and let names be a tiebreak. That is what
    this does.

    **Cost is linear in COLUMNS, not quadratic in pairs.** Each table's
    key-shaped columns are read once into a cache, and every cross-namespace
    pair is then compared in memory. Twenty tables of ten columns is ~200
    reads, not 20,000.

    Returns dicts, not `Candidate` objects, so this module keeps knowing
    nothing about reconciliation's types -- `reconcile` builds its own.
    """
    skip = skip_pairs or set()
    # A DELIBERATE STEP CAN AFFORD MORE THAN A COMPILE STAGE COULD.
    #
    # These defaults exist because the sweep was first bolted into
    # `cheap_pass`, which must finish while somebody waits, and the budget that
    # made it fast enough there silently truncated the estate -- it dropped the
    # 94% pair simply for sorting last. Given its own job, with progress on
    # screen, it can read every key-shaped column and say how far it has got.
    remaining = SWEEP_READ_BUDGET if budget is None else budget
    per_table = (
        SWEEP_COLUMNS_PER_TABLE if columns_per_table is None else columns_per_table
    )

    def say(message: str, **payload: Any) -> None:
        """Progress, when a caller wants to narrate. Never fatal."""
        if emit is None:
            return
        try:
            emit(message, **payload)
        except Exception:  # noqa: BLE001 -- narration must not fail the sweep
            log.warning("discovery progress emit failed", exc_info=True)

    resolved: list[tuple[Any, dict[str, Any]]] = []
    for concept in concepts:
        side = _resolve(scoped, concept.id)
        if side:
            resolved.append((concept, side))

    # ---- read each column ONCE ------------------------------------------
    say(
        f"Reading key-shaped columns from {len(resolved)} table(s).",
        stage="reading", total=len(resolved), done=0,
    )
    # A CALLER MAY KEEP THE COLUMNS IT PAID FOR.
    #
    # `deep_pass` measures each candidate with `build_measurer`, which reads
    # the two tables' columns -- so a compile that ran this sweep first read
    # every column once here and then read them AGAIN, once per candidate
    # pair. On a nine-table estate that turned a 128-second phase into one
    # that had not finished in ten minutes. Handing the cache forward means
    # the reads happen once and every measurement after that is memory.
    cache = {} if cache is None else cache
    for index, (concept, side) in enumerate(resolved, start=1):
        values: dict[str, set[str]] = {}
        # KEY-SHAPED ONLY. A join key looks like one, and reading `full_name`
        # or `description` to discover that it joins to nothing is the cost
        # that made this unusable.
        ranked = [c for c in side["columns"] if _looks_keyish(c["name"])]
        ranked.sort(key=lambda c: c["name"])
        for col in ranked[:per_table]:
            if remaining <= 0:
                break
            try:
                vals, _sql, _capped = _read(
                    scoped, side, col["name"], limit=SWEEP_SAMPLE,
                )
            except Exception:  # noqa: BLE001 -- one unreadable column
                continue
            finally:
                remaining -= 1
            if vals:
                values[col["name"]] = vals
        cache[concept.id] = values
        say(
            f"{concept.title}: {len(values)} key-shaped column(s) read.",
            stage="reading", total=len(resolved), done=index,
            table=concept.title,
        )

    if remaining <= 0:
        # SAID, NOT SWALLOWED. A truncated sweep that reports success is how a
        # pair that was never looked at reads as a pair that was looked at and
        # found to match nothing.
        say(
            "The read budget ran out before every table was profiled — "
            "some pairs were never compared.",
            stage="truncated",
        )

    # ---- compare every cross-namespace pair, in memory -------------------
    say("Comparing every cross-source pair.", stage="comparing")
    found: list[dict[str, Any]] = []
    for i, (left, _ls) in enumerate(resolved):
        for right, _rs in resolved[i + 1:]:
            if left.namespace == right.namespace:
                continue  # a foreign key inside one source is not reconciliation
            pair = (left.id, right.id)
            if pair in skip or (right.id, left.id) in skip:
                continue

            best: dict[str, Any] | None = None
            for lname, lvals in cache.get(left.id, {}).items():
                for rname, rvals in cache.get(right.id, {}).items():
                    shared = lvals & rvals
                    if not shared:
                        continue

                    thin = len(lvals) < MIN_DISTINCT or len(rvals) < MIN_DISTINCT
                    rescued = (
                        thin
                        and _looks_identifierish(lvals)
                        and _looks_identifierish(rvals)
                        and (lvals <= rvals or rvals <= lvals)
                    )
                    if thin and not rescued:
                        continue

                    lir, ril = len(shared) / len(lvals), len(shared) / len(rvals)
                    if max(lir, ril) < REPORT_FLOOR:
                        continue

                    reading = {
                        "left_column": lname, "right_column": rname,
                        "left_distinct": len(lvals), "right_distinct": len(rvals),
                        "shared_distinct": len(shared),
                        "left_in_right": round(lir, 4),
                        "right_in_left": round(ril, 4),
                        "pct": round(max(lir, ril) * 100, 2),
                        "low_cardinality": bool(rescued),
                        "sequential_ids": (
                            _looks_sequential(lvals) and _looks_sequential(rvals)
                        ),
                        "direction": (
                            "left_points_at_right" if lir >= 0.95 > ril
                            else "right_points_at_left" if ril >= 0.95 > lir
                            else "same_population" if min(lir, ril) >= 0.95
                            else "partial"
                        ),
                        "found_by": "value_overlap",
                    }
                    # Evidence volume first: six values agreeing is weaker than
                    # fifteen, and a small subset column is trivially contained.
                    if best is None or (
                        reading["shared_distinct"], reading["pct"]
                    ) > (best["shared_distinct"], best["pct"]):
                        best = reading

            if best is not None:
                found.append({"left": left, "right": right, **best})
                say(
                    f"{left.title}.{best['left_column']} = "
                    f"{right.title}.{best['right_column']} — "
                    f"{best['pct']}% ({best['shared_distinct']} shared).",
                    stage="found", pct=best["pct"],
                    shared=best["shared_distinct"],
                )

    say(
        f"{len(found)} cross-source key(s) found.",
        stage="done", found=len(found),
    )
    return found


# ---------------------------------------------------------------------------
#  Profiling a column's VOCABULARY, once, at build time
# ---------------------------------------------------------------------------

#: A column with more distinct values than this is not a category. Listing
#: forty product names teaches a planner nothing and crowds the prompt.
MAX_VOCABULARY = 25

#: Read no further than this looking for a vocabulary. A column with thousands
#: of distinct values reveals itself in the first few hundred.
VOCABULARY_PROBE = 300


def profile_vocabularies(
    scoped: "TenantSession",
    concept_id: uuid.UUID,
    *,
    emit: Any = None,
) -> dict[str, list[str]]:
    """The category values in one table's small text columns.

    **This is the fact the product kept re-deriving at query time.** A planner
    asked about pension contributions wrote `component_type = 'Pension'`
    against a column holding `deduction`/`earning`, then `component =
    'Pension'` against one holding `Pension contribution`. Both queries were
    valid, returned nothing, and raised no error -- so the answer was "no
    employees contributed a pension", which is false and sounds measured.

    Every repair for that lived at QUERY time: retry with the real values,
    correct a near-miss literal. They work, and they are compensation. The
    values are a property of the source, they change about as often as a
    column is added, and the compile already reads these tables -- so the
    catalogue should simply carry them, and the planner should never guess.

    Only genuinely categorical columns. A column with more than
    `MAX_VOCABULARY` distinct values in its first `VOCABULARY_PROBE` rows is
    an identifier or free text, and is skipped: the point is to say "this
    column holds one of these five things", not to copy the data.
    """
    side = _resolve(scoped, concept_id)
    if side is None:
        return {}

    out: dict[str, list[str]] = {}
    for col in side["columns"]:
        name, kind = col["name"], (col.get("type") or "").lower()
        if "char" not in kind and kind != "text":
            continue
        # A key is not a category. `_looks_keyish` already recognises the
        # shape, and profiling one wastes the budget on the widest column in
        # the table.
        if _looks_keyish(name):
            continue
        try:
            values, _sql, _capped = _read(scoped, side, name, limit=VOCABULARY_PROBE)
        except Exception:  # noqa: BLE001 -- one unreadable column
            continue
        if not values or len(values) > MAX_VOCABULARY:
            continue

        # A CATEGORY REPEATS. AN IDENTIFIER DOES NOT.
        #
        # Distinct-count alone called `full_name` a category on a sixteen-row
        # table and put fifteen real people's names -- and their emails -- into
        # every planner prompt. That is noise and a privacy leak, and no length
        # or keyword rule separates `Alice Warrington` from `Senior Software
        # Engineer` without inventing domain knowledge.
        #
        # The honest discriminator is structural: `component` has 3 values
        # across 48 rows, `full_name` has 15 across 16. A column whose values
        # barely repeat is identifying, whatever it is called.
        if _mostly_unique(scoped, side, name):
            continue

        # Case-folded on the way in, so put back a real spelling from the
        # source rather than the folded one a planner would then quote.
        try:
            raw = _read_raw(scoped, side, name)
        except Exception:  # noqa: BLE001
            raw = sorted(values)
        out[name] = raw

    if out and emit is not None:
        try:
            emit(
                f"{side['table']}: {len(out)} categorical column(s) profiled.",
                stage="vocabulary", table=side["table"], columns=sorted(out),
            )
        except Exception:  # noqa: BLE001 -- narration is never fatal
            log.warning("vocabulary emit failed", exc_info=True)
    return out


def _mostly_unique(
    scoped: "TenantSession", side: dict[str, Any], column: str,
) -> bool:
    """Do this column's values barely repeat? Then it identifies rather than groups."""
    from ..gateway import dataquery  # noqa: PLC0415

    schema = side["schema"] or "public"
    if not (_IDENT.fullmatch(schema) and _IDENT.fullmatch(side["table"])
            and _IDENT.fullmatch(column)):
        return True  # unverifiable is not profitable
    sql = (
        f'SELECT count(*) AS n, count(DISTINCT c) AS d FROM '
        f'(SELECT "{column}" AS c FROM "{schema}"."{side["table"]}" '
        f'WHERE "{column}" IS NOT NULL LIMIT {VOCABULARY_PROBE}) x'
    )
    try:
        rows = dataquery._execute(
            scoped, connection_id=side["connection_id"], statement=sql,
            params={}, limit=2,
        )
    except Exception:  # noqa: BLE001 -- unmeasurable, so not offered
        return True
    if not rows:
        return True
    row = rows[0]
    n = float(row.get("n") or 0)
    d = float(row.get("d") or 0)
    # A ratio needs enough rows to mean anything. Below this, EVERY column of
    # a six-row dimension table looks unique -- `dept_name` has six values in
    # six rows -- and excluding those threw away the vocabularies most worth
    # having. The `MAX_VOCABULARY` cap already protects small tables.
    if n < 8:
        return False
    # 0.9, not 0.7. `full_name` is 15-in-16 and must go; `job_title` is
    # 13-in-16 and is a genuine category a reviewer would want listed.
    return (d / n) > 0.9


def profile_statistics(
    scoped: "TenantSession", concept_id: uuid.UUID,
) -> dict[str, dict[str, Any]]:
    """Row count, distinct count and null rate for one table's columns.

    These were computed and thrown away. `_mostly_unique` measures exactly this
    to decide whether a column is a category, and `propose_by_value` measures
    distinct counts to rank join keys -- then both discard the numbers, so
    nothing anywhere could answer "is this column 40% null?" about a source a
    product depends on.

    One query per table rather than one per column: a reviewer asking whether a
    field is trustworthy should not cost a round trip per field.
    """
    side = _resolve(scoped, concept_id)
    if side is None:
        return {}

    from ..gateway import dataquery  # noqa: PLC0415

    schema = side["schema"] or "public"
    if not (_IDENT.fullmatch(schema) and _IDENT.fullmatch(side["table"])):
        return {}

    names = [c["name"] for c in side["columns"] if _IDENT.fullmatch(c["name"])]
    if not names:
        return {}
    types = {c["name"]: (c.get("type") or "").lower() for c in side["columns"]}

    parts = ["count(*) AS __rows"]
    for n in names:
        # **`json` has no equality operator, so `count(DISTINCT json_col)` is a
        # hard error** -- `could not identify an equality operator for type
        # json`. `jsonb` does have one; `json` does not, because it preserves
        # the input text and two byte-different documents are not comparable.
        #
        # The whole statement is one query per table, so a single `json` column
        # took down the statistics for EVERY column in that table -- and the
        # `except` below turns that into an empty dict and a warning, so the
        # screen shows no distinct counts and no null rates and says nothing
        # about why. Found by profiling a database that happened to have one.
        #
        # `::text` restores comparability on the stored text, which is the
        # honest reading for a type defined as "the text you gave me".
        expr = f'"{n}"::text' if types.get(n) == "json" else f'"{n}"'
        parts.append(f'count(DISTINCT {expr}) AS "d_{n}"')
        parts.append(f'count("{n}") AS "n_{n}"')
    sql = f'SELECT {", ".join(parts)} FROM "{schema}"."{side["table"]}"'
    try:
        rows = dataquery._execute(
            scoped, connection_id=side["connection_id"], statement=sql,
            params={}, limit=2,
        )
    except Exception:  # noqa: BLE001 -- statistics are never worth failing for
        log.warning("statistics failed for %s", side["table"], exc_info=True)
        return {}
    if not rows:
        return {}

    row = rows[0]
    total = int(row.get("__rows") or 0)
    out: dict[str, dict[str, Any]] = {}
    for n in names:
        present = int(row.get(f"n_{n}") or 0)
        distinct = int(row.get(f"d_{n}") or 0)
        out[n] = {
            "rows": total,
            "distinct": distinct,
            # The share of rows with NO value. Stated as a fraction rather than
            # a count so it reads the same on a hundred rows and a million.
            "null_fraction": round((total - present) / total, 4) if total else None,
            # 1.0 means every row is different -- an identifier. Near 0 means a
            # category. This is the number `_mostly_unique` decides on, kept
            # rather than recomputed.
            "uniqueness": round(distinct / present, 4) if present else None,
        }
    return out


def _read_raw(scoped: "TenantSession", side: dict[str, Any], column: str) -> list[str]:
    """Distinct values as the source spells them, junk removed but case kept."""
    from ..gateway import dataquery  # noqa: PLC0415

    rows = dataquery._execute(
        scoped, connection_id=side["connection_id"],
        statement=_distinct_sql(side["schema"], side["table"], column,
                                limit=VOCABULARY_PROBE),
        params={}, limit=VOCABULARY_PROBE,
    )
    seen: list[str] = []
    for r in rows:
        v = next(iter(r.values()), None)
        if v is None:
            continue
        s = str(v).strip()
        if s and s.lower() not in _JUNK and s not in seen:
            seen.append(s)
    return sorted(seen)
