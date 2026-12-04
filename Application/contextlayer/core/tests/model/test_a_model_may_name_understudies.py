"""A registration may name the models to try when its own cannot answer.

OpenRouter's `/chat/completions` takes a `models` ARRAY beside the `model`
string, tries them in order, and serves the first that answers -- failing over
INSIDE ONE REQUEST, with no client-side retry and no second round trip.

Two failures already seen on this deployment would have been absorbed by it:

  * `nvidia/nemotron-3-ultra-550b-a55b:free` is served from a SINGLE endpoint
    that intermittently drops out, returning a 404 that no generic retry policy
    treats as transient -- because for every other API, a 404 is permanent. It
    failed three times, then answered six times running, unchanged.
  * A per-minute rate limit on ONE model while a dozen other free models idled.

WHAT IT DOES NOT FIX. The free-tier DAILY cap is counted against the ACCOUNT
across every free model at once, so falling back from one free model to another
finds the same exhausted allowance. That case is
`test_a_spent_allowance_is_not_retried.py`, and the two must not be confused:
one is worth routing around, the other is worth failing fast on.
"""

from __future__ import annotations

from app.model.client import _chain, _same_model


# --------------------------------------------------------------------------- #
# Building the chain
# --------------------------------------------------------------------------- #

def test_the_primary_leads_and_order_is_preserved():
    """Order is the entire content of a preference list."""
    assert _chain("a:free", ["b:free", "c:free"]) == ["a:free", "b:free", "c:free"]


def test_a_name_is_sent_once():
    """A repeat would spend a fallback slot re-asking a model that just
    declined."""
    assert _chain("a:free", ["b:free", "a:free", "b:free"]) == ["a:free", "b:free"]


def test_the_primary_is_never_duplicated_by_a_fallback_naming_it():
    assert _chain("a:free", ["a:free"]) == ["a:free"]


def test_blank_entries_are_dropped_not_sent():
    """An empty string in the array is a model id OpenRouter cannot resolve."""
    assert _chain("a:free", ["", "   ", "b:free"]) == ["a:free", "b:free"]


def test_no_fallbacks_is_just_the_primary():
    assert _chain("a:free", None) == ["a:free"]
    assert _chain("a:free", []) == ["a:free"]


# --------------------------------------------------------------------------- #
# Who actually answered
# --------------------------------------------------------------------------- #

def test_the_primary_answering_is_not_a_fallback():
    """Reporting a fallback that did not happen sends somebody looking for an
    outage that never occurred."""
    assert _same_model("nvidia/x:free", "nvidia/x:free")


def test_a_dropped_suffix_is_still_the_same_model():
    """Providers echo the id back in slightly different forms."""
    assert _same_model("nvidia/x", "nvidia/x:free")
    assert _same_model("NVIDIA/X:FREE", "nvidia/x:free")


def test_a_different_model_is_reported_as_one():
    assert not _same_model("minimax/m3:free", "nvidia/x:free")


def test_an_unknown_request_model_is_not_matched_to_anything():
    assert not _same_model("minimax/m3:free", None)
    assert not _same_model("minimax/m3:free", "")


# --------------------------------------------------------------------------- #
# The request that actually goes out
# --------------------------------------------------------------------------- #

def test_the_array_is_sent_only_when_a_chain_is_configured(monkeypatch):
    """An unconditional `models` array would change every request to every
    provider, most of which have never heard of the field."""
    from app.model import client

    sent: list[dict] = []

    def fake_post(base_url, api_key, payload, *, timeout, **kw):
        sent.append(payload)
        return {"choices": [{"message": {"content": "ok"},
                             "finish_reason": "stop"}],
                "model": "nvidia/x:free", "usage": {}}

    monkeypatch.setattr(client, "_post_adaptive", fake_post)

    client.complete(base_url="http://x", api_key="k", model_name="nvidia/x:free",
                    prompt="hi", fallback="{}")
    assert "models" not in sent[-1], "an array was sent with no chain configured"

    client.complete(base_url="http://x", api_key="k", model_name="nvidia/x:free",
                    prompt="hi", fallback="{}", fallbacks=["minimax/m3:free"])
    assert sent[-1]["models"] == ["nvidia/x:free", "minimax/m3:free"]
    # The string stays: it is what non-OpenRouter providers read, and what the
    # response echoes.
    assert sent[-1]["model"] == "nvidia/x:free"


def test_a_fallback_that_served_is_recorded(monkeypatch):
    """Without this every fallback is billed to the primary, and "what did this
    build cost, on what?" is answerable only wrongly."""
    from app.model import client

    def fake_post(base_url, api_key, payload, *, timeout, **kw):
        # OpenRouter names the model that actually served in the response.
        return {"choices": [{"message": {"content": "ok"},
                             "finish_reason": "stop"}],
                "model": "minimax/minimax-m3:free", "usage": {}}

    monkeypatch.setattr(client, "_post_adaptive", fake_post)
    out = client.complete(
        base_url="http://x", api_key="k", model_name="nvidia/x:free",
        prompt="hi", fallback="{}", fallbacks=["minimax/minimax-m3:free"],
    )
    assert out.model_name == "nvidia/x:free", "what was ASKED must not change"
    assert out.served_by == "minimax/minimax-m3:free"


def test_the_primary_serving_leaves_served_by_empty(monkeypatch):
    """NULL is the common case, so `served_by_model IS NOT NULL` is exactly
    "calls that fell back"."""
    from app.model import client

    def fake_post(base_url, api_key, payload, *, timeout, **kw):
        return {"choices": [{"message": {"content": "ok"},
                             "finish_reason": "stop"}],
                "model": "nvidia/x:free", "usage": {}}

    monkeypatch.setattr(client, "_post_adaptive", fake_post)
    out = client.complete(
        base_url="http://x", api_key="k", model_name="nvidia/x:free",
        prompt="hi", fallback="{}", fallbacks=["minimax/minimax-m3:free"],
    )
    assert out.served_by is None
