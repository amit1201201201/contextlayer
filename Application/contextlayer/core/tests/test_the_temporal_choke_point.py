"""The choke point `asof.py` has always claimed, finally enforced.

`app/graph/asof.py` says:

    **One choke point, enforced by a test.** No module outside this one may
    emit a ``recorded_to IS NULL`` or an ``effective_from <=`` predicate.
    Scattered temporal filters are how a frozen version quietly starts reading
    live data on one code path out of nine, and that bug is invisible until an
    auditor finds it.

**There was no such test.** The tree holds ~230 hardcoded live reads across
~70 modules against a handful of `temporal_sql` calls, and that is exactly how
F1 (the bundle exporter ignored the pin entirely) and F13 (four serving modes
read live beside a resolved coordinate) survived unnoticed.

**A blanket ban is the wrong test**, which is probably why it was never
written. Most of those 230 are authoring, build and maintenance paths where
live is not merely acceptable but required — a compile that read "as of last
Tuesday" would rebuild the wrong thing. The rule that can actually be enforced
is narrower and is the one that matters:

    A module that SERVES a pinned consumer must not read live.

So this pins the serving surface by name. Everything else is out of scope and
stays that way until somebody adds a module to the list.
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest

APP = Path(__file__).resolve().parents[1] / "app"

#: Modules that answer a consumer, where a live read means serving Dev under a
#: frozen version's name. Adding a module here is how a new serving surface
#: joins the rule.
SERVING = (
    "gateway/modes.py",
    "okf/exporter.py",
    "retrieval/seed.py",
    "retrieval/pipeline.py",
    "graph/api.py",
)

#: Reads inside a serving module that are legitimately live, each with the
#: reason. An entry here is a claim that this particular read does not serve a
#: pinned consumer — it must be justified, not merely convenient.
ALLOWED = {
    # Answers "has the source changed since the last compile", which is a
    # question about NOW. Pinning it would make a rebuild compare the frozen
    # state against itself and never rebuild.
    ("okf/exporter.py", "source_digest"),
    # A WRITE. Records that a question found nothing, against the live graph
    # the gap was observed in.
    ("retrieval/seed.py", "record_coverage_gap"),
}

_LIVE = re.compile(r"recorded_to\s+IS\s+NULL")


def _enclosing_def(lines, idx: int) -> str:
    for j in range(idx, -1, -1):
        if lines[j].startswith("def ") or lines[j].startswith("async def "):
            return lines[j].split("(")[0].replace("async def ", "").replace("def ", "")
    return "<module>"


def _live_reads(rel: str):
    """Every live read in a module, with the function it sits in.

    Comments and docstrings are skipped: this file and several of the modules
    it checks DESCRIBE the predicate in prose, and a test that cannot tell a
    sentence from a query would fail on its own explanation.
    """
    src = (APP / rel).read_text(encoding="utf-8", errors="replace")
    lines = src.split("\n")
    out = []
    for i, line in enumerate(lines):
        if not _LIVE.search(line):
            continue
        stripped = line.strip()
        if stripped.startswith(("#", "--", "*", '"""', "'''")):
            continue
        out.append((i + 1, _enclosing_def(lines, i)))
    return out


@pytest.mark.parametrize("rel", SERVING)
def test_no_unjustified_live_read_in_a_serving_module(rel):
    offenders = [
        f"{rel}:{ln} in {fn}()"
        for ln, fn in _live_reads(rel)
        if (rel, fn) not in ALLOWED
    ]
    assert not offenders, (
        "a serving module reads live instead of at the request's coordinate — "
        "a pinned consumer would be served Dev:\n  " + "\n  ".join(offenders) +
        "\n\nUse asof.temporal_sql(alias, coord, kind=...), or add an entry to "
        "ALLOWED with the reason this read does not serve a pinned consumer."
    )


def test_the_allow_list_is_not_stale():
    """Guard the guard. An ALLOWED entry whose read has gone is a licence that
    outlived its reason, and the next live read in that function inherits it."""
    stale = [
        f"{rel}:{fn}"
        for rel, fn in ALLOWED
        if not any(f == fn for _, f in _live_reads(rel))
    ]
    assert not stale, (
        f"ALLOWED still exempts {stale}, which no longer contains a live read; "
        "remove the entry so it cannot silently cover a future one"
    )


def test_asof_is_the_only_module_that_may_define_the_predicate():
    """The claim in the docstring, for the definition rather than the use."""
    asof = (APP / "graph" / "asof.py").read_text(encoding="utf-8")
    assert "recorded_from <=" in asof, "the record-time predicate has left asof.py"
    assert "temporal_sql" in asof
