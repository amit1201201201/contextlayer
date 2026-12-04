"""The model liveness probe, and the endpoint it chooses.

This exists because of a bug with an unusually bad shape: probing an embedding
model with a chat payload returns OpenAI's *"You are not allowed to sample from
this model"* — a **403** that reads exactly like a billing or entitlement
problem and is nothing of the sort. The route then wrote `status =
'unreachable'`, and slot resolution requires `active`.

So pressing **Test** on a perfectly good embedding registration was enough to
stop indexing working, while telling the operator to go and check their
provider's model access. They would have looked in the wrong place for as long
as they had patience for.
"""

from __future__ import annotations

import pytest

from app.model import client

pytestmark = pytest.mark.graph


# --------------------------------------------------------------------------
#  Which endpoint a name implies
# --------------------------------------------------------------------------
@pytest.mark.parametrize("name", [
    "text-embedding-3-small",
    "text-embedding-3-large",
    "bge-large-en-v1.5",
    "gte-base",
    "e5-mistral-7b-instruct",
    "voyage-3",
    "nomic-embed-text",
    "mxbai-embed-large",
])
def test_embedding_models_are_recognised(name):
    assert client.is_embedding_model(name)


@pytest.mark.parametrize("name", [
    "gpt-4o", "gpt-4o-mini", "o3-mini", "gpt-5.4-mini",
    "claude-sonnet-4", "mistral-large-latest", "llama3.1:70b",
])
def test_chat_models_are_not_mistaken_for_embedding_models(name):
    assert not client.is_embedding_model(name)


def test_a_deployment_name_wrapping_the_model_still_matches():
    """Azure deployments are routinely named for their region and stage. An
    exact-match list would miss every one of them."""
    assert client.is_embedding_model("prod-text-embedding-3-small-eastus")
    assert client.is_embedding_model("PROD-TEXT-EMBEDDING-3-LARGE")


def test_an_empty_name_is_not_an_embedding_model():
    assert not client.is_embedding_model(None)
    assert not client.is_embedding_model("")


# --------------------------------------------------------------------------
#  The remediation text — the part that sent people to the wrong place
# --------------------------------------------------------------------------
def test_the_sampling_403_is_not_reported_as_an_entitlement_problem():
    """The old message said *"the key is valid but not entitled to this model.
    Check the provider's model access."* For this error the key is fine, the
    entitlement is fine, and the endpoint was ours to get right."""
    msg = client._remediation(403, '{"message": "You are not allowed to sample from this model"}')
    assert "entitle" not in msg.lower()
    assert "model access" not in msg.lower()
    assert "embedding" in msg.lower()


def test_a_genuine_403_still_says_to_check_entitlement():
    """The other 403 is real and its advice must survive — a caller who sees
    every 403 explained away as our bug learns to ignore all of them."""
    msg = client._remediation(403, '{"message": "Project does not have access to model gpt-4o"}')
    assert "entitle" in msg.lower() or "model access" in msg.lower()


def test_a_401_is_never_explained_away():
    msg = client._remediation(401, "Incorrect API key provided")
    assert "key" in msg.lower()


def test_remediation_still_works_with_no_detail():
    """`embed()` calls it with the status alone. A signature change that broke
    that would move the failure to a different screen."""
    assert client._remediation(404)
    assert client._remediation(429)
    assert client._remediation(500)


# --------------------------------------------------------------------------
#  The probe picks its endpoint
# --------------------------------------------------------------------------
def _capture(monkeypatch):
    """Record what `_post` was called with, and answer plausibly."""
    seen: list[dict] = []

    def fake_post(base_url, api_key, payload, *, timeout, path="/chat/completions"):
        seen.append({"path": path, "payload": payload})
        if path == "/embeddings":
            return {"data": [{"embedding": [0.0] * 1536, "index": 0}], "usage": {}}
        return {"choices": [{"message": {"content": "ready"}}], "usage": {}}

    monkeypatch.setattr(client, "_post", fake_post)
    return seen


def test_an_embedding_model_is_probed_at_the_embeddings_endpoint(monkeypatch):
    seen = _capture(monkeypatch)
    out = client.probe(base_url="https://x/v1", api_key="k",
                       model_name="text-embedding-3-small")
    assert out["ok"] and out["kind"] == "embedding"
    assert seen[0]["path"] == "/embeddings"
    # `input`, never `messages` — an embedding endpoint rejects a chat body.
    assert "input" in seen[0]["payload"] and "messages" not in seen[0]["payload"]


def test_a_chat_model_is_probed_at_chat_completions(monkeypatch):
    seen = _capture(monkeypatch)
    out = client.probe(base_url="https://x/v1", api_key="k", model_name="gpt-4o-mini")
    assert out["ok"] and out["kind"] == "chat"
    assert seen[0]["path"] == "/chat/completions"


def test_the_embedding_probe_reports_the_DIMENSION(monkeypatch):
    """The width is the fact that matters. Two models do not share a vector
    space, so a swap that changes it invalidates every vector already stored —
    and a latency figure would not tell anybody that."""
    _capture(monkeypatch)
    out = client.probe(base_url="https://x/v1", api_key="k",
                       model_name="text-embedding-3-small")
    assert out["dimensions"] == 1536
    assert "1536-dimensional" in out["detail"]


def test_an_unrecognised_embedding_name_is_corrected_on_the_second_attempt(monkeypatch):
    """`acme-vec-v2` matches no hint, so it is probed as chat and refused. One
    corrective retry the other way is what stops an in-house model being
    reported as a permissions failure."""
    import urllib.error

    calls: list[str] = []

    def fake_post(base_url, api_key, payload, *, timeout, path="/chat/completions"):
        calls.append(path)
        if path == "/chat/completions":
            raise urllib.error.HTTPError(
                "u", 403, "Forbidden", {},  # type: ignore[arg-type]
                __import__("io").BytesIO(
                    b'{"error":{"message":"You are not allowed to sample from this model"}}'),
            )
        return {"data": [{"embedding": [0.0] * 768, "index": 0}], "usage": {}}

    monkeypatch.setattr(client, "_post", fake_post)
    out = client.probe(base_url="https://x/v1", api_key="k", model_name="acme-vec-v2")

    assert out["ok"] is True
    assert out["kind"] == "embedding"
    assert calls == ["/chat/completions", "/embeddings"]
    assert "other endpoint" in out["detail"]


def test_a_bad_key_is_NOT_retried_as_a_different_endpoint(monkeypatch):
    """The retry is only for signatures that mean *wrong endpoint*. Retrying a
    401 would double every failed call against a dead key and could still only
    fail — while making the log say we tried two things when one was wrong."""
    import urllib.error

    calls: list[str] = []

    def fake_post(base_url, api_key, payload, *, timeout, path="/chat/completions"):
        calls.append(path)
        raise urllib.error.HTTPError(
            "u", 401, "Unauthorized", {},  # type: ignore[arg-type]
            __import__("io").BytesIO(b'{"error":{"message":"Incorrect API key provided"}}'),
        )

    monkeypatch.setattr(client, "_post", fake_post)
    out = client.probe(base_url="https://x/v1", api_key="bad", model_name="gpt-4o-mini")

    assert out["ok"] is False
    assert calls == ["/chat/completions"]
    assert "key" in out["remediation"].lower()
