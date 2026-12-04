"""What this app may use in the environment it runs in, as the platform decides it: the same rules every call is
checked with, so nothing listed here is refused for visibility.

    from agenthelix import catalog

    for m in catalog.list("models"):          # also embeddings, guardrails, and what is bound: mcp, connectors ...
        print(m["name"], m["provider"])

`helix catalog` shows the other side: what YOU may use, as the Agent Fabric pages list it.
"""
from __future__ import annotations

from . import _gateway
from ._gateway import HelixError

__all__ = ["HelixError", "KINDS", "list"]

KINDS = ("models", "embeddings", "guardrails", "mcp", "context_products", "connectors", "knowledge_bases",
         "graphs", "agents")


def list(kind: str = "models") -> list[dict]:  # noqa: A001 -- `catalog.list(...)` reads as intended
    """[{"id", "name", "kind", ...}] for one kind, sorted by name."""
    if kind not in KINDS:
        raise HelixError(400, f"unknown catalog '{kind}': use one of {', '.join(KINDS)}")
    return _gateway.request("GET", f"/catalog/{kind}")["data"]
