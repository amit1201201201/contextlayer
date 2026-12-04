"""How hard may this model be pushed?

A build fans out: the engine runs two passes at once, and the document pass
fans out six batches inside one of them — up to seven simultaneous requests on
one key. That is a good default against a paid endpoint and it is the wrong
question to ask a **free tier**, which is rate-limited by design.

WHAT THIS FIXES
---------------
Every slot on a product bound to `nvidia/...:free` produced this, from a real
run recorded in `helix_model_calls`:

    graph.induct  synthesize  17046ms  degraded   HTTPError: HTTP Error 429
    graph.induct  synthesize  17933ms  degraded   HTTPError: HTTP Error 429
    graph.induct  synthesize  13420ms  ok

Five of seven batches rate-limited. `model/client.py` already retries a 429
four times and honours `Retry-After`, so nothing crashed — but a batch that
exhausts its retries comes back **degraded**, and a degraded batch is evidence
the model never saw. The run completes, reports a thin ontology, and looks
like the documents had nothing in them.

Retrying harder cannot fix this. Seven threads each retrying four times is
still seven threads: the limit is requests per minute, and the only lever that
moves it is asking for fewer at once. A free tier permits roughly twenty
requests a minute; at ~14s per call, ONE worker asks for four and stays
comfortably inside, while six ask for twenty-six and spend the difference in
backoff. Lowering concurrency here makes a free-tier build FASTER in
wall-clock, not slower, because the time not spent waiting out a 429 is larger
than the time lost to serialising.

WHY IT IS NOT A SETTING
-----------------------
The rate limit is a property of the model that was chosen, not of the machine
or the customer, so it is answered where the model is known and travels with
the callable. A deployment-wide knob would be wrong the moment one product
picks a free model and another does not — which is exactly this deployment.
"""

from __future__ import annotations

from dataclasses import dataclass

#: How a provider marks its free tier in a model id.
#:
#: OpenRouter appends `:free` to the id of every zero-cost variant --
#: `nvidia/nemotron-3-ultra-550b-a55b:free` -- so the tier is legible from the
#: name alone, with no extra call. This is a PROVIDER NAMING CONVENTION, and it
#: lives here as data so a second provider is one entry rather than a second
#: branch at every call site.
_FREE_TIER_SUFFIXES: dict[str, tuple[str, ...]] = {
    "openrouter": (":free",),
}

#: Applied when the provider is unknown but the id still carries the marker.
#: A model reached through a gateway may arrive with its provider unset and its
#: id intact, and being wrong in the cautious direction costs a little
#: wall-clock, while being wrong the other way costs the run's evidence.
_UNIVERSAL_FREE_SUFFIXES: tuple[str, ...] = (":free",)

#: One in-flight request. Not two: the engine's own pass-level concurrency
#: multiplies whatever this says, so the ceiling has to be the product of the
#: two, and 1 x 1 is the only pair that guarantees a single request in flight.
FREE_TIER_CONCURRENCY = 1


@dataclass(frozen=True)
class Pace:
    """What a model will tolerate, and why — the reason is for the run notes.

    `max_concurrency` is a CEILING, never a target: a caller with three items
    to do runs three, not `max_concurrency`.
    """

    max_concurrency: int
    why: str = ""

    @property
    def is_limited(self) -> bool:
        """True when this model needs handling gentler than the default."""
        return self.max_concurrency < DEFAULT_CONCURRENCY


#: What an endpoint with no known limit gets. Matches the previous constant in
#: `ontology_engine/documents.py`, so a paid model behaves exactly as before.
DEFAULT_CONCURRENCY = 6

_DEFAULT_PACE = Pace(DEFAULT_CONCURRENCY)


def is_free_tier(model_name: str | None, provider: str | None = None) -> bool:
    """Does this id name a provider's free tier?

    Matched on the id rather than looked up, because the answer must be
    available wherever a model name is — including before any call is made,
    which is the only moment at which concurrency can still be chosen.
    """
    if not model_name:
        return False
    name = model_name.strip().lower()
    known = _FREE_TIER_SUFFIXES.get((provider or "").strip().lower(), ())
    return name.endswith(known or _UNIVERSAL_FREE_SUFFIXES)


def pace_for(model_name: str | None, provider: str | None = None) -> Pace:
    """The ceiling for this model.

    Conservative only where there is a reason to be. An unrecognised model gets
    the default, because slowing down every endpoint to protect one tier would
    make a paid build pay for a free one.
    """
    if is_free_tier(model_name, provider):
        return Pace(
            FREE_TIER_CONCURRENCY,
            why=(
                f"{model_name} is a free tier, which is rate-limited: requests "
                f"are issued one at a time so batches are not lost to 429."
            ),
        )
    return _DEFAULT_PACE


def pace_of(complete, default: Pace | None = None) -> Pace:
    """The pace carried by a completer, or the default.

    `induct.completer` resolves the model and attaches the answer to the
    callable it returns, so every pass downstream reads it off the thing it was
    already given rather than re-resolving the binding — which would be a
    second place for the two to disagree.

    Tolerates a completer with nothing attached: a test double is a bare
    lambda, and it must behave as it always did.
    """
    found = getattr(complete, "pace", None)
    return found if isinstance(found, Pace) else (default or _DEFAULT_PACE)
