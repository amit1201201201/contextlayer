"""Two kinds of 429 arrive as the same status code and need opposite handling.

A burst limit is transient: wait a moment and the same request succeeds. A
SPENT ALLOWANCE is not: it comes back when a clock rolls over or somebody adds
credit, and retrying it is four guaranteed failures.

Both were being retried four times, which cost fifteen seconds per call and
reported the same sentence for either case:

    HTTPError: HTTP Error 429: Too Many Requests after 4 retries

Eight documents summarised in sequence therefore spent two minutes waiting for
a number that could not change, and told the operator the provider was busy
when the truth was:

    Rate limit exceeded: free-models-per-day.
    Add 10 credits to unlock 1000 free model requests per day
    X-RateLimit-Limit: 50   X-RateLimit-Remaining: 0

Those two readings lead to opposite actions -- "try again shortly" versus "go
to the billing page or come back tomorrow" -- and the provider had said which
in the body all along.
"""

from __future__ import annotations

import io
import urllib.error
from email.message import Message

from app.model.client import _quota_is_spent, _reset_at

#: The body OpenRouter actually returned, kept verbatim. A paraphrase would
#: test the paraphrase.
DAILY_CAP = (
    '{"error":{"message":"Rate limit exceeded: free-models-per-day. Add 10 '
    'credits to unlock 1000 free model requests per day","code":429,'
    '"metadata":{"headers":{"X-RateLimit-Limit":"50",'
    '"X-RateLimit-Remaining":"0","X-RateLimit-Reset":"1787961600000"},'
    '"limit_source":"openrouter_free_tier_daily",'
    '"remedy_hint":"Wait for the daily reset (see X-RateLimit-Reset), or '
    'purchase credits to raise your free-model limit"}}}'
)


def _err(body: str = "", headers: dict[str, str] | None = None):
    head = Message()
    for key, value in (headers or {}).items():
        head[key] = value
    return urllib.error.HTTPError(
        "http://provider/v1/chat", 429, "Too Many Requests",
        head, io.BytesIO(body.encode()),
    )


# --------------------------------------------------------------------------- #
# Spent -- do not retry
# --------------------------------------------------------------------------- #

def test_the_daily_cap_is_recognised_as_spent():
    spent, remedy = _quota_is_spent(_err(DAILY_CAP), DAILY_CAP)
    assert spent is True
    # The provider's own words reach the operator, not a paraphrase.
    assert "free-models-per-day" in remedy
    assert "credits" in remedy


def test_a_countdown_to_zero_is_spent_even_with_no_body():
    """`X-RateLimit-Remaining: 0` is the provider counting down to nothing.
    It needs no explanation to be conclusive."""
    exc = _err("", {"X-RateLimit-Remaining": "0",
                    "X-RateLimit-Reset": "1787961600"})
    spent, remedy = _quota_is_spent(exc, "")
    assert spent is True
    assert "resets at" in remedy


def test_the_reset_time_is_reported_so_the_wait_is_knowable():
    """"Try later" is not actionable. "Resets at 00:00 UTC" is."""
    assert "2026-08-29 00:00 UTC" in _reset_at(_err(DAILY_CAP), DAILY_CAP)


def test_milliseconds_and_seconds_both_decode():
    """`X-RateLimit-Reset` is seconds at one provider and milliseconds at
    another. OpenRouter sends milliseconds, nested in the body rather than as
    a real header. The magnitude disambiguates."""
    as_ms = _reset_at(_err("", {"X-RateLimit-Reset": "1787961600000"}), "")
    as_sec = _reset_at(_err("", {"X-RateLimit-Reset": "1787961600"}), "")
    assert as_ms == as_sec
    assert "00:00 UTC" in as_ms


def test_the_header_is_found_inside_the_body_when_it_is_not_a_real_header():
    """OpenRouter nests them under `metadata.headers`, so a reader that only
    looks at `exc.headers` finds nothing and reports no reset time."""
    exc = _err(DAILY_CAP)          # deliberately NO real headers
    assert not exc.headers.get("X-RateLimit-Remaining")
    spent, _ = _quota_is_spent(exc, DAILY_CAP)
    assert spent is True


# --------------------------------------------------------------------------- #
# Busy -- keep retrying
# --------------------------------------------------------------------------- #

def test_a_burst_limit_is_not_spent():
    """The case the retry loop exists for. Treating this as spent would turn a
    one-second delay into a failed build."""
    body = '{"error":{"message":"Too many requests, please slow down","code":429}}'
    spent, _ = _quota_is_spent(_err(body, {"Retry-After": "3"}), body)
    assert spent is False


def test_a_bare_429_is_waited_out_not_given_up_on():
    """When the provider says nothing either way, waiting is the safer guess:
    a burst limit retried costs a small delay, and an allowance wrongly
    retried costs the same small delay."""
    spent, _ = _quota_is_spent(_err(""), "")
    assert spent is False


def test_remaining_still_has_room():
    exc = _err("", {"X-RateLimit-Remaining": "17"})
    spent, _ = _quota_is_spent(exc, "")
    assert spent is False


def test_a_malformed_remaining_does_not_decide_anything():
    """A header that cannot be read is not evidence of exhaustion."""
    exc = _err("", {"X-RateLimit-Remaining": "lots"})
    spent, _ = _quota_is_spent(exc, "")
    assert spent is False


# --------------------------------------------------------------------------- #
# The loop honours the distinction
# --------------------------------------------------------------------------- #

def test_the_retry_loop_gives_up_immediately_on_a_spent_allowance():
    """Asserted on the source because the alternative is a test that sleeps
    fifteen seconds to prove it no longer sleeps fifteen seconds."""
    import inspect

    from app.model import client

    src = inspect.getsource(client)
    assert "spent, remedy = _quota_is_spent(exc, detail)" in src
    # The body must be read BEFORE the retry decision -- it used to be read
    # only after the retries were spent, the one moment it cannot change the
    # outcome.
    body_read = src.index("detail = _body_of(exc)")
    first_retry = src.index("if throttles < _MAX_THROTTLE_RETRIES")
    assert body_read < first_retry, (
        "the error body is still read after the retries, where it can no "
        "longer affect whether they happen"
    )
