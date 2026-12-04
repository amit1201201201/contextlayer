"""A bound parameter must not be referenced twice in different type contexts.

PostgreSQL infers a parameter's type from where it appears. Use `:x` once in a
column position and again inside a `CASE`, a `COALESCE` or a comparison, and it
deduces two candidate types and refuses the whole statement:

    could not determine data type of parameter $7
    inconsistent types deduced for parameter $7

This has now cost twice. `:level` in the readiness query, and `:cref` in model
registration — where the effect was that **registering a model failed on every
path, for every provider**, and had never once worked. Neither failure was
caught by a unit test, because both statements are only reached by a route that
writes.

Two guards, because either alone is weak:

* a **static scan** that refuses the pattern, so the next occurrence fails at
  review rather than in somebody's browser;
* a **live smoke test** of the specific route that broke, because a scan only
  knows about patterns it was taught.

The fix is always one of: reference the parameter once, cast every occurrence
to the same type, or pass a second parameter. Casting one and not the other
turns *"could not determine"* into *"inconsistent types deduced"*, which looks
like progress and is not.
"""
from __future__ import annotations

import re
from pathlib import Path

APP = Path(__file__).resolve().parents[2] / "app"


def _strip_sql_comments(sql: str) -> str:
    """Drop `--` comments before scanning.

    Necessary because the comments explaining THIS defect quote the offending
    parameter names — a scanner that reads its own documentation as evidence
    reports the fix as the bug.
    """
    return re.sub(r"--.*$", "", sql, flags=re.M)

#: The one shape that is genuinely fatal: `:x IS NULL` / `:x IS NOT NULL`.
#:
#: The rule has to be this narrow, and the first version was not. Most contexts
#: DO give PostgreSQL something to work with — `CASE WHEN :ok THEN` deduces
#: boolean, `COALESCE(:x, col)` deduces the column's type — so flagging every
#: repeated parameter in a CASE reported three working statements as defects.
#: A test that fails on correct code gets suppressed, and then it guards
#: nothing.
#:
#: A null test is different: it constrains the type to *nothing at all*. Pair it
#: with any other use of the same parameter and PostgreSQL has one candidate
#: type from one site and none from the other, which is exactly
#: "could not determine data type of parameter $N".
_NULL_TEST = re.compile(r":(\w+)\s+IS\s+(?:NOT\s+)?NULL", re.I)


def test_no_parameter_is_null_tested_and_also_bound_elsewhere():
    offenders: list[str] = []

    for path in sorted(APP.rglob("*.py")):
        src = path.read_text(encoding="utf-8")
        for block in re.finditer(r'"""(.*?)"""', src, re.S):
            sql = _strip_sql_comments(block.group(1))
            if ":" not in sql or not re.search(r"\b(INSERT|UPDATE|SELECT)\b", sql, re.I):
                continue

            for m in _NULL_TEST.finditer(sql):
                name = m.group(1)
                # An explicit cast at the null test resolves it.
                if re.search(rf"CAST\s*\(\s*:{name}\s+AS\b", sql, re.I):
                    continue
                if len(re.findall(rf":{name}\b", sql)) > 1:
                    offenders.append(
                        f"{path.relative_to(APP.parent)}: ':{name}' is null-tested AND bound "
                        f"elsewhere — {' '.join(sql.split())[:110]}"
                    )

    assert not offenders, (
        "A bound parameter is referenced in two type contexts. PostgreSQL will deduce two "
        "types and refuse the statement at execution — which no import check catches.\n"
        "Fix by referencing it once, or casting EVERY occurrence to the same type.\n  "
        + "\n  ".join(sorted(set(offenders)))
    )


def test_model_registration_statement_binds_cref_once():
    """The specific regression, named.

    The registration row takes both a `credential_ref` and a
    `credential_rotated_at` derived from whether that ref exists. Deriving the
    second from the first *inside the statement* is what broke it; a separate
    boolean keeps the timestamp on server time without the ambiguity.

    The table moved to `platform_model_registry` when the two products' registries
    were unified, and the statement is longer now. The invariant did not move: one
    parameter, one type context, whichever table it writes.
    """
    src = (APP / "api" / "model_routes.py").read_text(encoding="utf-8")
    stmt = _strip_sql_comments(
        src[src.index("INSERT INTO platform_model_registry") :][:2200]
    )

    assert stmt.count(":cref") == 1, (
        "':cref' is bound more than once in the registration INSERT. That is the exact "
        "shape that made model registration fail for every provider."
    )
    assert ":has_cred" in stmt, (
        "The rotation timestamp should be driven by a separate boolean, not by re-reading "
        "the credential parameter."
    )


#: A parameter bound more than once inside ONE `VALUES (...)` list.
#:
#: The existing rule above catches `:x IS NULL` plus a second use. It did not
#: catch the defect that actually shipped: `:model` written into `model_name`
#: AND into `model_id`, two columns with different declared types, no null test
#: anywhere. PostgreSQL deduced `text` from one and `character varying` from the
#: other and refused the statement — "inconsistent types deduced for parameter
#: $4" — so every model registration failed.
#:
#: The narrower rule was written from the shape of the first defect rather than
#: from its cause. The cause is one parameter read in two type contexts, and a
#: VALUES list is where columns supply those types.
_VALUES_LIST = re.compile(r"\bVALUES\s*\((.*?)\)\s*(?:ON\s+CONFLICT|RETURNING|;|$)",
                          re.I | re.S)


def _top_level_items(values_body: str) -> list[str]:
    """Split a VALUES list on the commas that separate COLUMNS.

    Depth-aware: a comma inside `COALESCE(a, b)` or a subquery separates
    arguments, not columns, and splitting on it would make every function call
    look like several assignments.
    """
    items: list[str] = []
    depth = 0
    current: list[str] = []
    for ch in values_body:
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
        if ch == "," and depth == 0:
            items.append("".join(current))
            current = []
        else:
            current.append(ch)
    if current:
        items.append("".join(current))
    return items


def test_no_parameter_is_bound_twice_in_one_values_list():
    offenders: list[str] = []

    for path in sorted(APP.rglob("*.py")):
        src = path.read_text(encoding="utf-8")
        for block in re.finditer(r'"""(.*?)"""', src, re.S):
            sql = _strip_sql_comments(block.group(1))
            if not re.search(r"\bINSERT\s+INTO\b", sql, re.I):
                continue

            for values in _VALUES_LIST.finditer(sql):
                body = values.group(1)
                # ONLY the bare top-level items, which are the column
                # assignments. A parameter inside a subquery or an expression --
                # `WHERE c.org_id = :org` -- takes its type from the column it is
                # compared against, and that is the same type every time. The
                # first version of this rule counted every occurrence and flagged
                # three such uses in `embedding_job.py` alone; a rule that cries
                # wolf on correct code is a rule somebody deletes.
                seen: dict[str, int] = {}
                for item in _top_level_items(body):
                    bare = re.fullmatch(r"\s*:(\w+)\s*", item)
                    if bare:
                        name = bare.group(1)
                        seen[name] = seen.get(name, 0) + 1
                for name, count in seen.items():
                    if count < 2:
                        continue
                    # An explicit cast on EVERY occurrence settles the type, so
                    # repetition is then deliberate and safe.
                    casts = len(re.findall(rf"CAST\s*\(\s*:{name}\s+AS\b", body, re.I))
                    if casts == count:
                        continue
                    offenders.append(
                        f"{path.relative_to(APP.parent)}: ':{name}' appears {count}× in one "
                        f"VALUES list — {' '.join(body.split())[:100]}"
                    )

    assert not offenders, (
        "A parameter is written into two columns of one INSERT. PostgreSQL deduces a type "
        "from each column and refuses the statement when they differ — at execution, which "
        "no import check catches.\n"
        "Fix by binding a second parameter, or by casting EVERY occurrence to one type.\n  "
        + "\n  ".join(sorted(set(offenders)))
    )
