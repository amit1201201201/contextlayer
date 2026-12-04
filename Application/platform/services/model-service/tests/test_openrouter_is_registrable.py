"""OpenRouter must be offerable, registrable AND callable — in that order.

The order matters because of a failure this codebase already documents. From
`contextlayer/core/app/api/model_routes.py`:

    `custom`, NOT `openai_compatible`. The shared table's provider CHECK
    sanctions `custom` and never sanctioned `openai_compatible` -- the old key
    passed every screen and failed at INSERT, after the API key had already
    reached the vault.

A provider offered in a dropdown but absent from the CHECK is worse than one
that is missing: the customer's key reaches the vault before anything refuses.
Six surfaces have to agree — the DB constraint, the adapter registry, the enum,
Helix's catalogue, and Agent Fabric's two provider maps — and each keeps its own
list. This pins them together.

VERIFIED BY HAND ONCE, against the live API (not called here):

  * `/models` returned 388 ids, 18 of them `:free`, and NOT ONE containing
    "embed" — embeddings work but are not listed;
  * `minimax/minimax-m3:free` answered a chat completion;
  * `openai/text-embedding-3-small` returned a 1536-dimension vector;
  * `nvidia/nemotron-3-ultra-550b-a55b:free` — the id OpenRouter's own
    quickstart opens with — answered 404 from NVIDIA.

That last one is why the suggested ids are ones that were actually called
rather than ones that were documented.

Run:  python platform/services/model-service/tests/test_openrouter_is_registrable.py
"""
from __future__ import annotations

import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

ROOT = pathlib.Path(__file__).resolve().parents[4]
FAILS: list[str] = []


def check(label: str, ok: bool) -> None:
    print(f"  {'ok  ' if ok else 'FAIL'}  {label}")
    if not ok:
        FAILS.append(label)


print("adapter")
import app.providers  # noqa: E402,F401  -- import triggers @register_provider
from app.providers.base import PROVIDER_REGISTRY, BaseProvider, get_provider  # noqa: E402
from app.providers.groq import GroqProvider  # noqa: E402
from app.providers.openrouter import (  # noqa: E402
    _NOT_ON_THIS_WIRE, DEFAULT_BASE_URL, OpenRouterProvider, _headers,
)
from app.schemas import ProviderEnum  # noqa: E402
from app.services.registry_service import API_KEY_REQUIRED_PROVIDERS  # noqa: E402

check("registered under its own key", "openrouter" in PROVIDER_REGISTRY)
check("resolves to OpenRouterProvider",
      type(get_provider("openrouter")).__name__ == "OpenRouterProvider")
check("ProviderEnum carries it", ProviderEnum.OPENROUTER.value == "openrouter")
check("an API key is required (there is no anonymous tier)",
      "openrouter" in API_KEY_REQUIRED_PROVIDERS)
check("endpoint is defaulted — unlike `custom`, there is one right answer",
      DEFAULT_BASE_URL == "https://openrouter.ai/api/v1")

print("\ncapabilities")
check("serves embeddings (the capability that earns a first-class entry)",
      OpenRouterProvider.build_embeddings is not BaseProvider.build_embeddings)
check("Groq still does not — the contrast is the point",
      GroqProvider.build_embeddings is BaseProvider.build_embeddings)

print("\nwire hygiene")
check("Anthropic `thinking` is stripped", "thinking" in _NOT_ON_THIS_WIRE)
check("`thinking_config` is stripped", "thinking_config" in _NOT_ON_THIS_WIRE)
check("`reasoning` is NOT stripped — it is OpenRouter's own parameter",
      "reasoning" not in _NOT_ON_THIS_WIRE)

print("\nattribution headers are opt-in")
check("nothing sent when unconfigured", _headers({}) == {})
check("X-Title only when named", _headers({"site_name": "Acme"}) == {"X-Title": "Acme"})
check("HTTP-Referer only when given",
      _headers({"site_url": "https://acme.test"}) == {"HTTP-Referer": "https://acme.test"})

print("\nupstream flakiness is ridden out, bad ids are not")
from app.providers.openrouter import _UPSTREAM_ATTEMPTS, _is_transient_upstream  # noqa: E402


class _Err(Exception):
    pass


check("a vendor 404 is retried - OpenRouter reached Nvidia and Nvidia failed",
      _is_transient_upstream(_Err(
          "Error code: 404 - {'error': {'message': 'Provider returned error'}}")))
check("a bad model id is NOT retried - 400 'is not a valid model ID'",
      not _is_transient_upstream(_Err(
          "Error code: 400 - {'error': {'message': 'x is not a valid model ID'}}")))
check("an unrelated error is NOT retried",
      not _is_transient_upstream(_Err("Error code: 429 - rate limited")))
check("attempts are bounded", 2 <= _UPSTREAM_ATTEMPTS <= 6)

print("\nreasoning responses are usable")
from app.providers.openrouter import _flatten_reasoning  # noqa: E402


class _Msg:
    def __init__(self, content):
        self.content = content
        self.additional_kwargs: dict = {}


_m = _flatten_reasoning(_Msg([
    {"type": "reasoning", "id": "rs_1", "summary": []},
    {"type": "text", "text": "REASONING OK"},
]))
check("content is the TEXT, not the repr of a block list",
      _m.content == "REASONING OK")
check("reasoning kept under the name OpenRouter's API uses",
      _m.additional_kwargs.get("reasoning_details")
      == [{"type": "reasoning", "id": "rs_1", "summary": []}])
check("an ordinary string response is untouched",
      _flatten_reasoning(_Msg("just a string")).content == "just a string")

print("\nembeddings speak the dialect Nvidia accepts")
import inspect  # noqa: E402
from app.providers.openrouter import OpenRouterProvider  # noqa: E402

_src = inspect.getsource(OpenRouterProvider.build_embeddings)
check("raw text, not token ids (check_embedding_ctx_length=False)",
      '"check_embedding_ctx_length": False' in _src)
check("floats, not base64", '"encoding_format": "float"' in _src)

print("\nfree models lead the catalogue")
_ids = ["z/paid", "a/paid", "z/x:free", "a/y:free"]
check("`:free` sorts first, then alphabetical",
      sorted(_ids, key=lambda m: (not m.endswith(":free"), m))
      == ["a/y:free", "z/x:free", "a/paid", "z/paid"])

print("\nevery surface spells the key the same way")
SURFACES = {
    "Helix catalogue":
        "contextlayer/core/app/api/model_routes.py",
    "Agent Fabric — LLM providers":
        "agentfabric/backend/base/agentcore/components/models/registry_model.py",
    "Agent Fabric — embedding providers":
        "agentfabric/backend/base/agentcore/components/models/registry_embeddings.py",
    "Agent Fabric — provider union type":
        "frontend/src/agentfabric/types/models/models.ts",
    "Agent Fabric — register dialog":
        "frontend/src/agentfabric/pages/ModelCatalogue/components/request-model-modal.tsx",
    "Agent Fabric — edit dialog":
        "frontend/src/agentfabric/pages/ModelCatalogue/components/edit-model-modal.tsx",
    "Helix — provider labels":
        "frontend/src/design/assets/providers/index.ts",
    "Helix — brand tile":
        "frontend/src/contextlayer/components/BrandMark.tsx",
}
for label, rel in SURFACES.items():
    path = ROOT / rel
    if not path.exists():
        check(f"{label} (absent from this checkout — skipped)", True)
        continue
    check(label, "openrouter" in path.read_text(encoding="utf-8", errors="replace").lower())

print("\nthe database sanctions it")
mig = ROOT / "platform/backend/alembic/versions/0032_openrouter_is_a_provider.py"
check("migration 0032 exists", mig.exists())
if mig.exists():
    body = mig.read_text(encoding="utf-8", errors="replace")
    check("it adds `openrouter` to the provider CHECK", '"openrouter"' in body)
    check("and keeps every provider that was already sanctioned",
          all(p in body for p in ("openai", "groq", "custom", "huggingface")))

print()
if FAILS:
    print(f"{len(FAILS)} FAILED:")
    for f in FAILS:
        print("  -", f)
    sys.exit(1)
print("all checks passed")
