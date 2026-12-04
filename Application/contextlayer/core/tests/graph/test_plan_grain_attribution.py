"""`will_not_do` must credit the reason that actually resolved each grain.

**The bug.** Two different things stopped the Autopilot asking about a table's
grain, and both were collected into one dict rendered as a single sentence:

> Not asking about the grain of 7 table(s) -- their declared foreign keys
> already say which column identifies the row (dosing_rules.rule_id,
> **drugs.agent_code**, interactions.interaction_id...).

`drugs` declares **no foreign keys at all**. It resolved because `agent_code`
is its only identifier-shaped column. So the line credited a mechanism the
cited table does not use — and printed the counter-example as its own evidence.

Nothing breaks because of it, which is exactly why it is worth a test: this
panel exists so a reviewer can audit the Autopilot's restraint, and a reviewer
who checks one claim and finds it false stops checking the rest.

These are source-level assertions because the two branches are inside
`draft_plan_items`, which needs a live scoped session and real discovered objects.
The behaviour they guard is structural — *which dict a table lands in* — and
that is visible in the source without standing up a database.
"""

from __future__ import annotations

import inspect

import pytest

from app.autopilot.compose import _ID_SUFFIX, draft_plan_items

pytestmark = pytest.mark.graph

SRC = inspect.getsource(draft_plan_items)


def test_the_two_reasons_are_tracked_in_separate_dicts():
    """One dict feeding one f-string is the defect. Two dicts is the fix, and
    it is not cosmetic: with one dict there is no way to say the true thing."""
    assert "sole_identifier" in SRC
    assert "resolved_by_keys" in SRC
    assert "resolved_grain" not in SRC, (
        "the merged dict is what made the sentence unverifiable"
    )


def test_the_single_identifier_case_has_its_own_wording():
    assert "exactly one identifier-shaped column" in SRC
    assert "nothing to disambiguate" in SRC


def test_the_foreign_key_sentence_no_longer_claims_to_cover_everything():
    """It used to say the keys 'already say which column identifies the row'
    for every table in the list, including tables with no keys."""
    assert "already say which column identifies the row" not in SRC
    assert "mark the other candidates as references" in SRC


def test_each_dict_is_written_in_exactly_one_branch():
    """If either name were assigned in both branches the split would be
    decorative — the sentence would be wrong again with no test failing."""
    assert SRC.count("sole_identifier[obj[") == 1
    assert SRC.count("resolved_by_keys[obj[") == 1


def test_no_double_hyphen_in_a_user_visible_string():
    """The two lines rendered side by side in the same panel, one with `—` and
    one with `--`. Same panel, two dash conventions, which reads as one of them
    having been pasted from somewhere else."""
    offenders = [
        ln.strip()
        for ln in SRC.splitlines()
        if '"' in ln and "--" in ln.split("#")[0] and ln.lstrip().startswith(("f\"", "\""))
    ]
    assert not offenders, f"user-visible strings still carry `--`: {offenders}"


@pytest.mark.parametrize(
    ("column", "is_identifier"),
    [
        ("agent_code", True),
        ("rx_id", True),
        ("drug_code", True),
        ("patient_id", True),
        ("substance", False),
        ("dose_mg", False),
    ],
)
def test_the_identifier_pattern_is_shape_based_not_a_word_list(column, is_identifier):
    """The classification driving both branches must stay a suffix rule. A
    hardcoded column-name list would make a clinical schema work and a lending
    schema silently produce zero resolutions."""
    assert bool(_ID_SUFFIX.search(column)) is is_identifier
