import logging
from typing import Any

import httpx
from langchain_core.language_models import BaseChatModel
from langchain_groq import ChatGroq

from app.providers.base import BaseProvider, register_provider

logger = logging.getLogger(__name__)

_AUDIO_KEYWORDS = ["whisper", "tts", "speech", "audio"]

_DEFAULT_BASE_URL = "https://api.groq.com"


def _native_base_url(base_url: str | None) -> str:
    """Strip the `/openai/v1` the Groq SDK adds for itself.

    THE SDK OWNS THOSE PATH SEGMENTS, exactly as `anthropic.py` documents for
    `/v1`. `groq` posts to `{base_url}/openai/v1/chat/completions`, so a base
    URL that already ends in `/openai/v1` produces

        https://api.groq.com/openai/v1/openai/v1/chat/completions

    and Groq answers 404 `unknown_url` — "Unknown request URL", which names the
    doubled path but not the row that supplied it, so it reads as a broken model
    rather than a broken URL.

    WHY THE SUFFIX IS THERE AT ALL. One registry row serves both products.
    Helix registers Groq as `wire: openai` with
    `base_url: https://api.groq.com/openai/v1` — see `contextlayer/core/app/api/
    model_routes.py` — and posts to `{base_url}/chat/completions` against Groq's
    OpenAI-compatible surface, where the suffix is exactly right. The shared
    value is correct for Helix and two segments too long here.

    `list_models` appends the same segments, so both paths normalise through
    here rather than one being fixed and the other left to drift.
    """
    cleaned = (base_url or "").strip().rstrip("/")
    if not cleaned:
        return _DEFAULT_BASE_URL
    return cleaned.removesuffix("/openai/v1") or _DEFAULT_BASE_URL


@register_provider("groq")
class GroqProvider(BaseProvider):
    """Groq provider. Does not support embeddings."""

    async def list_models(self, provider_config: dict[str, Any]) -> list[str]:
        api_key = provider_config.get("api_key", "")
        base_url = _native_base_url(provider_config.get("base_url"))
        if not api_key:
            return []
        try:
            async with httpx.AsyncClient(timeout=30.0) as client:
                response = await client.get(
                    f"{base_url}/openai/v1/models",
                    headers={"Authorization": f"Bearer {api_key}"},
                )
                response.raise_for_status()
                data = response.json()
                return [
                    m["id"]
                    for m in data.get("data", [])
                    if not any(kw in m.get("id", "").lower() for kw in _AUDIO_KEYWORDS)
                ]
        except Exception as e:
            logger.warning("Failed to list Groq models: %s", e)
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
        base_url = _native_base_url(provider_config.get("base_url"))

        kwargs: dict[str, Any] = {
            "model": model,
            "api_key": api_key,
            "streaming": streaming,
        }

        if base_url:
            kwargs["base_url"] = base_url
        if temperature is not None:
            kwargs["temperature"] = temperature
        if max_tokens:
            kwargs["max_tokens"] = max_tokens
        if n is not None:
            kwargs["n"] = n
        if model_kwargs:
            # Groq's OpenAI-compatible API does NOT accept Anthropic's
            # `thinking` / `thinking_config` kwargs. Reasoning models like
            # deepseek-r1 / qwen-qwq think automatically — no param needed.
            cleaned = {
                k: v for k, v in model_kwargs.items()
                if k not in ("thinking", "thinking_config")
            }
            if cleaned:
                kwargs["model_kwargs"] = cleaned

        return ChatGroq(**kwargs)
