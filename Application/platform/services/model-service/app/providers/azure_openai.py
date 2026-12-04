from typing import Any
from urllib.parse import urlsplit, urlunsplit

from langchain_core.language_models import BaseChatModel
from langchain_openai import AzureChatOpenAI, AzureOpenAIEmbeddings

from app.providers.base import BaseProvider, register_provider

#: Used when a registry row carries no api_version -- every row registered
#: from Helix, whose form has no such field. `2025-10-01-preview` was the old
#: default and answers 404 on an AIServices resource for chat AND embeddings;
#: this one was verified live for both.
DEFAULT_API_VERSION = "2025-04-01-preview"


def _resource_root(endpoint: str) -> str:
    """The Azure resource root the SDK expects as `azure_endpoint`.

    Helix stores the OpenAI-wire form `https://<res>.../openai/v1` (its client
    needs it); the SDK appends `/openai/deployments/<name>` itself, so that
    form would become `.../openai/v1/openai/deployments/...` and 404. One row
    must serve both products, so cut back to the root here.
    """
    if not endpoint:
        return endpoint or ""
    parts = urlsplit(endpoint)
    path = parts.path.split("/openai", 1)[0]  # path only: a host may contain "openai"
    return urlunsplit((parts.scheme, parts.netloc, path.rstrip("/") + "/", "", ""))


@register_provider("azure")
class AzureOpenAIProvider(BaseProvider):
    """Azure OpenAI provider."""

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
        azure_endpoint = _resource_root(provider_config.get("azure_endpoint", ""))
        azure_deployment = provider_config.get("azure_deployment") or model
        api_version = provider_config.get("api_version") or DEFAULT_API_VERSION

        kwargs: dict[str, Any] = {
            "azure_endpoint": azure_endpoint,
            "azure_deployment": azure_deployment,
            "api_version": api_version,
            "api_key": api_key,
            "streaming": streaming,
            "stream_usage": True,
        }

        if temperature is not None:
            kwargs["temperature"] = temperature
        if max_tokens:
            kwargs["max_tokens"] = max_tokens
        if seed is not None:
            kwargs["seed"] = seed
        if model_kwargs:
            # Azure OpenAI reasoning (o1/o3) enables thinking automatically.
            # Strip Anthropic/Google-specific thinking params to avoid 400 errors,
            # unless the Azure deployment is Claude (proxied via AI Foundry).
            cleaned = dict(model_kwargs)
            dep_lower = (azure_deployment or "").lower()
            if "claude" not in dep_lower:
                cleaned.pop("thinking", None)
                cleaned.pop("thinking_config", None)
            else:
                # Claude on Azure AI Foundry: pass thinking through extra_body
                thinking = cleaned.pop("thinking", None)
                cleaned.pop("thinking_config", None)
                if thinking:
                    cleaned.setdefault("extra_body", {})["thinking"] = thinking
                    kwargs["temperature"] = 1
            if cleaned:
                kwargs["model_kwargs"] = cleaned

        llm = AzureChatOpenAI(**kwargs)

        if json_mode:
            llm = llm.bind(response_format={"type": "json_object"})

        return llm

    def build_embeddings(
        self,
        model: str,
        provider_config: dict[str, Any],
        *,
        dimensions: int | None = None,
    ) -> AzureOpenAIEmbeddings:
        api_key = provider_config.get("api_key", "")
        azure_endpoint = _resource_root(provider_config.get("azure_endpoint", ""))
        azure_deployment = provider_config.get("azure_deployment") or model
        api_version = provider_config.get("api_version") or DEFAULT_API_VERSION

        kwargs: dict[str, Any] = {
            "model": model,
            "azure_endpoint": azure_endpoint,
            "azure_deployment": azure_deployment,
            "api_version": api_version,
            "api_key": api_key,
        }
        if dimensions:
            kwargs["dimensions"] = dimensions
        return AzureOpenAIEmbeddings(**kwargs)
