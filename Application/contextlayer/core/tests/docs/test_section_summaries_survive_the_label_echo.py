"""A section summary must attach even when the model echoes the label verbatim.

The prompt renders every section as `[label]` -- the brackets are the prompt's
own delimiter -- and then instructs the model to "Copy every section label
EXACTLY as given". A model that obeys literally returns `"[1. Employment types]"`,
brackets included, because that is what it was shown.

Matching on the bare label missed all of them, and the miss was SILENT: the
function returned a clean `DocumentSummary` with `degraded=""`, so a document
whose every summary had been discarded was indistinguishable from one that had
nothing worth summarising. The narration then read

    described, and 0 of 6 section(s) summarised so retrieval can choose between them

which is exactly the sentence `summarize`'s own docstring exists to prevent.

Measured at the time of the fix: 13 of the 16 Document concepts in the database
that carried an outline had zero section summaries. The only three that had any
were single-section files whose sole label was `(untitled)` -- i.e. the match
succeeded precisely where the brackets happened not to appear, which is what
told us the contract was string-echo and not logic.

Downstream, an empty summary map is not inert: `retrieval/passages.py` keeps only
sections `if s.get("summary")` and hands the empty dict to `router.plan`, which
then ranks bare heading strings -- the degraded path, entered silently.
"""
from __future__ import annotations

import json

from app.docs import summarize

PASSAGES = [
    {"text": "An employee is a person engaged under a contract of employment.",
     "heading_path": "1. Employment types", "page_from": 1, "page_to": 1},
    {"text": "Probation is six months from the start date.",
     "heading_path": "2. Probation", "page_from": 1, "page_to": 1},
]


def _reply(labels: list[str]) -> str:
    return json.dumps({
        "description": "A handbook governing employment types and probation.",
        "sections": [{"label": lb, "summary": f"Summary of {lb}."} for lb in labels],
    })


def _labels_of(passages: list[dict]) -> list[str]:
    return [str(p["heading_path"]) for p in passages]


def test_a_bracketed_label_echo_still_attaches() -> None:
    """The exact shape a real model returned, which used to discard everything."""
    bracketed = [f"[{lb}]" for lb in _labels_of(PASSAGES)]
    out = summarize.summarise(lambda _p: _reply(bracketed), title="Handbook", passages=PASSAGES)

    assert out is not None
    summarised = [s for s in out.sections if s.summary]
    assert summarised, (
        "every section summary was discarded because the model echoed the "
        "prompt's own brackets -- the defect this test exists for"
    )
    assert not out.degraded, f"unexpectedly degraded: {out.degraded}"


def test_a_bare_label_still_attaches() -> None:
    """The tolerant key must not break the case that already worked."""
    out = summarize.summarise(
        lambda _p: _reply(_labels_of(PASSAGES)), title="Handbook", passages=PASSAGES,
    )
    assert out is not None
    assert [s for s in out.sections if s.summary]


def test_a_total_miss_is_reported_rather_than_counted_as_zero() -> None:
    """A label that matches NOTHING must degrade loudly, not report a clean 0.

    This is the half that made the original defect expensive: the count was
    truthful and the reason was invisible.
    """
    out = summarize.summarise(
        lambda _p: _reply(["Chapter Nine", "Appendix Q"]),
        title="Handbook", passages=PASSAGES,
    )
    assert out is not None
    assert not [s for s in out.sections if s.summary]
    assert out.degraded, (
        "the model returned summaries under labels this document does not have; "
        "returning a silent 0 is what made this class of failure unfindable"
    )
