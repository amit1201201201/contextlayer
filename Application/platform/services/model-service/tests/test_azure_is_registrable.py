"""An Azure model must be storable AND callable.

The Agent Fabric form and ProviderEnum say `azure`; the shared table's
`ck_platform_model_registry_provider` only accepts `azure_openai`. Adding any
Azure model failed at INSERT with a CheckViolation, after Test Connection had
passed. This pins the translation at the table edge both ways.

Run:  python platform/services/model-service/tests/test_azure_is_registrable.py
"""
from __future__ import annotations

import pathlib
import re
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from app.models.registry import provider_from_storage, provider_to_storage  # noqa: E402
from app.schemas import ProviderEnum  # noqa: E402

ROOT = pathlib.Path(__file__).resolve().parents[4]
FAILS: list[str] = []


def check(label: str, ok: bool) -> None:
    print(f"  {'ok  ' if ok else 'FAIL'}  {label}")
    if not ok:
        FAILS.append(label)


# The CHECK's vocabulary: the PROVIDERS tuple of the newest migration that
# restates it (each one drops and re-adds the whole list).
migrations = sorted((ROOT / "platform/backend/alembic/versions").glob("*.py"))
allowed: set[str] = set()
for path in migrations:
    text = path.read_text(encoding="utf-8")
    m = re.search(r"^PROVIDERS = \((.*?)\)", text, re.S | re.M)
    if "ck_platform_model_registry_provider" in text and m:
        allowed = set(re.findall(r"\"([a-z_]+)\"", m.group(1)))

check("migrations define the provider CHECK", bool(allowed))
check("CHECK accepts azure_openai", "azure_openai" in allowed)
check("form/enum value `azure` is stored as a CHECK-accepted value",
      provider_to_storage(ProviderEnum.AZURE.value) in allowed)
check("`Azure` (any case) is stored as azure_openai", provider_to_storage(" Azure ") == "azure_openai")
check("stored azure_openai reads back as a valid ProviderEnum",
      ProviderEnum(provider_from_storage("azure_openai")) is ProviderEnum.AZURE)
check("other providers pass through untouched",
      provider_to_storage("openai") == "openai" and provider_from_storage("openai") == "openai")
check("None stays None", provider_to_storage(None) is None and provider_from_storage(None) is None)

# One row must be callable from both products: Helix stores `.../openai/v1`,
# Agent Fabric the bare root; the SDK needs the root either way.
from app.providers.azure_openai import DEFAULT_API_VERSION, _resource_root  # noqa: E402

ROOT_URL = "https://res.cognitiveservices.azure.com/"
check("Helix-style /openai/v1 cut back to the resource root", _resource_root(ROOT_URL + "openai/v1") == ROOT_URL)
check("deployment-path form cut back to the resource root",
      _resource_root(ROOT_URL + "openai/deployments/x") == ROOT_URL)
check("bare root unchanged", _resource_root(ROOT_URL.rstrip("/")) == ROOT_URL)
check("a host containing 'openai' is not cut",
      _resource_root("https://openai-x.openai.azure.com/") == "https://openai-x.openai.azure.com/")
check("empty endpoint stays empty", _resource_root("") == "")
check("default api_version is not the one that 404s", DEFAULT_API_VERSION != "2025-10-01-preview")

print("FAILED" if FAILS else "all passed")
sys.exit(1 if FAILS else 0)
