"""Column profiling — the data plane, done properly.

``discover()`` reads a catalogue and returns names and types. That answers
*what columns exist*; it cannot answer any of the questions a data engineer
actually opens a profiler to ask — is this column populated, is it unique, what
does a value look like, what is the spread, is it a key, is it constant, is it
free text pretending to be an enum.

This module answers those, from the rows themselves.

── The shape of the work ────────────────────────────────────────────────────
Latency is the whole design constraint. Every statement against a managed
database costs a round trip — roughly 250ms against Neon — so a profiler that
issues one query per column takes eleven seconds on a twenty-column table and
gets closed before it finishes. Everything here is therefore batched into
**four statements per table, regardless of column count**:

  1. ``aggregates``  every count, extremum, moment and pattern match for every
                     column, as one wide SELECT
  2. ``frequencies`` the top values of every column, as one UNION ALL
  3. ``histograms``  bucketed distributions for the numeric and temporal
                     columns, as one UNION ALL over ``width_bucket``
  4. ``sample``      a page of whole rows

A twenty-column table profiles in about a second.

── What is computed, and why each one earns its round trip ─────────────────
*Completeness* and *uniqueness* are the two figures every data quality
conversation starts from, and together they identify candidate keys without
anybody declaring one. *Constant* and *near-constant* columns are the commonest
finding in a real estate — a column populated once at migration and never
since. *Pattern coverage* on text is what separates "a string column" from "an
email column with 4% junk in it", which is the difference between a usable join
key and a support ticket. *Percentiles rather than mean alone*, because a mean
over a skewed distribution is the number that gets quoted in the wrong meeting.

── Safety ──────────────────────────────────────────────────────────────────
Every identifier is quoted and validated against an allowlist before it reaches
a statement — the column names come from our own discovery catalogue, but a
profiler that trusts its input is one schema-sync away from being an injection
surface. The transaction is read-only and the statement timeout is short: a
profiler is a diagnostic, and a diagnostic that can pin a production database is
worse than no diagnostic.
"""
from __future__ import annotations

import math
import re
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import text as sqltext

# ---------------------------------------------------------------------------
#  Type families
# ---------------------------------------------------------------------------

#: What can be counted, ordered, averaged and bucketed differs by family, and
#: getting it wrong is a SQL error rather than a wrong number — `avg()` over a
#: uuid does not silently return nonsense, it refuses.
NUMERIC = re.compile(
    r"\b(smallint|integer|bigint|int2|int4|int8|serial|decimal|numeric|real|"
    r"double precision|float|money)\b",
    re.I,
)
TEMPORAL = re.compile(r"\b(date|timestamp|timestamptz|time|timetz|interval)\b", re.I)
BOOLEAN = re.compile(r"\b(bool|boolean)\b", re.I)
TEXTUAL = re.compile(r"\b(char|character|varchar|text|citext|name|uuid)\b", re.I)
#: Types no aggregate here is safe over. Profiled for completeness only.
OPAQUE = re.compile(r"\b(json|jsonb|bytea|xml|array|\[\]|point|geometry|tsvector)\b", re.I)

IDENT_OK = re.compile(r"^[A-Za-z_][A-Za-z0-9_$]*$")


def family_of(sql_type: str | None) -> str:
    t = (sql_type or "").lower()
    if OPAQUE.search(t):
        return "opaque"
    if BOOLEAN.search(t):
        return "boolean"
    if NUMERIC.search(t):
        return "numeric"
    if TEMPORAL.search(t):
        return "temporal"
    if TEXTUAL.search(t):
        return "text"
    return "other"


def _ident(name: str) -> str:
    """Quote an identifier, refusing anything that is not one.

    The names arrive from our own catalogue, so this should never fire — which
    is exactly why it is here. A profiler is the one surface that concatenates
    schema-derived strings into SQL, and "it comes from our own table" stops
    being true the first time somebody points discovery at a source that lets
    users name their own columns.
    """
    if not IDENT_OK.match(name or ""):
        raise ValueError(f"Refusing to profile an identifier that is not a plain name: {name!r}")
    return f'"{name}"'


# ---------------------------------------------------------------------------
#  Pattern probes — cheap, and the difference between "text" and "an email"
# ---------------------------------------------------------------------------

#: Regexes are POSIX, evaluated by the source. Each is deliberately loose: the
#: figure that matters is "what share of this column looks like X", and a strict
#: RFC-5322 pattern would report 0% on a column of perfectly usable addresses.
PATTERNS: list[tuple[str, str]] = [
    ("email", r"^[^@\s]+@[^@\s]+\.[A-Za-z]{2,}$"),
    ("uuid", r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$"),
    ("url", r"^https?://"),
    ("numeric_string", r"^-?[0-9]+(\.[0-9]+)?$"),
    ("iso_date", r"^[0-9]{4}-[0-9]{2}-[0-9]{2}"),
    ("phone_like", r"^[+]?[0-9][0-9 ()-]{6,}$"),
    ("code_like", r"^[A-Z0-9][A-Z0-9_-]{1,}$"),
]


# ---------------------------------------------------------------------------
#  The profiler
# ---------------------------------------------------------------------------


def profile_table(
    engine,
    *,
    schema: str | None,
    table: str,
    columns: list[dict[str, Any]],
    sample_rows: int = 20,
    top_k: int = 8,
    histogram_bins: int = 12,
) -> dict[str, Any]:
    """Profile one table. Four statements, whatever the column count."""
    qtable = f"{_ident(schema)}.{_ident(table)}" if schema else _ident(table)

    cols = [
        {"name": c["name"], "type": c.get("type"), "family": family_of(c.get("type"))}
        for c in columns
        if IDENT_OK.match(c.get("name") or "")
    ]
    if not cols:
        return {"error": "No profilable column on this object."}

    with engine.connect() as conn:
        conn.execute(sqltext("SET TRANSACTION READ ONLY"))
        conn.execute(sqltext("SET LOCAL statement_timeout = '45s'"))

        agg = _aggregates(conn, qtable, cols)
        rows = int(agg.get("__rows") or 0)
        freqs = _frequencies(conn, qtable, cols, top_k=top_k) if rows else {}
        hists = _histograms(conn, qtable, cols, agg, bins=histogram_bins) if rows else {}
        sample = _sample(conn, qtable, cols, limit=sample_rows) if rows else []

    profiled = [
        _assemble(i, c, agg, rows, freqs.get(c["name"], []), hists.get(c["name"]))
        for i, c in enumerate(cols)
    ]

    return {
        "table": table,
        "schema": schema,
        "row_count": rows,
        "column_count": len(cols),
        "columns": profiled,
        "sample_rows": sample,
        "quality": _table_quality(profiled, rows),
    }


# ------------------------------------------------------------------ pass 1 --


def _aggregates(conn, qtable: str, cols: list[dict[str, Any]]) -> dict[str, Any]:
    """One wide SELECT: every scalar figure for every column."""
    parts: list[str] = ["count(*) AS __rows"]

    for i, c in enumerate(cols):
        q = _ident(c["name"])
        fam = c["family"]
        parts.append(f"count({q}) AS c{i}_nonnull")

        if fam != "opaque":
            parts.append(f"count(DISTINCT {q}) AS c{i}_distinct")

        if fam in ("numeric", "temporal"):
            parts.append(f"min({q})::text AS c{i}_min")
            parts.append(f"max({q})::text AS c{i}_max")
        if fam == "numeric":
            parts.append(f"avg({q}::double precision) AS c{i}_avg")
            parts.append(f"stddev_samp({q}::double precision) AS c{i}_std")
            for p, tag in ((0.25, "p25"), (0.5, "p50"), (0.75, "p75")):
                parts.append(
                    f"percentile_cont({p}) WITHIN GROUP (ORDER BY {q}::double precision) "
                    f"AS c{i}_{tag}"
                )
            # Zero and negative shares say more about a measure column than the
            # mean does — a "revenue" column that is 60% zero is a finding.
            parts.append(f"count(*) FILTER (WHERE {q} = 0) AS c{i}_zero")
            parts.append(f"count(*) FILTER (WHERE {q} < 0) AS c{i}_neg")

        if fam == "boolean":
            parts.append(f"count(*) FILTER (WHERE {q}) AS c{i}_true")
            parts.append(f"count(*) FILTER (WHERE NOT {q}) AS c{i}_false")

        if fam == "text":
            parts.append(f"min(length({q}::text)) AS c{i}_minlen")
            parts.append(f"max(length({q}::text)) AS c{i}_maxlen")
            parts.append(f"avg(length({q}::text)) AS c{i}_avglen")
            # Blank is not null and is almost always a defect — a NOT NULL
            # constraint satisfied with an empty string is the commonest way a
            # completeness figure lies.
            parts.append(f"count(*) FILTER (WHERE {q}::text = '') AS c{i}_blank")
            parts.append(
                f"count(*) FILTER (WHERE {q}::text <> btrim({q}::text)) AS c{i}_untrimmed"
            )
            for pi, (_, rx) in enumerate(PATTERNS):
                parts.append(
                    f"count(*) FILTER (WHERE {q}::text ~ '{rx}') AS c{i}_pat{pi}"
                )

    sql = f"SELECT {', '.join(parts)} FROM {qtable}"
    row = conn.execute(sqltext(sql)).mappings().first()
    return dict(row or {})


# ------------------------------------------------------------------ pass 2 --


def _frequencies(conn, qtable: str, cols: list[dict[str, Any]], *, top_k: int) -> dict[str, list]:
    """Top values per column, as one UNION ALL rather than one query each."""
    branches: list[str] = []
    usable = [c for c in cols if c["family"] in ("text", "numeric", "boolean", "temporal", "other")]
    if not usable:
        return {}

    for c in usable:
        q = _ident(c["name"])
        lit = c["name"].replace("'", "''")
        branches.append(
            f"(SELECT '{lit}' AS col, {q}::text AS val, count(*) AS freq "
            f"FROM {qtable} WHERE {q} IS NOT NULL "
            f"GROUP BY {q} ORDER BY count(*) DESC, {q}::text ASC LIMIT {int(top_k)})"
        )

    out: dict[str, list] = {}
    try:
        for r in conn.execute(sqltext(" UNION ALL ".join(branches))).mappings():
            out.setdefault(r["col"], []).append({"value": r["val"], "count": int(r["freq"])})
    except Exception:
        # A single unorderable type must not cost the whole profile. The rest
        # of the run is still worth showing, and the missing block is drawn as
        # absent rather than as zero.
        return {}
    return out


# ------------------------------------------------------------------ pass 3 --


def _histograms(
    conn, qtable: str, cols: list[dict[str, Any]], agg: dict[str, Any], *, bins: int
) -> dict[str, dict]:
    """Equal-width buckets for numeric columns, from the extrema pass 1 found.

    Temporal columns are bucketed by epoch seconds, so a five-year date column
    and a five-second latency column are drawn by the same code.
    """
    branches: list[str] = []
    meta: dict[str, dict] = {}

    for i, c in enumerate(cols):
        if c["family"] not in ("numeric", "temporal"):
            continue
        lo_raw, hi_raw = agg.get(f"c{i}_min"), agg.get(f"c{i}_max")
        lo, hi = _as_float(lo_raw, c["family"]), _as_float(hi_raw, c["family"])
        if lo is None or hi is None or not math.isfinite(lo) or not math.isfinite(hi) or hi <= lo:
            continue

        q = _ident(c["name"])
        expr = (
            f"extract(epoch FROM {q})"
            if c["family"] == "temporal"
            else f"{q}::double precision"
        )
        lit = c["name"].replace("'", "''")
        branches.append(
            f"(SELECT '{lit}' AS col, "
            f"width_bucket({expr}, {lo}, {hi}, {int(bins)}) AS bucket, count(*) AS freq "
            f"FROM {qtable} WHERE {q} IS NOT NULL GROUP BY 2)"
        )
        meta[c["name"]] = {"min": lo, "max": hi, "bins": bins, "family": c["family"],
                           "min_label": str(lo_raw), "max_label": str(hi_raw)}

    if not branches:
        return {}

    counts: dict[str, dict[int, int]] = {}
    try:
        for r in conn.execute(sqltext(" UNION ALL ".join(branches))).mappings():
            counts.setdefault(r["col"], {})[int(r["bucket"] or 0)] = int(r["freq"])
    except Exception:
        return {}

    out: dict[str, dict] = {}
    for name, m in meta.items():
        got = counts.get(name)
        if not got:
            continue
        span = (m["max"] - m["min"]) / m["bins"]
        # `width_bucket` returns bins+1 for the maximum value itself; folding it
        # into the last bucket keeps the count honest instead of orphaning it.
        series = []
        for b in range(1, m["bins"] + 1):
            freq = got.get(b, 0) + (got.get(m["bins"] + 1, 0) if b == m["bins"] else 0)
            series.append(
                {
                    "bucket": b,
                    "from": m["min"] + span * (b - 1),
                    "to": m["min"] + span * b,
                    "count": freq,
                }
            )
        out[name] = {
            "family": m["family"],
            "min_label": m["min_label"],
            "max_label": m["max_label"],
            "buckets": series,
        }
    return out


def _as_float(v: Any, family: str) -> float | None:
    if v is None:
        return None
    if family == "temporal":
        for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d", "%Y-%m-%dT%H:%M:%S"):
            try:
                return datetime.strptime(str(v)[:19], fmt).timestamp()
            except ValueError:
                continue
        return None
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


# ------------------------------------------------------------------ pass 4 --


def _sample(conn, qtable: str, cols: list[dict[str, Any]], *, limit: int) -> list[dict[str, Any]]:
    """A page of whole rows. Values are what make a schema legible."""
    select = ", ".join(f"{_ident(c['name'])}::text AS {_ident(c['name'])}" for c in cols)
    try:
        rows = conn.execute(sqltext(f"SELECT {select} FROM {qtable} LIMIT {int(limit)}")).mappings()
        return [{k: _jsonable(v) for k, v in dict(r).items()} for r in rows]
    except Exception:
        return []


def _jsonable(v: Any) -> Any:
    if isinstance(v, (datetime, date)):
        return v.isoformat()
    if isinstance(v, Decimal):
        return float(v)
    return v


# --------------------------------------------------------------- assembly --


def _assemble(
    i: int,
    c: dict[str, Any],
    agg: dict[str, Any],
    rows: int,
    freq: list[dict[str, Any]],
    hist: dict[str, Any] | None,
) -> dict[str, Any]:
    g = lambda key: agg.get(f"c{i}_{key}")  # noqa: E731

    nonnull = int(g("nonnull") or 0)
    nulls = max(0, rows - nonnull)
    distinct = g("distinct")
    distinct = int(distinct) if distinct is not None else None

    out: dict[str, Any] = {
        "name": c["name"],
        "type": c["type"],
        "family": c["family"],
        "null_count": nulls,
        "null_fraction": (nulls / rows) if rows else None,
        "completeness": (nonnull / rows) if rows else None,
        "distinct_count": distinct,
        # Cardinality against POPULATED rows, not against the table. A column
        # that is 90% null and perfectly unique in the rest is a usable key
        # with a coverage problem, not a duplicate problem, and dividing by the
        # row count would report it as 10% unique and hide that distinction.
        "distinct_fraction": (distinct / nonnull) if distinct is not None and nonnull else None,
        "top_values": freq,
        "histogram": hist,
    }

    if c["family"] == "numeric":
        out |= {
            "min": _num(g("min")),
            "max": _num(g("max")),
            "mean": _num(g("avg")),
            "stddev": _num(g("std")),
            "p25": _num(g("p25")),
            "p50": _num(g("p50")),
            "p75": _num(g("p75")),
            "zero_count": _int(g("zero")),
            "negative_count": _int(g("neg")),
        }
    elif c["family"] == "temporal":
        out |= {"min": g("min"), "max": g("max")}
    elif c["family"] == "boolean":
        out |= {"true_count": _int(g("true")), "false_count": _int(g("false"))}
    elif c["family"] == "text":
        patterns = {}
        for pi, (label, _) in enumerate(PATTERNS):
            n = _int(g(f"pat{pi}"))
            if n:
                patterns[label] = {"count": n, "fraction": n / nonnull if nonnull else 0.0}
        out |= {
            "min_length": _int(g("minlen")),
            "max_length": _int(g("maxlen")),
            "avg_length": _num(g("avglen")),
            "blank_count": _int(g("blank")),
            "untrimmed_count": _int(g("untrimmed")),
            "patterns": patterns,
            # A column where one pattern covers nearly everything is that kind
            # of column; the residue is the interesting part and is reported.
            "dominant_pattern": _dominant(patterns),
        }

    out["flags"] = _flags(out, rows, nonnull)
    return out


def _num(v: Any) -> float | None:
    """A JSON-safe float, or nothing.

    `Decimal` and `NaN` both survive SQLAlchemy and both break `json.dumps`
    downstream — one by type, one by producing invalid JSON that a browser then
    refuses to parse with an error naming a character position rather than a
    column.
    """
    if v is None:
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


def _int(v: Any) -> int | None:
    if v is None:
        return None
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


def _dominant(patterns: dict[str, Any]) -> dict[str, Any] | None:
    if not patterns:
        return None
    label, best = max(patterns.items(), key=lambda kv: kv[1]["fraction"])
    if best["fraction"] < 0.6:
        return None
    return {"pattern": label, **best}


def _flags(col: dict[str, Any], rows: int, nonnull: int) -> list[dict[str, str]]:
    """The findings. Each is a sentence a steward can act on, not a score."""
    out: list[dict[str, str]] = []
    d = col.get("distinct_count")

    if rows and nonnull == 0:
        # An empty column is empty, full stop. It used to also collect the
        # `sparse` flag below and report "every row is null" and "100% null" as
        # two findings, which reads as two problems and inflates the count the
        # header leads with.
        return [{"kind": "empty", "tone": "danger", "note": "Every row is null — nothing to profile."}]
    if d == 1 and nonnull:
        out.append(
            {"kind": "constant", "tone": "warn",
             "note": "One value in every populated row — carries no information."}
        )
    if d is not None and nonnull and d == nonnull and nonnull == rows and rows > 1:
        out.append(
            {"kind": "unique", "tone": "ok",
             "note": "Unique and complete across every row — a candidate key."}
        )
    elif d is not None and nonnull and d == nonnull and rows > 1:
        out.append(
            {"kind": "unique_where_present", "tone": "ok",
             "note": "Unique wherever it is populated, but not complete."}
        )
    if col.get("null_fraction") is not None and col["null_fraction"] >= 0.5 and rows > 1:
        out.append(
            {"kind": "sparse", "tone": "warn",
             "note": f"{round(col['null_fraction'] * 100)}% null."}
        )
    if col.get("blank_count"):
        out.append(
            {"kind": "blank", "tone": "warn",
             "note": f"{col['blank_count']} row(s) hold an empty string rather than a null."}
        )
    if col.get("untrimmed_count"):
        out.append(
            {"kind": "whitespace", "tone": "warn",
             "note": f"{col['untrimmed_count']} value(s) carry leading or trailing whitespace."}
        )
    if col.get("dominant_pattern") and col["dominant_pattern"]["fraction"] < 1.0:
        p = col["dominant_pattern"]
        stray = nonnull - p["count"]
        out.append(
            {"kind": "pattern_residue", "tone": "warn",
             "note": f"{round(p['fraction'] * 100)}% match {p['pattern']} — {stray} value(s) do not."}
        )
    # A low-cardinality text column is an enum nobody declared, and saying so
    # is how a Glossary Term gets proposed instead of a free-text field.
    if (
        col["family"] == "text"
        and d is not None
        and 1 < d <= 12
        and nonnull >= 20
    ):
        out.append(
            {"kind": "enumerated", "tone": "info",
             "note": f"Only {d} distinct values — this is an enumeration, not free text."}
        )
    return out


def _table_quality(columns: list[dict[str, Any]], rows: int) -> dict[str, Any]:
    """Two measured ratios and the findings behind them — never a letter grade.

    A single "data quality: B+" is unusable: it cannot be acted on, cannot be
    disputed and cannot be reproduced. Completeness and uniqueness are both
    counted, both explainable in one sentence, and both point at the column
    responsible.
    """
    if not columns:
        return {}
    with_c = [c for c in columns if c.get("completeness") is not None]
    completeness = sum(c["completeness"] for c in with_c) / len(with_c) if with_c else None
    keys = [c["name"] for c in columns if any(f["kind"] == "unique" for f in c["flags"])]
    issues = [
        {"column": c["name"], **f}
        for c in columns
        for f in c["flags"]
        if f["tone"] in ("warn", "danger")
    ]
    return {
        "row_count": rows,
        "completeness": completeness,
        "candidate_keys": keys,
        "issue_count": len(issues),
        "issues": issues[:25],
    }
