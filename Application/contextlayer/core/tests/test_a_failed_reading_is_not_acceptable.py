"""An empty synthesis is only acceptable when it was an honest one.

`engine_ok` was the whole guard on both accept paths, and it is
`bool(result["ok"])` -- the engine reporting that it ran. It stays True when
every batch inside it failed. Generations 2 through 7 of `New HR bot` each
carried `degraded_batches = 7` and zero proposals of every kind, and three of
them were accepted: "these documents mean nothing" was recorded as a decision
when the truth was that the provider account had no credit left.

The distinction these cover is the only one that matters: emptiness alone is a
legitimate answer (the build learned nothing new), emptiness *after every batch
degraded* is not an answer at all.
"""
import pytest

from app.build.pack import proposed_total, unusable_reason


@pytest.mark.parametrize(
    ("label", "engine_ok", "degraded", "total"),
    [
        ("every batch degraded and nothing came out", True, 7, 0),
        ("the engine itself did not complete", False, 0, 99),
    ],
)
def test_a_failed_reading_is_refused(label, engine_ok, degraded, total):
    assert unusable_reason(
        engine_ok=engine_ok, degraded_batches=degraded, total=total
    ), label


@pytest.mark.parametrize(
    ("label", "engine_ok", "degraded", "total"),
    [
        # THE ONE THAT MUST NOT REGRESS INTO A REFUSAL. A settled product
        # rebuilt with nothing new to say proposes nothing, and blocking it
        # would make a healthy build look broken.
        ("nothing proposed, but nothing degraded either", True, 0, 0),
        ("a partial reading that still produced proposals", True, 2, 40),
        ("degraded_batches absent on an older row", True, None, 0),
        ("a full, clean pack", True, 0, 194),
    ],
)
def test_an_honest_result_is_allowed(label, engine_ok, degraded, total):
    assert unusable_reason(
        engine_ok=engine_ok, degraded_batches=degraded, total=total
    ) is None, label


def test_proposed_total_counts_every_family_and_tolerates_absence():
    assert proposed_total(None) == 0
    assert proposed_total({}) == 0
    assert proposed_total({"entities": [1, 2], "rules": [1, 2, 3]}) == 5
    # An unknown key is not a proposal family and must not inflate the total,
    # or a pack of pure metadata would read as usable.
    assert proposed_total({"note": ["x"], "digest": ["y"]}) == 0
