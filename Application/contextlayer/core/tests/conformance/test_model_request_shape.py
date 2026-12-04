"""What we send a model provider, and how we recover when it refuses a field.

Two OpenAI model families now disagree about the same request. The older ones
take `max_tokens` and any `temperature`; the newer reasoning models reject
`max_tokens` in favour of `max_completion_tokens`, and reject any `temperature`
other than the default. A single static payload cannot satisfy both, and a
hardcoded list of which models are which is stale the week after it is written.

So two rules:

* **The liveness probe sends the minimum** — a model and a message. Sampling and
  length caps are precisely the fields providers disagree about, and a probe
  that carries them fails against a perfectly good endpoint and reports it
  `unreachable`. That is a false negative on the only question the probe exists
  to answer.

* **A real completion adapts from the provider's own error.** `error.param`
  names the offending field; the correction is derived from that answer rather
  than guessed from the model name.
"""
from __future__ import annotations

import inspect
import json

import pytest

from app.model import client
from app.model.client import _PARAM_CORRECTIONS, _rejected_param


def test_probe_sends_no_sampling_or_length_parameters():
    """Read from the source, because the payload is the contract.

    An assertion on behaviour would need a live provider; an assertion on the
    literal payload catches the regression that matters — somebody adding a
    `temperature` back for determinism and breaking every reasoning model.

    Checked across the WHOLE function rather than one payload literal: the probe
    now builds two of them, one per endpoint, and a rule that inspected only the
    first would stop covering the second the moment it was added.
    """
    src = inspect.getsource(client.probe)

    assert '"messages"' in src, "the chat probe must still send a message"
    assert '"input"' in src, "the embedding probe must send `input`, not `messages`"

    for forbidden in ("max_tokens", "temperature", "top_p", "max_completion_tokens"):
        assert f'"{forbidden}"' not in src, (
            f"The probe sends {forbidden!r}. Sampling and length caps are exactly what "
            "providers disagree about — carrying them makes a working endpoint report as "
            "unreachable."
        )


def test_the_probe_chooses_its_endpoint_by_model_kind():
    """The regression this file exists to prevent, in its newest form.

    An embedding model probed with a chat payload returns a 403 that reads as a
    billing problem, and the route writes `unreachable` — which is enough to
    stop indexing, because slot resolution requires `active`.
    """
    src = inspect.getsource(client.probe)
    assert "/embeddings" in src
    assert "is_embedding_model" in src


@pytest.mark.parametrize(
    "detail,expected",
    [
        # OpenAI, structured — the case reported from the UI.
        (
            json.dumps(
                {
                    "error": {
                        "message": "Unsupported parameter: 'max_tokens' is not supported with "
                        "this model. Use 'max_completion_tokens' instead.",
                        "param": "max_tokens",
                        "code": "unsupported_parameter",
                    }
                }
            ),
            "max_tokens",
        ),
        (
            json.dumps({"error": {"message": "does not support 0", "param": "temperature"}}),
            "temperature",
        ),
        # Self-hosted OpenAI-compatible servers often send a message and no
        # `param`, so the message is scanned as a fallback.
        (
            json.dumps({"error": {"message": "max_tokens is not supported here"}}),
            "max_tokens",
        ),
        # Not a parameter problem at all.
        (json.dumps({"error": {"message": "no such model", "param": "model"}}), "model"),
        (json.dumps({"error": {"message": "rate limited"}}), None),
        ("upstream connect error - not JSON", None),
    ],
)
def test_rejected_param_is_read_from_the_providers_own_error(detail, expected):
    assert _rejected_param(detail) == expected


def test_only_known_parameters_are_ever_corrected():
    """`model` must never be stripped and retried.

    A `model_not_found` error names `model`, and `model` is in the payload — so
    a guard written as "is it in the payload?" would remove it and send a
    request with no model, turning a clear error into a baffling one. The guard
    is the corrections table.
    """
    assert "model" not in _PARAM_CORRECTIONS
    assert "messages" not in _PARAM_CORRECTIONS

    src = inspect.getsource(client._post_adaptive)
    assert "rejected not in _PARAM_CORRECTIONS" in src, (
        "The retry guard must test the corrections table. Testing the payload alone lets "
        "`model` be stripped."
    )


def test_max_tokens_renames_and_temperature_drops():
    """The two corrections, stated. A rename keeps the intent; a drop cannot."""
    assert _PARAM_CORRECTIONS["max_tokens"] == "max_completion_tokens"
    # There is no equivalent to rename `temperature` to on a reasoning model,
    # so it is dropped and the provider default applies. Silently substituting
    # a different sampling setting would be worse than running at the default.
    assert _PARAM_CORRECTIONS["temperature"] is None


def test_each_parameter_is_corrected_at_most_once():
    """A loop that strips fields until something works eventually sends a
    request nobody intended and reports it as success.

    This used to be enforced as "exactly one retry, never a loop". That bound
    was too tight and had a measured cost: providers reject parameters ONE AT A
    TIME, and gpt-5-mini rejects two —

        max_tokens + temperature            -> 400 param=max_tokens
        max_completion_tokens + temperature -> 400 param=temperature
        max_completion_tokens               -> 200

    — so the one-shot version could never reach a model that works, and the
    ontology stage reported "the model degraded" for a healthy endpoint.

    The safety property is unchanged and is now carried by two invariants that
    are what actually prevent a runaway, rather than by a retry count:

      * only names in `_PARAM_CORRECTIONS` are ever touched, so a
        `model_not_found` error naming `model` is re-raised rather than
        answered by sending a request with no model;
      * each name is corrected at most once, so the loop cannot revisit a
        field and is bounded by the size of the table.
    """
    src = inspect.getsource(client._post_adaptive)

    # The bound: a name is never corrected twice.
    assert "already" in src, (
        "The loop must track which parameters it has already corrected, or it "
        "can revisit one and never terminate."
    )
    assert "rejected in already" in " ".join(src.split()), (
        "Expected an explicit guard that refuses to correct the same parameter "
        "a second time."
    )
    # The allow-list: only known parameters, never whatever the error names.
    assert "_PARAM_CORRECTIONS" in src, (
        "Corrections must be constrained to the table, so an error naming "
        "`model` cannot strip the model."
    )


def test_the_correction_table_is_small_enough_to_bound_the_loop():
    """The loop terminates because the table is finite and names are consumed.

    Asserted rather than assumed: the bound is `len(_PARAM_CORRECTIONS)`, so a
    table that grew without limit would quietly restore the unbounded-retry
    behaviour the guard above exists to prevent.
    """
    assert len(client._PARAM_CORRECTIONS) <= 12, (
        "The corrections table bounds the retry loop; keep it small and "
        "deliberate."
    )
