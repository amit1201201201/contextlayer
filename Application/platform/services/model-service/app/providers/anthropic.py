import logging
from typing import Any

from langchain_anthropic import ChatAnthropic
from langchain_core.language_models import BaseChatModel

from app.providers.base import BaseProvider, register_provider

logger = logging.getLogger(__name__)

# Anthropic doesn't have a public list-models API; maintain a static list.
#
# NEWEST FIRST, because the picker renders this order and the first entry is
# what a hurried operator takes. The Claude 5 family was missing entirely: a
# model registered by hand still worked, but nothing in the dropdown offered it,
# so the only way to reach the current generation was to know its id already.
#
# The 5 family takes UNDATED ids — `claude-sonnet-5`, not `claude-sonnet-5-<date>`
# — while the 4.x entries below keep the dated snapshots they were published
# under. Do not "normalise" one into the other; both forms are what the API
# accepts for their own generation, and a guessed date is a 404.
_ANTHROPIC_MODELS = [
    "claude-opus-5",
    "claude-sonnet-5",
    "claude-fable-5",
    "claude-opus-4-20250514",
    "claude-sonnet-4-20250514",
    "claude-sonnet-4-5-20250929",
    "claude-haiku-4-5-20251001",
    "claude-3-5-sonnet-20241022",
    "claude-3-5-haiku-20241022",
    "claude-3-opus-20240229",
    "claude-3-sonnet-20240229",
    "claude-3-haiku-20240307",
]


def _native_base_url(base_url: str | None) -> str | None:
    """Strip the `/v1` the Anthropic SDK adds for itself.

    THE SDK OWNS THAT PATH SEGMENT. `anthropic` posts to `{base_url}/v1/messages`,
    so a base URL that already ends in `/v1` produces

        https://api.anthropic.com/v1/v1/messages   ->  404 not_found_error

    and LangChain turns the empty response into `ValueError: No generation chunks
    were returned` — an error that names neither the URL nor the 404, which is
    why this was read as a broken model rather than a broken path.

    WHY THE `/v1` IS THERE AT ALL, AND WHY IT MUST STAY. One registry row serves
    both products, and they speak different wires to the same provider. Helix
    registers Anthropic as `wire: openai_compatible` and posts to
    `{base_url}/chat/completions` against Anthropic's OpenAI-compatible surface,
    where `.../v1` is exactly right — see `contextlayer/core/app/model/client.py`,
    `_post()`. Its probe also REFUSES a row with no `base_url` ("No endpoint is
    recorded for this model"), so the column cannot simply be blanked to suit the
    native client.

    So the shared value is correct for Helix and one segment too long here, and
    normalising on the way into the SDK is what lets one row serve both. The
    alternative — honouring the `wire` column and building an OpenAI-compatible
    client when it says so — is the better design and is not this change.
    """
    if not base_url:
        return None
    return base_url.rstrip("/").removesuffix("/v1") or None


@register_provider("anthropic")
class AnthropicProvider(BaseProvider):
    """Anthropic Claude provider (native). Does not support embeddings."""

    async def list_models(self, provider_config: dict[str, Any]) -> list[str]:
        return list(_ANTHROPIC_MODELS)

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
        base_url = _native_base_url(provider_config.get("base_url"))

        kwargs: dict[str, Any] = {
            "model": model,
            "api_key": api_key,
            "streaming": streaming,
            # Anthropic requires max_tokens — default to 4096 if not set
            "max_tokens": max_tokens or 4096,
        }

        if base_url:
            kwargs["base_url"] = base_url
        if temperature is not None:
            kwargs["temperature"] = temperature
        if top_p is not None:
            kwargs["top_p"] = top_p
        if top_k is not None:
            kwargs["top_k"] = top_k

        # Extract Anthropic-specific reasoning param (extended thinking)
        # thinking must be a top-level ChatAnthropic parameter, not inside model_kwargs.
        if model_kwargs:
            extracted = dict(model_kwargs)
            thinking = extracted.pop("thinking", None)
            # Drop unrelated params meant for other providers
            extracted.pop("thinking_config", None)
            if thinking:
                kwargs["thinking"] = thinking
                # Anthropic requires temperature=1 when extended thinking is enabled
                kwargs["temperature"] = 1
                # max_tokens must be greater than budget_tokens
                budget = thinking.get("budget_tokens", 0) if isinstance(thinking, dict) else 0
                if budget and kwargs["max_tokens"] <= budget:
                    kwargs["max_tokens"] = budget + 4096
            if extracted:
                kwargs["model_kwargs"] = extracted

        return ChatAnthropic(**kwargs)
