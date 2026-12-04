"""A free-tier model is rate-limited, and fanning out against one loses work.

From a real run, recorded in `helix_model_calls` with every slot bound to
`nvidia/...:free`:

    graph.induct  synthesize  17046ms  degraded   HTTPError: HTTP Error 429
    graph.induct  synthesize  17933ms  degraded   HTTPError: HTTP Error 429
    graph.induct  synthesize  13420ms  ok

Five of seven batches rate-limited. Nothing crashed -- `model/client.py`
retries a 429 four times and honours `Retry-After` -- but a batch that
exhausts its retries returns DEGRADED, and a degraded batch is evidence the
model never saw. The build completes and reports a thin ontology, which is
indistinguishable from documents that had nothing in them.

THE FAILURE THIS GUARDS IS SILENT, which is why it is tested rather than left
to judgement: there is no exception, no red, and the only symptom is a smaller
number in a place nobody has a baseline for.
"""

from __future__ import annotations

import pytest

from app.model import pacing


# --------------------------------------------------------------------------- #
# Recognising the tier
# --------------------------------------------------------------------------- #

@pytest.mark.parametrize(
    "model",
    [
        "nvidia/nemotron-3-ultra-550b-a55b:free",
        "nvidia/nemotron-3-embed-1b:free",
        "meta-llama/llama-3.3-70b-instruct:free",
    ],
)
def test_openrouter_marks_its_free_tier_in_the_id(model):
    assert pacing.is_free_tier(model, "openrouter")
    assert pacing.pace_for(model, "openrouter").max_concurrency == 1


@pytest.mark.parametrize(
    "model",
    ["gpt-5-mini", "nvidia/nemotron-3-ultra-550b-a55b", "text-embedding-3-small"],
)
def test_a_paid_model_keeps_the_default(model):
    """Slowing every endpoint to protect one tier would make a paid build pay
    for a free one."""
    assert not pacing.is_free_tier(model, "openrouter")
    assert pacing.pace_for(model, "openai").max_concurrency == pacing.DEFAULT_CONCURRENCY


def test_the_marker_is_honoured_even_with_no_provider():
    """A model reached through a gateway can arrive with its provider unset and
    its id intact. Wrong-and-cautious costs wall-clock; wrong-the-other-way
    costs the run's evidence."""
    assert pacing.is_free_tier("something/model:free", None)
    assert pacing.pace_for("something/model:free").max_concurrency == 1


def test_nothing_in_is_not_free():
    for empty in (None, "", "   "):
        assert not pacing.is_free_tier(empty, "openrouter")


# --------------------------------------------------------------------------- #
# Carrying it to the call sites
# --------------------------------------------------------------------------- #

def test_a_completer_with_no_pace_behaves_as_it_always_did():
    """Every existing test double is a bare lambda."""
    assert pacing.pace_of(lambda p: p).max_concurrency == pacing.DEFAULT_CONCURRENCY


def test_the_pace_travels_on_the_completer():
    def complete(prompt):
        return "{}"

    complete.pace = pacing.pace_for("x:free", "openrouter")
    assert pacing.pace_of(complete).max_concurrency == 1


def test_something_that_is_not_a_pace_is_ignored():
    """A stray attribute must not become a concurrency of `None`."""
    def complete(prompt):
        return "{}"

    complete.pace = "fast"
    assert pacing.pace_of(complete).max_concurrency == pacing.DEFAULT_CONCURRENCY


# --------------------------------------------------------------------------- #
# The document pass actually serialises
# --------------------------------------------------------------------------- #

def test_the_document_pass_runs_one_at_a_time_on_a_free_tier():
    """The point of all of the above. Observed, not asserted about source: the
    test records how many calls are in flight at once."""
    import threading

    from app.graph.ontology_engine import documents as doc_mod

    live = 0
    peak = 0
    lock = threading.Lock()

    def complete(prompt):
        nonlocal live, peak
        with lock:
            live += 1
            peak = max(peak, live)
        try:
            # Long enough that a pool of six would overlap.
            threading.Event().wait(0.05)
            return '{"records": []}'
        finally:
            with lock:
                live -= 1

    complete.pace = pacing.pace_for("nvidia/x:free", "openrouter")

    doc_mod.propose_from_documents(
        complete, _profile(24), known_entities=[], per_call=2,
    )
    assert peak == 1, f"{peak} calls were in flight at once on a free tier"


def test_the_document_pass_still_fans_out_on_a_paid_model():
    """The fix must not slow down the endpoint it was not written for."""
    import threading

    from app.graph.ontology_engine import documents as doc_mod

    live = 0
    peak = 0
    lock = threading.Lock()
    started = threading.Barrier(2, timeout=5)

    def complete(prompt):
        nonlocal live, peak
        with lock:
            live += 1
            peak = max(peak, live)
        try:
            try:
                started.wait()
            except threading.BrokenBarrierError:
                pass
            return '{"records": []}'
        finally:
            with lock:
                live -= 1

    # No `pace` attribute at all -- the paid default.
    doc_mod.propose_from_documents(
        complete, _profile(24), known_entities=[], per_call=2,
    )
    assert peak > 1, "a paid model is no longer fanning out"


def _profile(n: int):
    """A profile carrying `n` passages -- the only field this test cares about.

    The document pass reads its work off `profile.passages`; everything else
    here exists to satisfy the dataclass.
    """
    import uuid

    from app.graph.ontology_engine.profile import EstateProfile, Passage

    return EstateProfile(
        lake_id=uuid.uuid4(),
        product_id=None,
        passages=[
            Passage(id=str(i), text=f"Sentence number {i} about a thing.",
                    document="d.pdf")
            for i in range(n)
        ],
    )
