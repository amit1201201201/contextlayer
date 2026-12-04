"""Resources — the context a client can READ, addressed by URI.

**Why a second way to reach the same material.** A tool is something the model
decides to call; a resource is something the *application* attaches. That
distinction is the whole reason MCP has both, and Helix was offering only the
first — so every path into a Context Product ran through the model's judgement
about whether to call `list_index`, and a client that wanted to simply put the
product's table of contents in front of the user had no way to ask for it.

Concretely, this is what unlocks the ordinary integrations:

* Cursor's `@`-mention and Claude Code's resource picker attach a resource
  directly. A user typing `@helix://product/…/index` gets the index in context
  without the model having to guess it should fetch it.
* A tool result can return a **resource link** rather than inlining a whole
  concept, so an answer citing nine concepts costs nine URIs instead of nine
  bodies — and the client fetches only the ones the user opens.
* An application can pin the governing rules into every request without
  prompting the model to go and find them, which is the difference between
  rules that are always applied and rules that are usually applied.

**Everything here passes the same door.** A resource read is `index:read` or
`concept:read` on the same PEP as the equivalent tool, masked identically and
ledgered identically. The URI scheme is a naming convenience, never a second
policy — a resource a consumer may not read does not appear in `resources/list`
and is refused on `resources/read`.

**Templates carry the parameterised ones.** `helix://product/{product_id}/concept/{path}`
is a template rather than an enumerated list because a product with four
thousand concepts would make `resources/list` a paginated crawl of the whole
catalogue for a client that wanted one. `list` enumerates the small, stable set
worth browsing; `templates` describes the shape of everything else.
"""

from __future__ import annotations

import json
import uuid
from typing import Any
from urllib.parse import quote, unquote

SCHEME = "helix"

#: The fixed resources, per product. Small and stable on purpose — this is a
#: browsable shelf, not a dump of the catalogue.
_PRODUCT_RESOURCES = (
    ("index", "Index", "index:read", "application/json",
     "The product's table of contents: every entity, metric, source table and "
     "document it governs, with concept paths. Read this before deciding what "
     "the product covers — a name is not coverage."),
    ("metrics", "Governed metrics", "index:read", "application/json",
     "Every governed metric with its formula, grain and owner. Use these "
     "rather than re-deriving a measure: a metric recomputed in your own SQL "
     "is a second definition of it."),
    ("governance", "Rules and definitions", "concept:read", "application/json",
     "The Business Rules, Glossary Terms and anti-definitions that govern this "
     "domain — what an agent built on this product must apply, and what it "
     "must refuse."),
    ("health", "Coverage and health", "index:read", "application/json",
     "What this product covers well, what is stale, and what is unverified. "
     "Advisory: none of it invalidates the knowledge, but a build that ignores "
     "it discovers the gap late."),
    ("bundle", "Agent skills bundle", "index:read", "application/json",
     "The product packaged for a coding agent: a skill index, one skill per "
     "capability sourced verbatim from governed concepts with their paths, and "
     "the semantic models. Version-stamped — regenerate it when the product "
     "releases."),
)


def product_uri(product_id: Any, leaf: str = "") -> str:
    base = f"{SCHEME}://product/{product_id}"
    return f"{base}/{leaf}" if leaf else base


def concept_uri(product_id: Any, path: str) -> str:
    return f"{SCHEME}://product/{product_id}/concept/{quote(path, safe='')}"


def listing(product_id: Any, product_name: str, *, may: Any) -> list[dict[str, Any]]:
    """The browsable resources this consumer may read.

    Filtered by scope for the same reason the tool list is: advertising a
    resource the caller is refused for produces a confusing failure at the worst
    moment, inside somebody else's client.
    """
    out: list[dict[str, Any]] = []
    for leaf, title, scope, mime, description in _PRODUCT_RESOURCES:
        if not may(scope):
            continue
        out.append({
            "uri": product_uri(product_id, leaf),
            "name": f"{product_name} · {title}",
            "title": title,
            "description": description,
            "mimeType": mime,
        })
    return out


def templates(product_id: Any, *, may: Any) -> list[dict[str, Any]]:
    """The parameterised resources, as URI templates (RFC 6570)."""
    out: list[dict[str, Any]] = []
    if may("concept:read"):
        out.append({
            "uriTemplate": f"{SCHEME}://product/{product_id}/concept/{{path}}",
            "name": "Concept by path",
            "title": "Concept",
            "description": (
                "One governed concept — an entity, metric, business rule, "
                "glossary term or document — by its path. Paths come from the "
                "index, from search results, or from an answer's citations."
            ),
            "mimeType": "application/json",
        })
    if may("index:read"):
        out.append({
            "uriTemplate": f"{SCHEME}://product/{product_id}/neighbourhood/{{path}}",
            "name": "Concept neighbourhood",
            "title": "Neighbourhood",
            "description": (
                "A concept and everything governing or related to it, two hops "
                "out. The cheapest way to understand a term in its context "
                "rather than in isolation."
            ),
            "mimeType": "application/json",
        })
    return out


def parse(uri: str) -> tuple[str, uuid.UUID | None, str, str]:
    """`(kind, product_id, leaf, argument)` from a `helix://` URI.

    Returns `("", None, "", "")` for anything unrecognised rather than raising,
    so the caller answers with MCP's own `RESOURCE_NOT_FOUND` — a protocol error
    a client understands — instead of a 500 it cannot act on.
    """
    if not uri.startswith(f"{SCHEME}://"):
        return "", None, "", ""
    rest = uri[len(SCHEME) + 3:]
    parts = [p for p in rest.split("/") if p != ""]
    if not parts:
        return "", None, "", ""

    if parts[0] == "products":
        return "products", None, "", ""
    if parts[0] != "product" or len(parts) < 2:
        return "", None, "", ""

    try:
        product_id = uuid.UUID(parts[1])
    except ValueError:
        return "", None, "", ""

    if len(parts) == 2:
        return "product", product_id, "", ""
    leaf = parts[2]
    argument = unquote("/".join(parts[3:])) if len(parts) > 3 else ""
    return "product", product_id, leaf, argument


#: `leaf -> the scope reading it requires`. A leaf absent from here is unknown,
#: which is `RESOURCE_NOT_FOUND` rather than a permissive default.
SCOPE_FOR_LEAF = {
    "": "index:read",
    "index": "index:read",
    "metrics": "index:read",
    "governance": "concept:read",
    "health": "index:read",
    "bundle": "index:read",
    "concept": "concept:read",
    "neighbourhood": "index:read",
}


def contents(uri: str, payload: Any, *, mime: str = "application/json") -> dict[str, Any]:
    """One `resources/read` result item."""
    text = payload if isinstance(payload, str) else json.dumps(payload, default=str, indent=2)
    return {"uri": uri, "mimeType": mime, "text": text}


def link(uri: str, name: str, description: str = "") -> dict[str, Any]:
    """A `resource_link` content item, for tool results that cite concepts.

    Nine citations become nine URIs rather than nine bodies, and the client
    fetches only what the user opens. Inlining them all is how a cited answer
    becomes an answer nobody can afford to keep in context.
    """
    out = {"type": "resource_link", "uri": uri, "name": name}
    if description:
        out["description"] = description
    return out
