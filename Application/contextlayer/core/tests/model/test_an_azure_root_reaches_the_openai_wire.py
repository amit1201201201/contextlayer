"""A model registered in Agent Fabric must be callable from Helix.

Agent Fabric stores an Azure model's base URL as the bare resource root (its
Azure SDK adds `/openai/deployments/<name>`). Helix speaks the plain OpenAI
wire, which Azure serves only at `/openai/v1` -- so the same registry row
answered 404 here while working in Agent Fabric. `_wire_base` closes that gap
for bare Azure roots and leaves every explicit path alone.
"""
from app.model.client import _wire_base

ROOT = "https://res.cognitiveservices.azure.com"


def test_a_bare_azure_root_gets_the_openai_v1_path():
    assert _wire_base(ROOT + "/") == ROOT + "/openai/v1"
    assert _wire_base("https://res.openai.azure.com") == "https://res.openai.azure.com/openai/v1"


def test_an_explicit_azure_path_is_left_alone():
    assert _wire_base(ROOT + "/openai/v1") == ROOT + "/openai/v1"
    assert _wire_base("https://x.services.ai.azure.com/models") == "https://x.services.ai.azure.com/models"


def test_other_providers_are_untouched():
    assert _wire_base("https://api.openai.com/v1/") == "https://api.openai.com/v1"
    assert _wire_base("https://api.groq.com/openai/v1") == "https://api.groq.com/openai/v1"
