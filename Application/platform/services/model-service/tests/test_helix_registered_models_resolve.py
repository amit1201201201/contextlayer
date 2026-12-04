"""A model registered through Helix must resolve its key here too.

`platform_model_registry` is one table three products write, and they do not
agree on where the key goes: this service and AgentCore fill
`api_key_secret_ref` (a Key Vault name), Helix fills `credential_ref` (a
pointer to a wrapped envelope). Only the first was read, so seven of the
estate's thirteen models resolved to an empty api_key and died at the provider
with "Missing credentials -- set OPENAI_API_KEY", while answering perfectly
inside Helix.

These cover the decoder specifically, because its failure mode is the
dangerous one: returning "" instead of raising turns a missing key into a
provider error three layers away from the cause, which is exactly how the
original defect stayed hidden.
"""
import base64
import json

import pytest

from app.services.registry_service import _decode_helix_envelope


def _dev_envelope(payload: dict) -> bytes:
    return b"dev:" + base64.urlsafe_b64encode(json.dumps(payload).encode())


def test_dev_envelope_yields_the_api_key():
    env = _dev_envelope({"api_key": "sk-test-123"})
    assert _decode_helix_envelope(env, "vault://model:x/1") == "sk-test-123"


@pytest.mark.parametrize(
    ("envelope", "because"),
    [
        (None, "no row in helix_connection_credentials"),
        (b"garbage:zzz", "an envelope format nothing here understands"),
        (_dev_envelope({"username": "u"}), "an envelope carrying no api_key"),
        (b"fernet:xxx", "wrapped with Helix's KEK, which this service lacks"),
    ],
)
def test_a_key_that_cannot_be_read_raises_rather_than_returning_empty(envelope, because):
    # RAISING IS THE POINT. An empty string is indistinguishable from
    # "this endpoint needs no key" (Ollama, vLLM, NVIDIA NIM through
    # openai_compatible are all legitimately key-less), so swallowing the
    # failure here would report the wrong cause at the provider.
    with pytest.raises(RuntimeError):
        _decode_helix_envelope(envelope, "vault://model:x/1")
    assert because  # documents the case in the failure output
