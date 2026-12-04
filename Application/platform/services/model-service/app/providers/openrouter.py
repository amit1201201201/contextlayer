"""OpenRouter — one key, many vendors' models, over the OpenAI wire.

WHY THIS EXISTS WHEN `openai_compatible` WOULD ALREADY WORK
-----------------------------------------------------------
It would, and that is not the same as it being right. `openai_compatible` is
deliberately anonymous: vLLM, Ollama, Together and a private deployment all
arrive under that one key, so it can carry no default base URL, no suggested
models and no key hint -- there is nothing true to put in them.

OpenRouter is a single named service with a fixed endpoint, its own key format
and a published catalogue. Registering it as `openai_compatible` works and
leaves the registry unable to answer "which of these endpoints is OpenRouter",
which is the question FinOps, rate limits and model listing all need.

WHAT IS ACTUALLY DIFFERENT FROM THE GENERIC ADAPTER
---------------------------------------------------
Three things, and they are the whole reason for the file:

  * **Embeddings.** `/embeddings` exists and speaks OpenAI's shape, so this
    provider supports them. Groq, the closest first-class analogue, does not.
  * **Attribution headers.** `HTTP-Referer` and `X-Title` are optional and
    identify the calling app on OpenRouter's leaderboards. They are sent only
    when configured -- a default would put this platform's name on a
    customer's traffic without being asked.
  * **`:free` model ids.** OpenRouter's free tier is expressed IN THE MODEL ID
    (`nvidia/nemotron-3-ultra-550b-a55b:free`), not in the account. Nothing
    here needs to know that, but `list_models` must not mangle a colon, and the
    suggestions surfaced to a registering user are the free ones, because
    trying a provider should not require a balance.

Reasoning models are handled the same way Groq's are: the model reasons on its
own and `reasoning_details` comes back inside the response. The `reasoning`
request parameter is passed through `model_kwargs` when a caller wants to force
it, which is why the Anthropic-shaped `thinking` keys are stripped below and
`reasoning` is not.
"""
import logging
from typing import Any

import httpx
from langchain_core.language_models import BaseChatModel
from langchain_openai import ChatOpenAI, OpenAIEmbeddings

from app.providers.base import BaseProvider, register_provider

logger = logging.getLogger(__name__)

#: The one endpoint. Overridable, because a customer may front it with a
#: gateway, but defaulted because unlike `custom` there IS a right answer.
DEFAULT_BASE_URL = "https://openrouter.ai/api/v1"

#: Anthropic's thinking controls, which the OpenAI wire rejects outright.
#: `reasoning` is deliberately NOT here -- it is OpenRouter's own parameter and
#: passing it through is the point.
_NOT_ON_THIS_WIRE = ("thinking", "thinking_config")


def _headers(provider_config: dict[str, Any]) -> dict[str, str]:
    """Attribution headers, sent only when the operator asked for them.

    Both are optional in OpenRouter's API and identify the calling application
    on its public leaderboards. Defaulting them would publish a customer's
    traffic under this platform's name without anyone choosing that, so an
    unset value sends nothing at all.
    """
    headers: dict[str, str] = {}
    referer = str(provider_config.get("site_url") or "").strip()
    title = str(provider_config.get("site_name") or "").strip()
    if referer:
        headers["HTTP-Referer"] = referer
    if title:
        headers["X-Title"] = title
    extra = provider_config.get("custom_headers") or {}
    if extra:
        headers.update(extra)
    return headers


#: How many times an upstream vendor failure is ridden out. Four attempts with
#: 1s/2s/4s backoff -- about seven seconds -- which covers the blips observed
#: without holding an interactive request open past what a person will wait.
_UPSTREAM_ATTEMPTS = 4


def _is_transient_upstream(exc: Exception) -> bool:
    """Did OpenRouter reach the vendor and the vendor fail?

    Matched on OpenRouter's own wording. `Provider returned error` is the
    envelope it wraps a vendor's failure in, and it appears with the vendor's
    status code -- including 404, which no generic retry policy treats as
    transient because for every other API it is not.

    Deliberately narrow: a body that does not carry that phrase is not retried,
    so a mistyped model id ("is not a valid model ID") fails on the first
    attempt as it should.
    """
    body = f"{exc}"
    if "is not a valid model ID" in body:
        return False
    return "Provider returned error" in body



def _fallback_chain(primary: str, fallbacks: Any) -> list[str]:
    """`[primary, *fallbacks]`, each named once, order preserved.

    Empty when nothing is configured -- and an empty `models` array must NOT be
    sent, because OpenRouter reads it as "no models are acceptable" rather than
    as "no preference".

    Order is the whole content of a preference list, so this de-duplicates
    rather than sorting; a repeated name would spend a fallback slot re-asking
    a model that has already declined.
    """
    if not fallbacks:
        return []
    if isinstance(fallbacks, str):
        fallbacks = [part.strip() for part in fallbacks.split(",")]
    try:
        candidates = [primary, *fallbacks]
    except TypeError:  # not iterable -- a misconfiguration, not a crash
        return []

    seen: set[str] = set()
    out: list[str] = []
    for name in candidates:
        key = str(name or "").strip()
        if key and key.lower() not in seen:
            seen.add(key.lower())
            out.append(key)
    # A chain of one is just the primary, and sending it as an array buys
    # nothing while changing how the request reads in a log.
    return out if len(out) > 1 else []


def _flatten_reasoning(message):
    """Give the caller a STRING, and keep the thinking beside it.

    With `reasoning` enabled the response `content` is a LIST OF BLOCKS --
    `{"type": "reasoning", ...}` followed by `{"type": "text", ...}` -- not a
    string. Every caller of this service expects text, so what they actually
    got was the repr of a Python list:

        "[{'id': 'rs_tmp_ed9jazh3kq', 'summary': [], 'type': 'reasoning', ..."

    which is not an answer and is not obviously a bug either -- it looks like
    the model said something strange.

    So the text blocks become the content, and the reasoning blocks are moved
    to `additional_kwargs["reasoning_details"]`. That name is deliberate: it is
    the field OpenRouter's own API uses, and its documentation says to pass it
    back UNMODIFIED on the next turn so the model continues from where it left
    off. Dropping the blocks would answer the question and silently end the
    model's train of thought.

    A response with no blocks is returned untouched, so nothing changes for the
    ordinary non-reasoning path.
    """
    content = getattr(message, "content", None)
    if not isinstance(content, list):
        return message

    text_parts: list[str] = []
    reasoning: list[Any] = []
    for block in content:
        if not isinstance(block, dict):
            text_parts.append(str(block))
            continue
        kind = block.get("type")
        if kind == "text":
            text_parts.append(str(block.get("text") or ""))
        elif kind in ("reasoning", "thinking"):
            reasoning.append(block)
        # Anything else (images, annotations) is left alone rather than
        # guessed at -- flattening an unknown block into prose would invent
        # content the model did not write.

    if not text_parts and not reasoning:
        return message

    message.content = "".join(text_parts)
    if reasoning:
        extras = dict(getattr(message, "additional_kwargs", None) or {})
        extras.setdefault("reasoning_details", reasoning)
        message.additional_kwargs = extras
    return message



@register_provider("openrouter")
class OpenRouterProvider(BaseProvider):
    """OpenRouter. Chat and embeddings, both on the OpenAI wire."""

    async def list_models(self, provider_config: dict[str, Any]) -> list[str]:
        """The catalogue, free models first.

        `/models` is public -- it answers without a key -- so this works while
        somebody is still deciding whether to register. Sorting the `:free`
        ids to the front is the only editorialising here, and it matches why a
        person is usually looking: they want something they can try now.

        **IT RETURNS CHAT MODELS ONLY.** Measured: 388 ids, 18 of them free,
        and not one containing "embed" -- while `/embeddings` happily serves
        `openai/text-embedding-3-small`. So an embedding model has to be typed
        in rather than picked, and a screen that offers only this list will
        look like the provider cannot embed. Returning a hand-written embedding
        list instead was the alternative and was rejected: it would go stale
        silently, which is worse than an empty one that is honest.

        LISTED IS NOT AVAILABLE, either. `nvidia/nemotron-3-ultra-550b-a55b:free`
        appears here and answers 404 from NVIDIA on first use. Nothing in this
        method can tell the difference without calling every model, so callers
        should treat the result as a catalogue, not a guarantee.
        """
        base_url = str(provider_config.get("base_url") or DEFAULT_BASE_URL).rstrip("/")
        api_key = provider_config.get("api_key", "")
        headers = _headers(provider_config)
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        try:
            async with httpx.AsyncClient(timeout=30.0) as client:
                response = await client.get(f"{base_url}/models", headers=headers)
                response.raise_for_status()
                data = response.json()
            ids = [str(m["id"]) for m in data.get("data", []) if m.get("id")]
            return sorted(ids, key=lambda m: (not m.endswith(":free"), m))
        except Exception as e:  # noqa: BLE001 -- listing is best-effort
            logger.warning("Failed to list OpenRouter models: %s", e)
            return []

    def build_model(
        self,
        model: str,
        provider_config: dict[str, Any],
        *,
        temperature: float | None = None,
        max_tokens: int | None = None,
        top_p: float | None = None,
        top_k: int | None = None,
        n: int | None = None,
        streaming: bool = False,
        seed: int | None = None,
        json_mode: bool = False,
        model_kwargs: dict[str, Any] | None = None,
    ) -> BaseChatModel:
        api_key = provider_config.get("api_key", "")
        base_url = str(provider_config.get("base_url") or DEFAULT_BASE_URL)

        kwargs: dict[str, Any] = {
            "model": model,
            "api_key": api_key or "not-needed",
            "base_url": base_url,
            "streaming": streaming,
            # OpenRouter accepts `stream_options.include_usage`, and usage is
            # what FinOps bills on -- so unlike the generic adapter, which
            # defaults this off for strict endpoints, it is on here and can
            # still be turned off per registration.
            "stream_usage": bool(provider_config.get("stream_usage", True)),
        }

        if temperature is not None:
            kwargs["temperature"] = temperature
        if max_tokens:
            kwargs["max_tokens"] = max_tokens
        if top_p is not None:
            kwargs["top_p"] = top_p
        if n is not None:
            kwargs["n"] = n
        if seed is not None:
            kwargs["seed"] = seed

        # THE FALLBACK CHAIN, if this registration names one.
        #
        # OpenRouter's `models` array fails over INSIDE ONE REQUEST: it tries
        # each in order and serves the first that answers, so a model whose
        # provider is down, rate-limited or refusing on moderation grounds is
        # routed around with no client-side retry and no second round trip.
        #
        # `model` is still sent alongside it. The array is the routing
        # instruction; the string is what the response echoes back and what
        # every non-OpenRouter reader of this config expects.
        #
        # NOT a substitute for a spent key: the free-tier DAILY cap is counted
        # against the ACCOUNT across every free model at once, so falling back
        # from one to another finds the same exhausted allowance.
        chain = _fallback_chain(model, provider_config.get("fallback_models"))
        if chain:
            model_kwargs = {**(model_kwargs or {}), "models": chain}

        if model_kwargs:
            cleaned = {k: v for k, v in model_kwargs.items()
                       if k not in _NOT_ON_THIS_WIRE}
            # `reasoning` IS A REAL FIELD ON ChatOpenAI, so it is lifted out
            # rather than smuggled through `model_kwargs` -- which works, and
            # warns: "Parameters {'reasoning'} should be specified explicitly."
            # A warning on every reasoning request trains people to ignore
            # warnings.
            if "reasoning" in cleaned:
                kwargs["reasoning"] = cleaned.pop("reasoning")
            if cleaned:
                kwargs["model_kwargs"] = cleaned

        headers = _headers(provider_config)
        if headers:
            kwargs["default_headers"] = headers

        llm = ChatOpenAI(**kwargs)
        if json_mode:
            llm = llm.bind(response_format={"type": "json_object"})
        return llm

    async def invoke(self, model, messages):
        """Retry an UPSTREAM failure. OpenRouter is a router, not the model.

        `nvidia/nemotron-3-ultra-550b-a55b:free` -- the id OpenRouter's own
        quickstart opens with -- refused three requests in a row with

            404 Provider returned error
                raw: "Function id '948fe171-...' version 'null': Specified
                      function in account '...' is not found"
                provider_name: "Nvidia"

        and then answered six out of six a few minutes later. `/endpoints`
        reports one endpoint for that model, from Nvidia, with `status: 0`. So
        the model is real and free, and the vendor behind it comes and goes.

        A single fixed attempt turns that into "the platform cannot use this
        model", which is a false statement about somebody's registration.

        WHAT IS AND IS NOT RETRIED, and the difference is legible in the body:

          * `404 Provider returned error` -- OpenRouter reached the vendor and
            the vendor failed. Transient. Retried.
          * `400 "... is not a valid model ID"` -- OpenRouter itself refusing a
            name it does not have. Permanent, and retrying it burns the caller's
            time to reach the same answer. NOT retried.

        The OpenAI SDK's own retry cannot do this: it retries 408/409/429/5xx
        and a 404 is none of those. It has no way to know this particular 404
        means "the vendor is down" rather than "no such route".
        """
        import asyncio  # noqa: PLC0415

        last: Exception | None = None
        for attempt in range(1, _UPSTREAM_ATTEMPTS + 1):
            try:
                return _flatten_reasoning(await model.ainvoke(messages))
            except Exception as exc:  # noqa: BLE001 -- re-raised below
                if not _is_transient_upstream(exc):
                    raise
                last = exc
                if attempt == _UPSTREAM_ATTEMPTS:
                    break
                logger.warning(
                    "OpenRouter upstream failed (attempt %d/%d), retrying: %s",
                    attempt, _UPSTREAM_ATTEMPTS, str(exc)[:160],
                )
                await asyncio.sleep(2 ** (attempt - 1))
        raise last  # type: ignore[misc]

    def build_embeddings(
        self,
        model: str,
        provider_config: dict[str, Any],
        *,
        dimensions: int | None = None,
    ) -> OpenAIEmbeddings:
        """`/embeddings`, OpenAI-shaped, batch input supported.

        Overridden rather than inherited from the base, which raises: this is
        the capability that distinguishes OpenRouter from Groq and the reason
        it can serve an embedding slot at all.
        """
        api_key = provider_config.get("api_key", "")
        base_url = str(provider_config.get("base_url") or DEFAULT_BASE_URL)

        kwargs: dict[str, Any] = {
            "model": model,
            "api_key": api_key or "not-needed",
            "base_url": base_url,
            # SEND THE TEXT, NOT TOKEN IDS.
            #
            # `OpenAIEmbeddings` tokenises input with tiktoken and posts ARRAYS
            # OF TOKEN IDS -- `[[15339, 505, 33607]]` -- because OpenAI accepts
            # them and it lets langchain chunk long inputs itself. Most other
            # endpoints do not accept them.
            #
            # Measured against OpenRouter, same model, same key:
            #   input "hello from helix"   -> 200, 2048 dimensions
            #   input [[15339, 505, 33607]] -> 400, "Invalid input format.
            #                                  Nvidia embeddings support strings
            #                                  and multimodal inputs"
            #
            # So `nvidia/nemotron-3-embed-1b:free` failed for a reason that had
            # nothing to do with the model and everything to do with what the
            # client chose to send. Turning the context-length handling off
            # makes langchain post the raw string.
            #
            # THE TRADE, stated: langchain no longer splits an over-long input
            # into windows and averages them. The endpoint enforces its own
            # limit and returns an error instead of silently truncating, which
            # is the better failure -- an averaged vector over text the caller
            # never saw is wrong in a way nothing surfaces.
            "check_embedding_ctx_length": False,
            # AND FLOATS, NOT BASE64.
            #
            # The second half of the same problem, and it only appears once the
            # first is fixed: with raw text going out, the next refusal was
            #   400 "Nvidia embeddings do not support base64 encoding_format.
            #        Use float instead, or omit encoding_format."
            #
            # `langchain_openai`'s own docstring names OpenRouter and prescribes
            # both settings together; they are applied together here for the
            # same reason.
            "model_kwargs": {"encoding_format": "float"},
        }
        if dimensions:
            kwargs["dimensions"] = dimensions
        headers = _headers(provider_config)
        if headers:
            kwargs["default_headers"] = headers
        return OpenAIEmbeddings(**kwargs)
