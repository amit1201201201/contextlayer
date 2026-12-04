"""The one place Helix talks to a language model.

Every LLM-assisted step in the platform goes through here, which buys three
things that are hard to retrofit:

* **One seam to swap.** A model is repointed in the catalogue, not in code.
* **Token accounting in one place**, so cost attribution is not a per-call
  discipline that decays.
* **A documented degradation on every call.** `complete()` returns a result
  that says whether a model answered or whether the deterministic fallback did.
  Nothing in the platform hard-requires a model — a flow that becomes
  undemonstrable the moment a key expires is not a product.

The wire is OpenAI's `/v1/chat/completions`, because every provider worth
supporting speaks it. Where they differ is the base URL and the key.
"""
from __future__ import annotations

import json
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from typing import Any

from ..db.types import EMBEDDING_COLUMNS


@dataclass
class Completion:
    """What came back, and **who produced it**.

    `by_model` is the field that matters: a caller must be able to tell a real
    answer from a fallback, because presenting a scripted default as a model's
    reasoning is how a demo silently stops being one.
    """

    text: str
    by_model: bool
    model_name: str | None = None
    #: THE MODEL THAT ACTUALLY ANSWERED, when it was not the one asked for.
    #: A fallback chain exists precisely so the served model may differ from
    #: the requested one; without this the ledger bills every fallback to the
    #: primary. NULL/None means "the primary answered", so the common case
    #: costs nothing to record.
    served_by: str | None = None
    prompt_tokens: int = 0
    completion_tokens: int = 0
    latency_ms: int = 0
    fallback_reason: str | None = None
    raw: dict[str, Any] = field(default_factory=dict)


#: Model names that are embedding models. Matched case-insensitively as
#: substrings, because a deployment is routinely named
#: `prod-text-embedding-3-small-eastus` and an exact list would miss it.
_EMBEDDING_HINTS = (
    "embedding", "embed", "text-embedding", "bge-", "gte-", "e5-",
    "voyage", "nomic-embed", "mxbai-embed", "all-minilm",
)


def is_embedding_model(model_name: str | None) -> bool:
    """Whether this name denotes an embedding model.

    A name test rather than a capability lookup, because the operator types the
    model name into a free-text field — a deployment can be called anything, and
    the registration has no reliable declaration of kind to read.
    """
    return any(h in (model_name or "").lower() for h in _EMBEDDING_HINTS)


def probe(*, base_url: str | None, api_key: str | None, model_name: str,
          timeout: int = 20) -> dict[str, Any]:
    """Call the endpoint once, minimally, to see whether it answers.

    Deliberately a real call rather than a `/models` listing: a key can list
    models it is not entitled to invoke, so listing proves less than the one
    thing the platform actually needs to know.

    **The call has to match the kind of model.** An embedding model cannot be
    sampled, and asking one to complete a sentence returns OpenAI's *"You are
    not allowed to sample from this model"* — a 403 that reads exactly like a
    billing problem and is nothing of the sort. Probing every registration with
    a chat payload therefore marked every correctly-configured embedding model
    `unreachable`, and because slot resolution requires `active`, testing an
    embedding model was enough to stop indexing working.
    """
    # NO ENDPOINT IS AN ANSWER, NOT A CRASH. `chat()` below already guards this
    # exact pair; `probe` did not, and `_post` does `base_url.rstrip("/")` on
    # the first line, so a registration with no endpoint came back as
    #
    #     AttributeError: 'NoneType' object has no attribute 'rstrip'
    #
    # stored verbatim in `last_test_detail` for a person to read. Models
    # onboarded in Agent Fabric carry no `base_url` at all — the provider's
    # endpoint is implied by the provider there — so every one of them failed
    # this way the first time anybody pressed Test.
    if not base_url:
        return {
            "ok": False, "kind": "unknown", "latency_ms": 0,
            "detail": "No endpoint is recorded for this model, so there is "
                      "nothing to call.",
        }

    started = time.perf_counter()
    embedding = is_embedding_model(model_name)

    def _elapsed() -> int:
        return int((time.perf_counter() - started) * 1000)

    def _probe_chat() -> dict[str, Any]:
        # **The minimum that can possibly answer: a model and a message.**
        #
        # Nothing else is sent. Sampling and length caps are exactly the fields
        # providers disagree about — OpenAI's newer models reject `max_tokens`
        # in favour of `max_completion_tokens`, and reject any `temperature`
        # other than the default. A liveness probe that carries them fails on a
        # perfectly good endpoint and reports it as unreachable, which is a
        # false negative on the one question this call exists to answer.
        #
        # The reply is one word, so the absence of a cap costs nothing.
        body = _post(
            base_url, api_key,
            {"model": model_name,
             "messages": [{"role": "user", "content": "Reply with the single word: ready"}]},
            timeout=timeout,
        )
        return {
            "ok": True, "kind": "chat",
            "detail": f"answered in {_elapsed()}ms: {_text_of(body)[:60]!r}",
            "latency_ms": _elapsed(), "usage": body.get("usage", {}),
        }

    def _probe_embedding() -> dict[str, Any]:
        body = _post(
            base_url, api_key, {"model": model_name, "input": "ready"},
            timeout=timeout, path="/embeddings",
        )
        vec = ((body.get("data") or [{}])[0]).get("embedding") or []
        return {
            "ok": True, "kind": "embedding",
            # The DIMENSION is the useful fact, not a latency figure: two models
            # do not share a vector space, so a swap that changes this width
            # invalidates every vector already stored.
            "detail": f"answered in {_elapsed()}ms: {len(vec)}-dimensional vector",
            "latency_ms": _elapsed(), "dimensions": len(vec),
            "usage": body.get("usage", {}),
        }

    try:
        return _probe_embedding() if embedding else _probe_chat()
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")[:300]
        # One corrective retry, the other way round. A name the hint list does
        # not recognise — `acme-vec-v2` — would otherwise be reported as a
        # permissions failure when it is simply the wrong endpoint. Only for the
        # signatures that actually mean "wrong endpoint for this model"; a real
        # 401 is never retried as something else.
        wrong_endpoint = (
            "not allowed to sample" in detail
            or "does not support" in detail.lower()
            or ("this is not a chat model" in detail.lower())
        )
        if wrong_endpoint:
            try:
                out = _probe_embedding() if not embedding else _probe_chat()
                out["detail"] += (
                    "  (probed as "
                    f"{'an embedding' if not embedding else 'a chat'} model — the "
                    "first attempt used the other endpoint)"
                )
                return out
            except Exception:  # noqa: BLE001
                pass
        return {
            "ok": False,
            "detail": f"HTTP {exc.code}: {detail}",
            "remediation": _remediation(exc.code, detail),
            "latency_ms": _elapsed(),
        }
    except Exception as exc:  # noqa: BLE001
        return {
            "ok": False,
            "detail": f"{type(exc).__name__}: {exc}",
            "remediation": (
                "The endpoint could not be reached. Check the base URL and whether this "
                "deployment's egress is allowed to reach the provider."
            ),
            "latency_ms": _elapsed(),
        }


def _chain(primary: str, fallbacks: "list[str] | None") -> list[str]:
    """The primary first, then the understudies, each named once.

    Order IS the preference, so this preserves it and de-duplicates rather
    than sorting. A name repeated later in the list would spend a fallback
    slot re-asking a model that already declined.
    """
    seen: set[str] = set()
    out: list[str] = []
    for name in [primary, *(fallbacks or [])]:
        key = (name or "").strip()
        if key and key.lower() not in seen:
            seen.add(key.lower())
            out.append(key)
    return out


def _same_model(served: str, asked: str | None) -> bool:
    """Did the primary answer after all?

    A provider may echo the id back in a slightly different form -- a suffix
    dropped, different case -- and reporting a fallback that did not happen is
    worse than reporting none: it would send somebody looking for an outage
    that never occurred.
    """
    a, b = served.strip().lower(), (asked or "").strip().lower()
    if not b:
        return False
    return a == b or a.split(":")[0] == b.split(":")[0]


def complete(
    *,
    base_url: str | None,
    api_key: str | None,
    model_name: str | None,
    prompt: str,
    system: str | None = None,
    fallback: str,
    # 4000, not 900. A REASONING model spends part of this budget thinking
    # before it writes anything, and gpt-5-mini measured on this estate burned
    # all 900 on reasoning and returned an empty string -- which the caller
    # then read as "nothing to propose". The floor has to clear the thinking,
    # not merely the answer.
    max_tokens: int = 4000,
    temperature: float = 0.2,
    timeout: int = 60,
    #: Models to try, in order, if this one cannot answer. Sent as OpenRouter's
    #: `models` array, which fails over INSIDE ONE REQUEST -- no client retry,
    #: no second round trip. Ignored by a provider that does not know the
    #: field, which is why it is safe to send unconditionally: an unknown
    #: top-level key is not an error on the OpenAI wire.
    fallbacks: "list[str] | None" = None,
) -> Completion:
    """Ask a model, or return the fallback **saying that is what happened**.

    `fallback` is required, not optional. A caller that cannot describe what it
    would do without a model has not thought about the case where there is no
    model — and that case is a Tuesday, not an edge condition.
    """
    if not (base_url and model_name):
        return Completion(
            text=fallback,
            by_model=False,
            fallback_reason="No model is bound to this task slot.",
        )

    started = time.perf_counter()
    messages = ([{"role": "system", "content": system}] if system else []) + [
        {"role": "user", "content": prompt}
    ]
    try:
        body = _post_adaptive(
            base_url,
            api_key,
            {
                "model": model_name,
                "messages": messages,
                "max_tokens": max_tokens,
                "temperature": temperature,
                # BOTH `model` AND `models` ARE SENT. The array is the routing
                # instruction; the string is what every other provider reads,
                # and dropping it would break them all to please one.
                **({"models": _chain(model_name, fallbacks)} if fallbacks else {}),
            },
            timeout=timeout,
        )
        usage = body.get("usage", {}) or {}
        text = _text_of(body)

        # A REASONING MODEL THAT SPENT THE WHOLE BUDGET THINKING RETURNS
        # NOTHING, AND THAT IS NOT AN EMPTY ANSWER.
        #
        # Verified against gpt-5-mini on this estate: at a 900-token ceiling it
        # reports finish_reason='length', completion_tokens=900 of which 900
        # are reasoning_tokens, and `content` is the empty string. At 4000 the
        # same prompt returns a full proposal set.
        #
        # Without this check the empty string parses cleanly as "the engine
        # proposed nothing", which is indistinguishable from a correct verdict
        # that the estate needs no new concepts — so a truncated call looked
        # like a considered answer, on every pass, for the whole build.
        finish = ((body.get("choices") or [{}])[0] or {}).get("finish_reason")
        if not text.strip() and finish == "length":
            reasoning = (usage.get("completion_tokens_details") or {}).get(
                "reasoning_tokens"
            )
            raise RuntimeError(
                f"The model returned no content: it hit the "
                f"{max_tokens}-token ceiling"
                + (f" with {reasoning} of them spent reasoning" if reasoning else "")
                + ". Raise the budget for this slot — an empty answer here is "
                "truncation, not a finding."
            )

        # WHO ACTUALLY ANSWERED. With a `models` array the response's own
        # `model` field names the one that served, which is the only place
        # that fact exists -- the request cannot know it, because choosing is
        # what the array delegated. Recorded only when it DIFFERS, so the
        # common case stays NULL and "which calls fell back?" is one predicate.
        served = str(body.get("model") or "").strip() or None
        if served and _same_model(served, model_name):
            served = None

        return Completion(
            text=text,
            by_model=True,
            model_name=model_name,
            served_by=served,
            prompt_tokens=usage.get("prompt_tokens", 0),
            completion_tokens=usage.get("completion_tokens", 0),
            latency_ms=int((time.perf_counter() - started) * 1000),
            raw=body,
        )
    except Exception as exc:  # noqa: BLE001
        # Degrade, never raise. A model outage must not take a build flow with
        # it — the work continues, plainer, and says so.
        return Completion(
            text=fallback,
            by_model=False,
            model_name=model_name,
            latency_ms=int((time.perf_counter() - started) * 1000),
            fallback_reason=f"{type(exc).__name__}: {str(exc)[:200]}",
        )


#: Parameters a provider may reject, and what to do about it. Keyed on the
#: parameter the PROVIDER names in its own error, never on a model name.
#:
#: A hardcoded list of "which models are reasoning models" is stale the week
#: after it is written, and this platform's whole stance is against baked-in
#: vocabularies. The provider already tells us precisely which field it refused
#: and why — `error.param` — so the correction is derived from the answer rather
#: than guessed from the question.
_PARAM_CORRECTIONS: dict[str, str | None] = {
    # OpenAI's newer models renamed it. Same meaning, different key.
    "max_tokens": "max_completion_tokens",
    # Reasoning models accept only the default; there is no equivalent to
    # rename to, so it is dropped and the request runs at the provider default.
    "temperature": None,
    "top_p": None,
    "frequency_penalty": None,
    "presence_penalty": None,
}


def _rejected_param(detail: str) -> str | None:
    """The parameter a 400 complained about, from the provider's own envelope.

    Falls back to scanning the message text, because OpenAI-compatible servers
    vary in how completely they fill the error object — vLLM and Ollama often
    send a message and no `param`.
    """
    try:
        err = (json.loads(detail) or {}).get("error") or {}
        if err.get("param"):
            return str(err["param"])
        message = str(err.get("message") or "")
    except Exception:  # noqa: BLE001
        message = detail

    for name in _PARAM_CORRECTIONS:
        if name in message:
            return name
    return None


def _post_adaptive(
    base_url: str, api_key: str | None, payload: dict[str, Any], *, timeout: int
) -> dict[str, Any]:
    """POST, correcting each refused parameter at most once.

    **Bounded by the corrections table, not by a retry count.** The original
    version corrected exactly one parameter and then gave up, on the sound
    argument that *"a loop that keeps stripping fields until something works
    will eventually send a request nobody intended and report it as success."*
    That argument is about *unbounded* stripping, and the bound it chose was
    too tight: providers reject parameters one at a time, so a model that
    dislikes two of them can never be reached.

    `gpt-5-mini` is exactly that model, verified against the live API:

        max_tokens + temperature  -> 400, param=max_tokens
        max_completion_tokens + temperature -> 400, param=temperature
        max_completion_tokens     -> 200

    So the one-shot version failed on the second rejection, and the induction
    stage reported "the model degraded" for a model that works.

    The safety property is kept by two invariants, which are what actually
    prevent a runaway:

    * only names in `_PARAM_CORRECTIONS` are ever touched — so a
      `model_not_found` error, which names `model`, is still re-raised rather
      than answered by sending a request with no model;
    * each name is corrected **at most once**, so the loop cannot revisit a
      field and is bounded by the size of the table.

    Every correction is recorded in `_adapted`, so a caller can say *"this
    provider does not accept `temperature`"* instead of silently sending
    something other than what was asked for.
    """
    attempt = dict(payload)
    adapted: list[dict[str, Any]] = []
    already: set[str] = set()
    throttles = 0

    while True:
        try:
            body = _post(base_url, api_key, attempt, timeout=timeout)
            if adapted:
                body["_adapted"] = adapted
            return body
        except urllib.error.HTTPError as exc:
            # ---- TRANSIENT: WAIT, DO NOT GIVE UP -------------------------- #
            #
            # 429 and the 5xx family are the provider saying "not now", and
            # this loop used to treat them exactly as it treats a malformed
            # request: raise, once, immediately.
            #
            # What the user saw was a Playground answer reading "the answer
            # model did not respond, so nothing was inferred" -- honest, and
            # useless, for a question that would have been answered perfectly
            # a second later. A whole accuracy run was ungradeable for the
            # same reason: every question came back throttled and the product
            # looked broken when the provider was merely busy.
            #
            # `Retry-After` is honoured when the provider sends it, because a
            # provider that tells you when to come back has told you something
            # better than any backoff curve you can invent. The cap keeps a
            # genuinely exhausted quota from holding a request open forever.
            if exc.code in _TRANSIENT:
                # THE BODY IS READ ONCE, BEFORE ANY DECISION.
                #
                # It used to be read only after the retries were spent, which
                # is the one moment it can no longer change the outcome. It
                # says which kind of 429 this is, and the two kinds need
                # OPPOSITE handling.
                detail = _body_of(exc)
                spent, remedy = _quota_is_spent(exc, detail)

                # AN EXHAUSTED QUOTA IS NOT TRANSIENT, and retrying it is not
                # patience -- it is four guaranteed failures and fifteen
                # seconds, per call, on a limit that resets tomorrow:
                #
                #   Rate limit exceeded: free-models-per-day.
                #   X-RateLimit-Limit: 50  X-RateLimit-Remaining: 0
                #
                # Eight documents summarised in sequence spent two minutes
                # waiting for a number that could not change, and reported
                # "Too Many Requests after 4 retries" -- which reads as a busy
                # provider, not as a spent allowance somebody has to act on.
                if spent:
                    raise urllib.error.HTTPError(
                        exc.url, exc.code,
                        f"{exc.reason}: {remedy}", exc.headers, None,
                    ) from exc

                if throttles < _MAX_THROTTLE_RETRIES:
                    throttles += 1
                    time.sleep(_retry_delay(exc, throttles))
                    continue
                # OUT OF PATIENCE -- SAY WHY, IN THE PROVIDER'S OWN WORDS.
                #
                # "HTTP Error 429: Too Many Requests" was the entire diagnostic
                # an operator got, and it cannot distinguish the two cases that
                # need opposite responses: a burst limit clears in a minute,
                # an exhausted quota needs somebody to act on the account. The
                # provider says which in the body, and it was being discarded.
                raise urllib.error.HTTPError(
                    exc.url, exc.code,
                    f"{exc.reason} after {throttles} retries: {detail}"
                    if detail else f"{exc.reason} after {throttles} retries",
                    exc.headers, None,
                ) from exc
            if exc.code != 400:
                raise
            detail = exc.read().decode("utf-8", "replace")
            rejected = _rejected_param(detail)

            if (
                rejected is None
                or rejected not in _PARAM_CORRECTIONS
                or rejected not in attempt
                or rejected in already
            ):
                # Not a parameter problem, not one we can correct, or one we
                # have already corrected — so correcting again would loop. The
                # body has been consumed, so it is carried on the exception
                # rather than lost.
                raise urllib.error.HTTPError(
                    exc.url, exc.code, detail[:300], exc.headers, None
                ) from exc

            already.add(rejected)
            value = attempt.pop(rejected)
            replacement = _PARAM_CORRECTIONS.get(rejected)
            if replacement:
                attempt[replacement] = value
            adapted.append({
                "removed": rejected,
                "renamed_to": replacement,
                "why": "The provider refused this parameter; it was corrected and retried.",
            })
        except (TimeoutError, urllib.error.URLError, OSError) as exc:
            # ---- A TRANSIENT THAT CARRIES NO STATUS CODE ------------------ #
            #
            # A read timeout is the same event as a 503 -- the provider did not
            # serve this request and may well serve the next -- but it arrives
            # as a dropped socket instead of a response. The arm above never
            # sees it, so it used to propagate on the FIRST occurrence with no
            # wait and no second attempt.
            #
            # Measured: one `TimeoutError: The read operation timed out` on a
            # single planner call left the Playground's thinking indicator
            # spinning past a four-minute budget, and the accuracy suite scored
            # it as a failed question about a product that was working. A suite
            # one dropped socket away from a red result cannot grade anything,
            # because the grade moves for reasons the code under test did not
            # cause.
            #
            # ORDER MATTERS AND IS NOT COSMETIC. `HTTPError` is a subclass of
            # `URLError`, which is a subclass of `OSError`. Put this arm first
            # and it swallows every 429 as well, taking the credits diagnostic
            # and the `Retry-After` handling with it. It belongs after.
            if throttles >= _MAX_THROTTLE_RETRIES:
                raise
            throttles += 1
            time.sleep(_retry_delay(None, throttles))
            continue


#: Provider says "not now" -- worth waiting for. 429 is a rate limit; 500/502/
#: 503/504 are a provider hiccup or a gateway between us and it. None of them
#: means the request was wrong, which is the only thing that justifies giving up.
_TRANSIENT = frozenset({429, 500, 502, 503, 504})

#: Bounded, so an exhausted daily quota fails in about a minute rather than
#: holding a user's question open indefinitely.
_MAX_THROTTLE_RETRIES = 4


#: Words a provider uses when the allowance is SPENT rather than merely busy.
#: A burst limit clears by waiting a moment; these do not clear until a clock
#: rolls over or somebody pays, so retrying them is four guaranteed failures.
#: Matched on the body because that is where the distinction is stated -- the
#: status code is 429 either way.
_QUOTA_SPENT_PHRASES = (
    "per-day", "per day", "daily", "quota", "insufficient credit",
    "add credits", "purchase credits", "add 10 credits", "billing",
    "exceeded your current quota",
)


def _body_of(exc: urllib.error.HTTPError) -> str:
    """The error body, read at most once.

    `HTTPError` wraps a stream: a second `read()` returns empty. Everything
    that wants to look at the body has to share this one string.
    """
    try:
        return exc.read().decode("utf-8", "replace")[:600]
    except Exception:  # noqa: BLE001 -- the body is a courtesy, never required
        return ""


def _reset_at(exc: urllib.error.HTTPError, body: str) -> str:
    """When the allowance comes back, in words, or "" if the provider is silent.

    `X-RateLimit-Reset` arrives as an epoch in SECONDS or MILLISECONDS
    depending on the provider, and OpenRouter sends milliseconds nested in the
    JSON body rather than as a real header:

        "metadata": {"headers": {"X-RateLimit-Reset": "1787961600000"}}

    A number that large is not a plausible second-count, so the magnitude
    disambiguates without needing to know whose API it is.
    """
    import datetime as _dt  # noqa: PLC0415
    import re as _re  # noqa: PLC0415

    raw = None
    if exc.headers:
        raw = exc.headers.get("X-RateLimit-Reset")
    if not raw and body:
        found = _re.search(r'"X-RateLimit-Reset"\s*:\s*"?(\d+)"?', body)
        raw = found.group(1) if found else None
    if not raw:
        return ""
    try:
        stamp = float(str(raw).strip())
    except (TypeError, ValueError):
        return ""
    # Seconds since the epoch are ~1.7e9 today; milliseconds are ~1.7e12.
    if stamp > 1e11:
        stamp /= 1000.0
    try:
        when = _dt.datetime.fromtimestamp(stamp, _dt.timezone.utc)
    except (OverflowError, OSError, ValueError):
        return ""
    return f" The allowance resets at {when:%Y-%m-%d %H:%M} UTC."


def _quota_is_spent(exc: urllib.error.HTTPError, body: str) -> tuple[bool, str]:
    """Is this 429 "slow down" or "you are out"? The answer, and what to do.

    THESE NEED OPPOSITE HANDLING and arrive as the same status code. A burst
    limit is transient and worth waiting out. A spent allowance is not: it
    resets on a schedule or when somebody adds credit, and the only thing
    retrying achieves is to spend the caller's time reaching the same answer
    while making a permanent condition look like a hiccup.

    Two independent signals, either sufficient:

      * `X-RateLimit-Remaining: 0` -- the provider counting down to nothing.
      * the body naming a day, a quota or a payment.

    Deliberately does NOT treat a bare 429 as spent. When the provider says
    nothing either way, waiting is the safer guess -- a burst limit retried is
    a small delay, and an allowance wrongly retried is the same small delay.
    """
    import re as _re  # noqa: PLC0415

    remaining = exc.headers.get("X-RateLimit-Remaining") if exc.headers else None
    if remaining is None and body:
        found = _re.search(r'"X-RateLimit-Remaining"\s*:\s*"?(\d+)"?', body)
        remaining = found.group(1) if found else None

    counted_out = False
    if remaining is not None:
        try:
            counted_out = int(str(remaining).strip()) <= 0
        except (TypeError, ValueError):
            counted_out = False

    lowered = (body or "").lower()
    named = any(phrase in lowered for phrase in _QUOTA_SPENT_PHRASES)

    if not (counted_out or named):
        return False, ""

    # THE PROVIDER'S OWN REMEDY, PREFERRED OVER ANYTHING INVENTED HERE. It
    # knows what the account needs; a generic "try later" does not.
    remedy = ""
    hint = _re.search(r'"remedy_hint"\s*:\s*"([^"]{0,300})', body or "")
    message = _re.search(r'"message"\s*:\s*"([^"]{0,300})', body or "")
    if message:
        remedy = message.group(1)
    if hint:
        remedy = f"{remedy} {hint.group(1)}".strip() if remedy else hint.group(1)
    if not remedy:
        remedy = "the allowance on this API key is spent"
    return True, f"{remedy}{_reset_at(exc, body)}"


def _retry_delay(exc: urllib.error.HTTPError | None, attempt: int) -> float:
    """How long to wait before trying again, in seconds.

    The provider's own `Retry-After` wins whenever it sends one: it knows when
    the window resets and we are guessing. It comes as either a count of
    seconds or an HTTP date; only the numeric form is honoured here, because a
    date needs a clock agreement we do not have and guessing is what the
    fallback is for.
    """
    # A socket-level transient carries no response at all, so there is no
    # header to honour and the backoff curve is all we have.
    header = exc.headers.get("Retry-After") if exc is not None and exc.headers else None
    if header:
        try:
            return max(0.0, min(float(str(header).strip()), 30.0))
        except (TypeError, ValueError):
            pass
    # 1s, 2s, 4s, 8s. Enough to clear a per-minute burst limit without making
    # a interactive question feel hung.
    return float(2 ** (attempt - 1))


#: Azure OpenAI / AI Services hosts. Agent Fabric's form stores the bare
#: resource root there (its Azure SDK adds `/openai/deployments/<name>`); this
#: client speaks the plain OpenAI wire, which Azure serves only at `/openai/v1`.
_AZURE_HOSTS = (".openai.azure.com", ".cognitiveservices.azure.com", ".services.ai.azure.com")


def _wire_base(base_url: str) -> str:
    """`base_url` as this client must call it -- one row serves both products.

    Only a BARE Azure resource root is extended; any URL that already names a
    path (`/openai/v1`, a Foundry `/models` endpoint) is the operator's choice
    and is left exactly as given.
    """
    parts = urllib.parse.urlsplit(base_url)
    host = (parts.hostname or "").lower()
    if host.endswith(_AZURE_HOSTS) and not parts.path.strip("/"):
        return base_url.rstrip("/") + "/openai/v1"
    return base_url.rstrip("/")


def _post(base_url: str, api_key: str | None, payload: dict[str, Any], *, timeout: int,
          path: str = "/chat/completions") -> dict[str, Any]:
    """POST to an OpenAI-shaped endpoint.

    ``path`` exists because embeddings live at ``/embeddings`` and everything
    else about the call — auth header, the Anthropic version header, the error
    surface — is identical. A second transport function would be a second place
    for a provider quirk to be fixed only once.
    """
    url = _wire_base(base_url) + path
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            **({"Authorization": f"Bearer {api_key}"} if api_key else {}),
            # Anthropic's OpenAI-compatible surface wants its own version header
            # and ignores it elsewhere, so sending it unconditionally is safe
            # and saves a per-provider branch.
            "anthropic-version": "2023-06-01",
            # WITHOUT THIS, the request goes out as `Python-urllib/…` — a
            # signature Cloudflare's edge bans outright (error 1010) in front
            # of several providers, Groq included. The refusal arrives as an
            # HTTP 403 that reads exactly like a key-entitlement problem and
            # never reached the provider at all. A named product UA is what
            # every SDK sends and what the edges admit.
            "User-Agent": "helix-core/1.0 (model-probe)",
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _text_of(body: dict[str, Any]) -> str:
    try:
        return (body["choices"][0]["message"]["content"] or "").strip()
    except (KeyError, IndexError, TypeError):
        return ""


def _remediation(status: int, detail: str = "") -> str:
    # A 403 has two very different causes and one of them is ours. "Not allowed
    # to sample" means the wrong endpoint was used for the kind of model, not
    # that the key lacks entitlement — sending somebody to check their billing
    # for that costs them an afternoon.
    if status == 403 and "not allowed to sample" in detail:
        return (
            "This looks like an embedding model probed as a chat model. The key "
            "and the model are fine. Re-run the test — the probe now picks the "
            "endpoint by model kind."
        )
    # Cloudflare's edge, not the provider: error 1010 is a client-signature
    # ban that fires before the key is ever examined. Reporting it as an
    # entitlement problem sends somebody to audit a key that was never read.
    if status == 403 and ("1010" in detail or "cloudflare" in detail.lower()):
        return (
            "The provider's edge (Cloudflare) blocked the request before it "
            "reached the API — this is not about the key. Re-run the test; "
            "the probe now identifies itself properly."
        )
    return {
        401: "The API key was rejected. Re-enter it — keys are write-only here, so it cannot be read back to check.",
        403: "The key is valid but not entitled to this model. Check the provider's model access for this key.",
        404: "The model name was not found at this endpoint. Check spelling, and for Azure that the Base URL ends in /openai/v1 with the deployment name in Model.",
        429: "Rate limited by the provider. Retry, or raise the quota on the key.",
        500: "The provider returned an internal error. This is on their side; retry.",
    }.get(status, "The provider refused the request. The detail line carries exactly what it said.")


# ---------------------------------------------------------------------------
#  Embeddings
# ---------------------------------------------------------------------------
@dataclass
class Embeddings:
    """A batch of vectors, or the reason there are none."""

    vectors: list[list[float]]
    model: str
    dimensions: int
    error: str | None = None
    remediation: str | None = None

    @property
    def ok(self) -> bool:
        return self.error is None and bool(self.vectors)


def embed(
    *,
    base_url: str | None,
    api_key: str | None,
    model_name: str | None,
    inputs: list[str],
    dimensions: int = 1536,
    timeout: int = 60,
) -> Embeddings:
    """Embed a batch of texts.

    **Order is the contract.** The provider returns each vector with an `index`,
    and this function sorts by it before returning rather than trusting arrival
    order. A batch that comes back reordered and is zipped positionally against
    the inputs assigns every vector to the wrong passage — retrieval then works,
    returns plausible results, and is wrong in a way no error surfaces.

    Failures return an `Embeddings` carrying the reason, never a partial batch.
    Half a batch written as though it were whole leaves rows that look embedded
    and are not.
    """
    if not (base_url and model_name):
        return Embeddings([], model_name or "", dimensions,
                          error="No model is bound to the index.embed slot.",
                          remediation="Bind one in Catalogue → Models, or retrieval stays lexical-only.")
    if not inputs:
        return Embeddings([], model_name, dimensions)

    payload: dict[str, Any] = {"model": model_name, "input": inputs}
    # `dimensions` is a Matryoshka-family parameter. Providers that do not know
    # it reject the request rather than ignoring it, so it is dropped and retried
    # once — the same adaptive shape the completion path uses for max_tokens.
    if dimensions:
        payload["dimensions"] = dimensions

    for attempt in (payload, {k: v for k, v in payload.items() if k != "dimensions"}):
        try:
            body = _post(base_url, api_key, attempt, timeout=timeout, path="/embeddings")
        except urllib.error.HTTPError as exc:  # noqa: PERF203
            detail = exc.read().decode("utf-8", "replace")[:400]
            if attempt is payload and "dimensions" in detail:
                continue  # the provider does not support it; retry without
            return Embeddings([], model_name, dimensions,
                              error=f"HTTP {exc.code}: {detail}",
                              remediation=_remediation(exc.code))
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            return Embeddings([], model_name, dimensions,
                              error=f"Could not reach the embedding endpoint: {exc}",
                              remediation="Check the base URL and that this host can reach it.")

        rows = body.get("data") or []
        if len(rows) != len(inputs):
            # A short batch silently mis-aligns everything after the gap.
            return Embeddings([], model_name, dimensions,
                              error=f"Asked for {len(inputs)} embeddings and received {len(rows)}.",
                              remediation="Nothing was written. Retry with a smaller batch.")
        rows = sorted(rows, key=lambda r: r.get("index", 0))
        vectors = [list(r.get("embedding") or []) for r in rows]
        got = len(vectors[0]) if vectors else 0
        if got not in EMBEDDING_COLUMNS:
            # A WIDTH WITH NOWHERE TO PUT IT is still fatal. `halfvec` is
            # fixed-width, so a vector of an unsupported width has no column and
            # the database would refuse it -- storing it truncated would leave a
            # number that looks like an embedding and retrieves like noise.
            #
            # But a width this deployment DOES store is no longer an error, even
            # when it is not the width we asked for. `dimensions` is a REQUEST:
            # providers that support Matryoshka truncation honour it, and one
            # that does not answers at its native width --
            # `nvidia/nemotron-3-embed-1b` replies "dimensions must be one of
            # 2048" and returns 2048. Refusing that was why a 2048-wide model
            # could not be indexed at all.
            #
            # The caller writes to the column for `got`, not for `dimensions`.
            storable = ", ".join(str(d) for d in sorted(EMBEDDING_COLUMNS))
            return Embeddings([], model_name, got,
                              error=f"The model returned {got}-dimensional vectors; "
                                    f"this deployment stores {storable}.",
                              remediation="Bind a model of a stored width, or add a column "
                                          "for this one — see migration 0077, which added "
                                          "the second width without re-embedding anything.")
        return Embeddings(vectors, body.get("model") or model_name, got)

    return Embeddings([], model_name, dimensions, error="The embedding request could not be completed.")
