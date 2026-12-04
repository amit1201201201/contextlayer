"""The tenant context must be set by a statement that has already finished.

This exists because of a specific mistake worth not repeating. Trying to cut a
round trip on the authentication path, the context and the lookup were folded
into one statement:

    WITH ctx AS MATERIALIZED (SELECT set_config('app.org_id', :org, true))
    SELECT ... FROM helix_auth_sessions s, ctx WHERE s.token_id = :t

It reads as though `MATERIALIZED` forces the setting before the row is read. It
does not. Under FORCE RLS the policy on `helix_auth_sessions` is evaluated
without the setting having taken effect, `helix_current_org()` raises *"tenant
context not set"*, and **every authenticated request fails**.

The failure was total and immediate, which is the good case. The bad case is the
one this test guards: a future refactor that makes the same shortcut somewhere
the policy happens to be permissive, and the ordering bug hides until it does
not.

**The rule: `set_config` completes in its own statement, before anything that
depends on it.** A round trip saved by breaking authentication is not a round
trip saved.
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest
from sqlalchemy import text

APP = Path(__file__).resolve().parents[2] / "app"


def test_set_config_is_never_folded_into_a_dependent_statement():
    """No SQL string may contain `set_config` in a CTE alongside a table read.

    A grep test rather than a behavioural one, deliberately: the behavioural
    version only fails where a policy is actually restrictive, and the point is
    to refuse the pattern everywhere — including the places it would currently
    get away with it.
    """
    offenders: list[str] = []

    for path in APP.rglob("*.py"):
        src = path.read_text(encoding="utf-8")
        if "set_config" not in src:
            continue
        # Any statement that both sets the context and names a helix_ table.
        for match in re.finditer(r'"""(.*?)"""', src, re.S):
            sql = match.group(1)
            if "set_config" not in sql:
                continue
            if re.search(r"\bWITH\b", sql, re.I) and re.search(r"\bFROM\s+helix_", sql, re.I):
                offenders.append(f"{path.relative_to(APP.parent)}: {' '.join(sql.split())[:120]}")

    assert not offenders, (
        "set_config appears in a CTE beside a table read. The context must be set by a "
        "statement that has already COMPLETED — a MATERIALIZED CTE does not guarantee it, "
        "and under FORCE RLS the read fails with 'tenant context not set'.\n  "
        + "\n  ".join(offenders)
    )


def test_context_set_in_the_same_statement_actually_fails(app_engine, org_a):
    """The proof, run against real PostgreSQL rather than asserted in a comment.

    If a future PostgreSQL release makes this work, this test fails and somebody
    reads the docstring and decides deliberately — which is the right way for
    that constraint to be relaxed.
    """
    with app_engine.connect() as c:
        with pytest.raises(Exception) as exc:
            c.execute(
                text(
                    """
                    WITH ctx AS MATERIALIZED (
                        SELECT set_config('app.org_id', :org, true)
                    )
                    SELECT count(*) FROM helix_concepts, ctx
                    """
                ),
                {"org": str(org_a)},
            )
        assert "tenant context not set" in str(exc.value), (
            "Expected the RLS policy to reject a read whose context is set in the same "
            f"statement. Got: {exc.value}"
        )


def test_context_set_in_a_prior_statement_succeeds(app_engine, org_a):
    """The correct form, so the test above cannot pass for an unrelated reason.

    Without this pair, a typo in the table name would make the failure test pass
    while proving nothing about ordering.
    """
    with app_engine.connect() as c:
        c.execute(text("SELECT set_config('app.org_id', :org, true)"), {"org": str(org_a)})
        n = c.execute(text("SELECT count(*) FROM helix_concepts")).scalar_one()
    assert n >= 0
