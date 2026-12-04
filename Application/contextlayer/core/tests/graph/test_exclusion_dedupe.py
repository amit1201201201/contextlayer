"""One sentence must produce one exclusion, whichever extractor read it.

**The bug, seen on a real plan.** The brief said:

    Don't include any personal information that could identify the patient.

and `Will not do` rendered two rules:

    · Exclude any personal information that could identify the patient — stated in the brief.
    · Exclude personal information that could identify the patient from Drug
      safety and triage — stated in the brief.

Two extractors read the same words. The imperative regex has no `subject`
group, so it writes `the product`; the model reads the brief's topic and writes
`Drug safety and triage`. `_dedupe` was keyed on `subject` — the one field they
are *guaranteed* to disagree on — so neither the extractor nor the second net in
`compose.py` (a plain `.lower()`, which `any ` defeats) caught it.

The cost is not cosmetic. `will_not_do` is the panel that says what the platform
refused to do, and a reader who sees the same refusal twice has to work out
whether they are two rules or one before they can approve the plan.
"""

from __future__ import annotations

import pytest

from app.autopilot.extract import extract_brief, phrase_key

pytestmark = pytest.mark.graph

BRIEF = "Don't include any personal information that could identify the patient."


def _model_that_reads_the_same_sentence(_text: str) -> dict:
    """The real observed model output for this brief: same directive, no `any`,
    and the brief's topic as the subject instead of `the product`."""
    return {
        "synonyms": [],
        "exclusions": [
            {
                "subject": "Drug safety and triage",
                "excluded": ["personal information that could identify the patient"],
                "quote": BRIEF,
            }
        ],
        "sensitivity_directives": [],
    }


def test_one_sentence_yields_one_exclusion():
    got = extract_brief(BRIEF, llm=_model_that_reads_the_same_sentence)
    assert len(got["exclusions"]) == 1, (
        f"the same directive was extracted twice: {got['exclusions']}"
    )


def test_the_deterministic_reading_is_the_one_kept():
    """A pattern hit is explainable and a model inference is not, so where both
    read the same directive the pattern's reading survives."""
    got = extract_brief(BRIEF, llm=_model_that_reads_the_same_sentence)
    assert got["exclusions"][0]["source"] == "pattern"


def test_a_genuinely_different_exclusion_still_gets_through():
    """The failure mode of any dedupe is over-merging. A second, unrelated
    directive the patterns missed must still reach the plan."""

    def two_directives(_text: str) -> dict:
        return {
            "synonyms": [],
            "exclusions": [
                {"subject": "x", "excluded": ["personal information that could identify the patient"]},
                {"subject": "x", "excluded": ["billing records"]},
            ],
            "sensitivity_directives": [],
        }

    got = extract_brief(BRIEF, llm=two_directives)
    excluded = {e for entry in got["exclusions"] for e in entry["excluded"]}
    assert "billing records" in excluded
    assert len(got["exclusions"]) == 2


def test_two_model_suggestions_of_one_directive_also_collapse():
    """`seen` used to be built once from the pattern hits and never updated, so
    the model was deduplicated against the patterns but never against itself."""

    def says_it_twice(_text: str) -> dict:
        return {
            "synonyms": [],
            "exclusions": [
                {"subject": "a", "excluded": ["The Billing Records"]},
                {"subject": "b", "excluded": ["billing records"]},
            ],
            "sensitivity_directives": [],
        }

    got = extract_brief("Nothing matches this sentence.", llm=says_it_twice)
    assert len(got["exclusions"]) == 1


@pytest.mark.parametrize(
    ("left", "right"),
    [
        ("any personal information", "personal information"),
        ("The Patient Names", "patient names"),
        ("interns.", "interns"),
        ("  all  contractor  records ", "contractor records"),
        (["a", "b"], ["b", "a"]),
        ("every salary", "the salary"),
    ],
)
def test_phrase_key_folds_what_is_noise(left, right):
    assert phrase_key(left) == phrase_key(right)


@pytest.mark.parametrize(
    ("left", "right"),
    [
        ("salaries", "salaries of contractors"),
        ("patient names", "patient addresses"),
        ("interns", "contractors"),
    ],
)
def test_phrase_key_keeps_what_is_meaning(left, right):
    """Determiners are noise; nouns are not. A key that folded these would
    silently drop a directive the user gave."""
    assert phrase_key(left) != phrase_key(right)


def test_both_nets_use_the_same_normalisation():
    """Asserted on the source. Two dedupes with different mesh sizes is what
    let this through: the extractor's and the one that renders `will_not_do`."""
    import inspect

    from app.autopilot.compose import draft_plan_items

    src = inspect.getsource(draft_plan_items)
    assert "phrase_key(excluded)" in src
    assert ".strip().lower()" not in src, (
        "a second, weaker normalisation in the renderer is the gap the "
        "duplicate came through"
    )
