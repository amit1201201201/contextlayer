"""One bound parameter, one column — in the hand-built UPDATE in `update_model`.

`update_model` assembles its SET list from whichever fields the caller sent, so
the statement is different on every request and no fixed test exercises all of
it. That is exactly where this bug lived: binding ONE placeholder to two
columns of different types.

    sets.append("model_name = :model_name")
    sets.append("model_id   = :model_name")   # <- same placeholder

`model_name` is `character varying` and `model_id` is `text`, so PostgreSQL
deduced two types for one placeholder and refused the whole statement:

    AmbiguousParameter: inconsistent types deduced for parameter $3
    DETAIL:  character varying versus text

It surfaced as `internal.unhandled` on the edit dialog, and only when the model
name was among the edited fields — which is why a round-trip that changed rate
limits and `is_active` passed over it.

The rule pinned here is stricter than the failure needs: a placeholder is bound
to AT MOST ONE column. Sharing one between two same-typed columns would work,
but the reader cannot see a column's type from this file, so "never share" is
the rule that can actually be followed. Section 2 checks the real types against
PostgreSQL when a database is available.
"""
from __future__ import annotations

import os
import re
from collections import defaultdict
from pathlib import Path

import pytest

ROUTES = Path(__file__).resolve().parents[1] / "app" / "api" / "model_routes.py"


def _handler() -> str:
    src = ROUTES.read_text(encoding="utf-8")
    start = src.index("def update_model(")
    return src[start : src.index("\n@router.", start)]


def _assignments() -> dict[str, set[str]]:
    """`{parameter: {columns it is assigned to}}`, from the appended SET clauses.

    Only simple `column = :param` assignments are collected. `status = CASE …
    WHEN :active …` is not one — the placeholder is a condition there, not a
    value bound to that column, and PostgreSQL types it from the comparison.
    """
    by_param: dict[str, set[str]] = defaultdict(set)
    for line in re.findall(r'sets\.append\(\s*f?"([^"]+)"', _handler()):
        m = re.fullmatch(r"\s*(\w+)\s*=\s*:(\w+)\s*", line)
        if m:
            by_param[m.group(2)].add(m.group(1))
    return dict(by_param)


def test_no_parameter_is_bound_to_two_columns():
    shared = {p: cols for p, cols in _assignments().items() if len(cols) > 1}
    assert not shared, (
        "a bound parameter is assigned to more than one column, which makes "
        f"PostgreSQL deduce two types for one placeholder: {shared}"
    )


def test_the_pair_that_caused_it_is_still_covered():
    """Guard the guard: if the assignment parser stops seeing these, it passes
    vacuously and the rule protects nothing."""
    found = _assignments()
    assert found.get("model_name") == {"model_name"}, found
    assert found.get("model_id") == {"model_id"}, found
    # ...and the parser is seeing a realistic number of assignments at all.
    assert len(found) >= 8, f"only parsed {len(found)} assignments: {sorted(found)}"


@pytest.mark.skipif(
    not (os.environ.get("HELIX_DATABASE_URL") or os.environ.get("HELIX_MIGRATION_DATABASE_URL")),
    reason="HELIX_DATABASE_URL is not set; this section needs PostgreSQL.",
)
def test_every_column_the_handler_writes_actually_exists():
    """A typo in a hand-built SET clause is a 500 at runtime and nothing sooner."""
    import sqlalchemy as sa  # noqa: PLC0415

    url = os.environ.get("HELIX_DATABASE_URL") or os.environ["HELIX_MIGRATION_DATABASE_URL"]
    eng = sa.create_engine(url, future=True)
    with eng.connect() as con:
        actual = {
            r[0]: r[1]
            for r in con.execute(
                sa.text(
                    "SELECT column_name, data_type FROM information_schema.columns "
                    " WHERE table_name = 'platform_model_registry'"
                )
            )
        }

    written = {c for cols in _assignments().values() for c in cols}
    missing = written - set(actual)
    assert not missing, f"the handler writes columns that do not exist: {missing}"

    # And the stricter statement of the same rule, now with real types: any
    # placeholder shared across columns must find them identically typed.
    for param, cols in _assignments().items():
        types = {actual[c] for c in cols}
        assert len(types) == 1, f":{param} spans columns typed {types}: {cols}"
