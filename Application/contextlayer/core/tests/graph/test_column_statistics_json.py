"""Column statistics must survive a `json` column.

PostgreSQL's `json` type has **no equality operator** — it stores the text you
gave it, and two byte-different documents are not comparable. So
`count(DISTINCT json_col)` is not slow or approximate, it is a hard error:

    could not identify an equality operator for type json

`jsonb` has one, so this is easy to miss: every fixture built on `jsonb` passes.

The damage was wider than one column. `profile_statistics` issues **one query per
table** — deliberately, so a reviewer asking "is this field 40% null?" does not
cost a round trip per field — and the whole statement fails together. One `json`
column therefore cost the distinct counts and null rates of EVERY column in that
table. And the `except Exception` around it, correctly reasoning that statistics
are never worth failing a request for, turned that into an empty dict plus a log
line: the screen showed no numbers and gave no reason.

Found by profiling a database that happened to have one, which is not a rare
shape — every AgentCore build table has two.
"""
from __future__ import annotations

import re
from pathlib import Path

SRC = (
    Path(__file__).resolve().parents[2] / "app" / "graph" / "column_match.py"
).read_text(encoding="utf-8")


def _statistics_body() -> str:
    """The body of `profile_statistics`, where the sweep is built."""
    start = SRC.index("def profile_statistics(")
    nxt = SRC.find("\ndef ", start + 1)
    return SRC[start : nxt if nxt != -1 else len(SRC)]


def test_the_distinct_count_is_type_aware() -> None:
    body = _statistics_body()
    assert 'count(DISTINCT {expr})' in body, (
        "the sweep no longer builds its DISTINCT term through a type-aware "
        "expression; a plain count(DISTINCT \"col\") errors on a json column "
        "and takes the whole table's statistics with it"
    )


def test_json_columns_are_cast_before_counting() -> None:
    body = _statistics_body()
    assert re.search(r'types\.get\(n\)\s*==\s*"json"', body), (
        "nothing distinguishes `json` from `jsonb` any more. Only `json` lacks "
        "an equality operator, and only `json` needs the ::text cast."
    )
    assert '::text' in body, "the json branch no longer casts"


def test_jsonb_is_not_cast() -> None:
    """`jsonb` compares natively. Casting it would be a silent behaviour change:
    `{"a":1,"b":2}` and `{"b":2,"a":1}` are ONE jsonb value and TWO texts."""
    body = _statistics_body()
    assert '== "jsonb"' not in body, (
        "jsonb must not be routed through the ::text cast -- key order and "
        "whitespace would start counting as distinct values"
    )


def test_the_failure_is_still_swallowed_not_raised() -> None:
    """Statistics are advisory. The cast fixes the common case; an exotic type
    with no equality operator must still degrade rather than fail a request."""
    body = _statistics_body()
    assert "except Exception" in body and "return {}" in body
