"""The Playground must store the answer it gave, and the session it belongs to.

`helix_playground_runs.answer_md` existed from the beginning and **was never
written**: 0 of 44 rows carried an answer. The handler computed `answer_text`,
returned it to the caller, and the INSERT simply never listed the column. So the
run history was a list of questions with no answers — you could see *that* the
product had been asked something and never *what it said*.

That went unnoticed because the screen showed the live result from the response
body. The gap only becomes visible the moment you try to read a run back, which
is exactly what a session transcript does — and a transcript of empty answers is
not a transcript.

`session_id` is the other half. Without it every run is an island: no scrolling
back, no keeping two lines of enquiry apart, and no conversation to return to.

Both are asserted at the SQL, because the failure mode is a column quietly
missing from an INSERT — something no type checker and no unit test of the
handler's return value can see.
"""
from __future__ import annotations

import re
from pathlib import Path

SRC = (
    Path(__file__).resolve().parents[2] / "app" / "api" / "playground_routes.py"
).read_text(encoding="utf-8")


def _run_insert() -> str:
    """The INSERT that records a playground run."""
    i = SRC.index("INSERT INTO helix_playground_runs")
    j = SRC.index('"""', i)
    return SRC[i:j]


def test_the_answer_is_persisted() -> None:
    stmt = _run_insert()
    assert "answer_md" in stmt, (
        "playground runs are being written without `answer_md` again. The run "
        "history becomes a list of questions with no answers, and a session "
        "transcript cannot be rendered at all."
    )


def test_the_session_is_persisted() -> None:
    stmt = _run_insert()
    assert "session_id" in stmt, (
        "runs are no longer attached to a session, so every question is an "
        "island and the transcript is empty"
    )


def test_every_inserted_column_has_a_bound_parameter() -> None:
    """The shape of the original defect: a column list and a VALUES list that
    disagree, or a parameter nobody binds.

    Counting them is crude and catches exactly the mistake that shipped —
    editing one list and not the other.
    """
    stmt = _run_insert()
    cols = re.search(r"\(([^)]*?)\)\s*VALUES", stmt, re.S)
    vals = re.search(r"VALUES\s*\((.*)\)", stmt, re.S)
    assert cols and vals, "could not parse the INSERT"
    n_cols = len([c for c in cols.group(1).split(",") if c.strip()])
    n_vals = len([v for v in vals.group(1).split(",") if v.strip()])
    assert n_cols == n_vals, (
        f"{n_cols} column(s) but {n_vals} value(s) in the playground run INSERT"
    )


def test_asking_touches_the_session() -> None:
    """Ordering is "most recently used", and asking IS using it. Without this
    the sidebar reorders when somebody looks at the list rather than when the
    conversation actually moves."""
    assert "UPDATE helix_playground_sessions" in SRC
    assert "updated_at = now()" in SRC


def test_the_session_write_routes_are_guarded() -> None:
    """Creating, renaming and deleting a conversation are writes.

    The conformance suite caught these unguarded when they were first added;
    this states the requirement next to the routes themselves.
    """
    for verb, path in (
        ("post", "/products/{product_id}/playground/sessions"),
        ("patch", "/playground/sessions/{session_id}"),
        ("delete", "/playground/sessions/{session_id}"),
    ):
        m = re.search(
            rf'@router\.{verb}\(\s*"{re.escape(path)}"(.*?)\)\s*\ndef ', SRC, re.S
        )
        assert m, f"no {verb.upper()} route for {path}"
        assert "requires(" in m.group(1), f"{verb.upper()} {path} asks no capability question"
