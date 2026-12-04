"""The catalogue table's `colSpan` must equal the number of columns it renders.

`columns` drives `colSpan` on the loading and empty rows. It is a hand-written
count of the `<th>`s a few lines below it, which is a pairing that drifts
silently: the count said 6 while seven columns rendered, because it had
forgotten Actions, so the empty state stopped a column short of the table.

Parsed from the source rather than rendered, deliberately -- Helix's test suite
has no DOM and adding one to count table headers would be a large amount of
machinery for one integer.
"""
from __future__ import annotations

import re
from pathlib import Path

TABLE = (
    Path(__file__).resolve().parents[3]
    / "frontend" / "src" / "shared" / "catalogue" / "ModelTable.tsx"
)


def _header_row() -> str:
    src = TABLE.read_text(encoding="utf-8")
    return src[src.index("<thead"): src.index("</thead>")]


def _columns_formula() -> tuple[int, dict[str, int]]:
    """The base integer, and how many columns each condition claims to add.

    WEIGHTED, not counted: one flag may guard several columns — `rateLimits`
    guards RPM and TPM and is written `? 2 : 0`. A test that counted the terms
    instead would call that one column and pass while the span was short by one.
    """
    src = TABLE.read_text(encoding="utf-8")
    body = src[src.index("const columns ="):]
    body = body[: body.index(";")]
    base = int(re.search(r"const columns =\s*\n?\s*(\d+)\s*\+", body).group(1))
    weights = {
        name: int(n)
        for name, n in re.findall(r"\(([\w.]+)\s*\?\s*(\d+)\s*:\s*0\)", body)
    }
    return base, weights


def _headers_by_guard() -> tuple[int, dict[str, int]]:
    """How many `<th>` each guard actually renders, and how many are bare."""
    header = _header_row()
    found = re.findall(r"(?:\{([\w.]+) &&\s*)?<th\b", header)
    unconditional = sum(1 for g in found if not g)
    guarded: dict[str, int] = {}
    for g in found:
        if g:
            guarded[g] = guarded.get(g, 0) + 1
    return unconditional, guarded


def test_the_count_matches_the_headers_it_stands_for():
    base, weights = _columns_formula()
    unconditional, guarded = _headers_by_guard()

    assert base == unconditional, (
        f"`columns` starts at {base} but {unconditional} headers render "
        f"unconditionally"
    )
    assert weights == guarded, (
        f"`columns` says {weights} but the headers say {guarded}"
    )


def test_actions_is_one_of_the_conditional_columns():
    """A Creator has neither Edit nor Delete; the column must not render."""
    header = _header_row()
    actions = re.search(r"(\{[\w.]+ &&\s*)?<th[^>]*>Actions</th>", header)
    assert actions is not None, "no Actions header found"
    assert actions.group(1), "Actions renders unconditionally"

    _, weights = _columns_formula()
    assert weights.get("hasActions") == 1, (
        f"`columns` does not account for Actions: {weights}"
    )


def test_the_cell_is_conditional_too():
    """A header without its cell is how a table comes to be one column out."""
    src = TABLE.read_text(encoding="utf-8")
    assert "{hasActions && (" in src
    # The guard must wrap the <td>, not merely appear somewhere in the file.
    guarded = src[src.index("{hasActions && ("):]
    assert guarded[: guarded.index("</td>")].count("<td") == 1
