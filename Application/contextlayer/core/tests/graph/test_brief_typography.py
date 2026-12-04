"""A brief typed in a browser must extract the same as one pasted from a shell.

**The bug.** Every pattern in the extractor was written with the ASCII
apostrophe. A browser silently substitutes `Don't` with `Don’t`, so the
exclusion in *"Don't include any personal information that could identify the
patient"* matched when the text came from a terminal and missed when a person
typed it into the box — which is the only way anybody actually writes a brief.

The screen then read **Exclusions — 0** under a sentence that plainly excluded
something, and the sensitivity directive beside it was found, because that one
came from the model rather than a regex. One sentence, two extractors,
different answers: the deterministic one looked broken and the probabilistic one
looked right.

The normalisation applies to the READ only. `raw_prose` keeps exactly what was
typed, because a mis-extraction has to stay recoverable by reading what the
person actually wrote.
"""

from __future__ import annotations

import pytest

from app.autopilot.extract import _normalise_typography, extract_brief

pytestmark = pytest.mark.graph

CURLY = "’"
STRAIGHT = "'"


def test_a_curly_apostrophe_no_longer_hides_an_exclusion():
    typed_in_a_browser = (
        f"Don{CURLY}t include any personal information that could identify the patient."
    )
    got = extract_brief(typed_in_a_browser, llm=None)
    assert len(got["exclusions"]) == 1, (
        "a browser-substituted apostrophe must not change what is extracted"
    )


def test_both_apostrophes_extract_identically():
    """The property that matters: where the character came from is irrelevant."""
    sentence = "Please don{a}t touch the billing system."
    curly = extract_brief(sentence.format(a=CURLY), llm=None)
    straight = extract_brief(sentence.format(a=STRAIGHT), llm=None)
    assert [e["excluded"] for e in curly["exclusions"]] == [
        e["excluded"] for e in straight["exclusions"]
    ]


def test_the_prose_is_stored_exactly_as_typed():
    """Normalising the stored text would make the raw record a paraphrase, and
    the whole reason it is kept verbatim is that a mis-extraction must be
    recoverable by reading what was actually said."""
    typed = f"Don{CURLY}t include patient names — ever."
    got = extract_brief(typed, llm=None)
    assert got["raw_prose"] == typed
    assert CURLY in got["raw_prose"]
    assert "—" in got["raw_prose"]


@pytest.mark.parametrize(
    ("fancy", "plain"),
    [
        ("’", "'"),
        ("‘", "'"),
        ("“", '"'),
        ("”", '"'),
        ("–", "-"),
        ("—", "-"),
        (" ", " "),
    ],
)
def test_every_substituted_character_folds(fancy, plain):
    """Not just the apostrophe. A non-breaking space between two words breaks a
    `\\s+` the same way, and is just as invisible in a screenshot."""
    assert _normalise_typography(f"a{fancy}b") == f"a{plain}b"


def test_normalisation_runs_before_any_pattern():
    """Asserted on the source: folding after the patterns have run would leave
    the bug in place while looking like the fix."""
    import inspect

    src = inspect.getsource(extract_brief)
    normalise = src.index("_normalise_typography")
    first_pattern = src.index("_SYNONYM_PATTERNS")
    assert normalise < first_pattern
