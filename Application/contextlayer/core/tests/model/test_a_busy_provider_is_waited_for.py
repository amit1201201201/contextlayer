"""A provider saying "not now" is waited for, not given up on.

`_post_adaptive` retried exactly one thing: an HTTP 400 naming a parameter
it knew how to correct. Every other status raised on the first response, which
put a rate limit in the same category as a malformed request.

What that looked like from the outside was an answer reading

    "The governed inputs were prepared, but the answer model did not respond,
     so nothing was inferred. Reason: HTTP Error 429: Too Many Requests."

— honest, and useless, for a question that would have been answered a second
later. An entire accuracy run over this product was ungradeable for the same
reason: every question came back throttled, and a product that was working
looked broken because the provider was briefly busy.

The distinction this file defends is between *the request was wrong* and *the
provider is busy*. Only the first justifies giving up.
"""
from __future__ import annotations

import urllib.error

import pytest

from app.model import client


class _Boom(urllib.error.HTTPError):
    """An HTTPError with controllable status and headers."""

    def __init__(self, code: int, headers: dict[str, str] | None = None):
        super().__init__("https://api.test/v1", code, "boom", headers or {}, None)


@pytest.fixture()
def no_sleep(monkeypatch):
    """The waits are real seconds. Recorded, never served."""
    slept: list[float] = []
    monkeypatch.setattr(client.time, "sleep", lambda s: slept.append(s))
    return slept


def _posts(monkeypatch, *outcomes):
    """Queue one outcome per call: an exception to raise, or a body to return."""
    calls = {"n": 0}

    def fake(*_a, **_k):
        i = calls["n"]
        calls["n"] += 1
        out = outcomes[min(i, len(outcomes) - 1)]
        if isinstance(out, Exception):
            raise out
        return out

    monkeypatch.setattr(client, "_post", fake)
    return calls


class TestItWaits:
    def test_a_429_is_retried_and_then_succeeds(self, monkeypatch, no_sleep):
        """The whole point: one throttle must not cost the user their answer."""
        calls = _posts(monkeypatch, _Boom(429), {"ok": True})
        out = client._post_adaptive("https://api.test/v1", "k", {"model": "m"}, timeout=5)
        assert out == {"ok": True}
        assert calls["n"] == 2, "it did not try again"
        assert no_sleep, "it retried instantly, which is what got us rate limited"

    def test_it_backs_off_rather_than_hammering(self, monkeypatch, no_sleep):
        """Growing waits. A tight loop against a rate limiter earns a longer
        ban, so retrying immediately is worse than not retrying."""
        _posts(monkeypatch, _Boom(429), _Boom(429), _Boom(429), {"ok": True})
        client._post_adaptive("https://api.test/v1", "k", {"model": "m"}, timeout=5)
        assert no_sleep == sorted(no_sleep), f"waits do not grow: {no_sleep}"
        assert len(no_sleep) == 3

    def test_retry_after_wins_over_our_guess(self, monkeypatch, no_sleep):
        """The provider knows when its window resets; we are guessing."""
        _posts(monkeypatch, _Boom(429, {"Retry-After": "7"}), {"ok": True})
        client._post_adaptive("https://api.test/v1", "k", {"model": "m"}, timeout=5)
        assert no_sleep == [7.0]

    def test_a_nonsense_retry_after_falls_back(self, monkeypatch, no_sleep):
        """An HTTP-date `Retry-After` is valid and unparsed here. It must fall
        back to the curve, not crash the call it was meant to rescue."""
        _posts(monkeypatch, _Boom(429, {"Retry-After": "Wed, 21 Oct 2026 07:28:00 GMT"}),
               {"ok": True})
        client._post_adaptive("https://api.test/v1", "k", {"model": "m"}, timeout=5)
        assert no_sleep == [1.0]

    def test_a_long_retry_after_is_capped(self, monkeypatch, no_sleep):
        """A provider asking for an hour is not worth holding a request open."""
        _posts(monkeypatch, _Boom(429, {"Retry-After": "3600"}), {"ok": True})
        client._post_adaptive("https://api.test/v1", "k", {"model": "m"}, timeout=5)
        assert no_sleep == [30.0]

    def test_a_gateway_error_is_transient_too(self, monkeypatch, no_sleep):
        """503 from a proxy in front of the provider is not a bad request."""
        calls = _posts(monkeypatch, _Boom(503), {"ok": True})
        client._post_adaptive("https://api.test/v1", "k", {"model": "m"}, timeout=5)
        assert calls["n"] == 2


class TestItGivesUpWhenItShould:
    def test_a_permanent_throttle_eventually_raises(self, monkeypatch, no_sleep):
        """An exhausted quota is not waited out forever. It fails in about a
        minute, so the user gets an answer -- even a bad-news one."""
        calls = _posts(monkeypatch, _Boom(429))
        with pytest.raises(urllib.error.HTTPError):
            client._post_adaptive("https://api.test/v1", "k", {"model": "m"}, timeout=5)
        assert calls["n"] == client._MAX_THROTTLE_RETRIES + 1

    def test_a_bad_key_is_not_retried(self, monkeypatch, no_sleep):
        """401 will be 401 next time. Retrying a permanent error turns an
        instant, legible failure into a slow one."""
        calls = _posts(monkeypatch, _Boom(401))
        with pytest.raises(urllib.error.HTTPError):
            client._post_adaptive("https://api.test/v1", "k", {"model": "m"}, timeout=5)
        assert calls["n"] == 1
        assert not no_sleep

    def test_the_400_parameter_correction_still_works(self, monkeypatch, no_sleep):
        """The behaviour that was already here, asserted so the new branch
        cannot have swallowed it: a refused parameter is corrected and retried,
        and that path must not be treated as a throttle."""
        detail = b'{"error":{"param":"max_tokens","message":"unsupported"}}'

        class _Param(urllib.error.HTTPError):
            def __init__(self):
                super().__init__("u", 400, "bad", {}, None)

            def read(self):
                return detail

        calls = _posts(monkeypatch, _Param(), {"ok": True})
        out = client._post_adaptive(
            "https://api.test/v1", "k", {"model": "m", "max_tokens": 10}, timeout=5)
        assert out["ok"] is True
        assert calls["n"] == 2
        assert not no_sleep, "a parameter correction is not a throttle; it must not wait"


class TestASocketTransientIsWaitedForToo:
    """A dropped socket is the same event as a 503, minus the status code.

    The retry arm keyed on `exc.code`, so it could only ever see a failure the
    provider had described in a response. A read timeout describes itself by
    saying nothing at all, and went straight out of the loop on the first
    occurrence.

    Measured, not imagined: one `TimeoutError: The read operation timed out` on
    a single planner call left the Playground's thinking indicator spinning
    past a four-minute budget, and the accuracy suite scored a working product
    as a failed question.
    """

    def test_a_read_timeout_is_retried_rather_than_raised(self, monkeypatch, no_sleep):
        _posts(monkeypatch, TimeoutError("The read operation timed out"), {"ok": True})
        assert client._post_adaptive("https://api.test/v1", "k", {}, timeout=5) == {"ok": True}
        assert no_sleep == [1.0]

    def test_a_refused_connection_is_retried(self, monkeypatch, no_sleep):
        _posts(monkeypatch, urllib.error.URLError("connection refused"), {"ok": True})
        assert client._post_adaptive("https://api.test/v1", "k", {}, timeout=5) == {"ok": True}

    def test_it_gives_up_after_the_same_bounded_number_of_attempts(self, monkeypatch, no_sleep):
        _posts(monkeypatch, TimeoutError("The read operation timed out"))
        with pytest.raises(TimeoutError):
            client._post_adaptive("https://api.test/v1", "k", {}, timeout=5)
        assert len(no_sleep) == client._MAX_THROTTLE_RETRIES

    def test_a_status_carrying_failure_still_takes_the_status_path(self, monkeypatch, no_sleep):
        """ORDER REGRESSION.

        `HTTPError` subclasses `URLError` subclasses `OSError`. Put the socket
        arm above the status arm and it swallows every 429 -- taking the
        provider's own message, and so the credits diagnostic, with it. This
        asserts a 429 still ends as an HTTPError carrying its body.
        """
        _posts(monkeypatch, _Boom(429))
        with pytest.raises(urllib.error.HTTPError) as caught:
            client._post_adaptive("https://api.test/v1", "k", {}, timeout=5)
        assert caught.value.code == 429
