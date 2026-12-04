"""The tool catalogue — descriptions written for a model, annotated for a client.

The eleven tools in `api/mcp_routes._tools` were well-described and unannotated.
Both halves matter and they are read by different things:

* the **description** is read by the model, and with MCP it is the only prompting
  a consuming agent gets — which is why they are long here and why they say what
  NOT to do as often as what to do;
* the **annotations** are read by the client, and decide whether a call is
  auto-approved, confirmed with the user, or retried on failure. Without them a
  well-behaved client must assume the worst of every tool: Claude Code and
  Cursor prompt for confirmation on anything they cannot prove is read-only, so
  an unannotated catalogue of eleven read tools produces eleven confirmation
  dialogs for one question. Users then switch the server to "always allow",
  which disables the confirmation on the ONE tool that writes.

`readOnlyHint` is therefore not decoration. It is what keeps the write gate
meaningful, by making it the only one a user is ever asked about.

**`outputSchema` is the other half of `structuredContent`.** The route already
returned structured payloads; nothing described their shape, so a client could
not validate them and a model could not rely on a field being present. A tool
that declares its output lets a client parse instead of re-reading prose.

**Two tools are new and neither is a read of a product.** `search_products`
answers "what context is there?" — the question that comes BEFORE you know a
product id, and the one every "build me an agent using the context in Helix"
starts with. `request_product_access` files an access request as a proposal for
a human to approve; it is the one write, and it writes a request, never a grant.
"""

from __future__ import annotations

from typing import Any

#: Every read tool carries this. `openWorldHint` false says the tool operates
#: over a closed, known corpus rather than the internet — which is exactly the
#: claim a governed context product makes.
READ = {
    "readOnlyHint": True,
    "destructiveHint": False,
    "idempotentHint": True,
    "openWorldHint": False,
}

#: For the two tools that are not pure reads. `destructiveHint` false because
#: neither removes or overwrites anything: one records a vote, the other files a
#: request. `idempotentHint` false because calling either twice is two records.
WRITE_PROPOSAL = {
    "readOnlyHint": False,
    "destructiveHint": False,
    "idempotentHint": False,
    "openWorldHint": False,
}

_ANSWER_SCHEMA = {
    "type": "object",
    "properties": {
        "answer": {"type": "string"},
        "citations": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "path": {"type": "string"},
                    "title": {"type": "string"},
                    "type": {"type": "string"},
                },
            },
        },
        "confidence": {"type": ["number", "null"]},
        "product_version": {"type": ["string", "null"]},
        "ledger_id": {"type": ["string", "null"]},
        "warnings": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["answer", "citations"],
}


def catalogue(
    product_name: str, policy: str, *, method: str | None = None
) -> list[dict[str, Any]]:
    """The per-product tools. `scope`/`requires` are stripped before the wire.

    `method` is the product's compilation method, and adds the tools that only
    make sense under it. Optional and defaulting to None, so every existing
    caller gets exactly the catalogue it got before — a product on any other
    method cannot see a tool it has nothing to answer with, and a client that
    discovered one would call it once and be told the product has no graph.
    """
    base = _base_catalogue(product_name, policy)
    if method == "neo4j_graphrag":
        base = [*base, *_graph_catalogue(product_name)]
    return base


def _base_catalogue(product_name: str, policy: str) -> list[dict[str, Any]]:
    return [
        {
            "name": "ask_question",
            "title": "Ask a governed question",
            "scope": "answer:read",
            "annotations": READ,
            "description": (
                f"Ask a natural-language question about {product_name} and get a "
                f"governed, cited answer. Use this for ANY question about this "
                f"domain rather than answering from your own knowledge — the "
                f"answer is drawn from the organisation's approved definitions "
                f"and carries citations you can quote. Prefer this over "
                f"`search_concepts` when you want an answer rather than a list. "
                f"Applied policy: {policy}."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "question": {"type": "string",
                                 "description": "The question, in plain language."},
                },
                "required": ["question"],
            },
            "outputSchema": _ANSWER_SCHEMA,
        },
        {
            "name": "ask_with_live_data",
            "title": "Ask a question that needs live data",
            "scope": "answer:read",
            "requires": ["answer:read", "data:query"],
            "annotations": READ,
            "description": (
                f"Ask a question about {product_name} that needs CURRENT NUMBERS "
                f"as well as governed meaning — counts, sums, lists of rows. The "
                f"platform plans read-only SQL, validates it against the "
                f"catalogue, executes it under this consumer's row filters and "
                f"masking, and synthesises a cited answer. Use this instead of "
                f"writing your own SQL: a direct connection applies none of the "
                f"masking this path does. Cross-database questions are federated "
                f"on human-approved keys."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "question": {"type": "string",
                                 "description": "The question, in plain language."},
                },
                "required": ["question"],
            },
            "outputSchema": _ANSWER_SCHEMA,
        },
        {
            "name": "search_concepts",
            "title": "Search the catalogue",
            "scope": "search:read",
            "annotations": READ,
            "description": (
                f"Search {product_name}'s concepts by meaning. Returns paths and "
                f"summaries, not full bodies — follow with `get_concept` for the "
                f"ones you need. Use this when you are exploring what exists; "
                f"use `ask_context` when you want the question answered."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "What to look for."},
                    "limit": {"type": "integer",
                              "description": "Results, capped at 50.", "default": 10},
                },
                "required": ["query"],
            },
        },
        {
            "name": "get_concept",
            "title": "Read one concept",
            "scope": "concept:read",
            "annotations": READ,
            "description": (
                "Fetch one concept in full by its path — its definition, its "
                "anti-definitions (what it is NOT, which is the correction "
                "similarity search always discards), its rules and its lineage. "
                "Paths come from `list_index`, `search_concepts`, or an answer's "
                "citations."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "path": {"type": "string",
                             "description": "The concept path, e.g. "
                                            "`hr/glossary/sick-leave`."},
                },
                "required": ["path"],
            },
        },
        {
            "name": "list_concepts",
            "title": "List everything in the product",
            "scope": "index:read",
            "annotations": READ,
            "description": (
                f"The table of contents for {product_name}: every entity, "
                f"metric, source table, rule and document it governs. Call this "
                f"FIRST when deciding what a product covers — a product name is "
                f"not a coverage statement."
            ),
            "inputSchema": {"type": "object", "properties": {}},
        },
        {
            "name": "list_metrics",
            "title": "List the governed metrics",
            "scope": "index:read",
            "annotations": READ,
            "description": (
                "Every governed metric with its formula, grain and owner. Use "
                "these rather than deriving a measure yourself: a metric you "
                "recompute is a second definition of it, and the two will "
                "disagree. If the measure you need is not here, say so rather "
                "than inventing one."
            ),
            "inputSchema": {"type": "object", "properties": {}},
        },
        {
            "name": "resolve_terms",
            "title": "Resolve the caller's words to governed definitions",
            "scope": "search:read",
            "annotations": READ,
            "description": (
                "Resolve words from a question — a business term, an "
                "abbreviation, a metric name, a period expression such as "
                "'2024-25' or 'last quarter' — to this organisation's OWN "
                "definition, and say plainly which ones it does not define. "
                "Call this FIRST when a question contains a term whose meaning "
                "the answer depends on. 'Headcount', 'active employee' and "
                "'2024-25' each mean something specific here, and an answer "
                "computed on the wrong reading of one of them is wrong in a "
                "way that looks right. "
                "An unresolved term is a RESULT, not a failure: it tells you "
                "the organisation has not defined the word, so say which "
                "assumption you are making instead of making it silently. "
                "For a full definition of one concept use `get_concept`; to "
                "explore a topic rather than resolve a word use "
                "`search_concepts`."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "terms": {
                        "type": "array",
                        "items": {"type": "string"},
                        "maxItems": 12,
                        "description": "The words or phrases to resolve.",
                    },
                },
                "required": ["terms"],
            },
        },
        {
            "name": "get_metric",
            "title": "Read one metric's definition",
            "scope": "index:read",
            "annotations": READ,
            "description": (
                "One metric in full: how the organisation defines it, the "
                "columns it is grounded in, the grain it is defined at, its "
                "sanctioned dimensions, and whether it can be computed from "
                "the data this product can reach. "
                "Call this BEFORE answering any question about a named number "
                "— the definition is the organisation's, not yours, and a "
                "measure recomputed a second way is a second definition of it. "
                "It returns the DEFINITION, never the value: to get the number, "
                "pass the question to `ask_with_live_data`, which implements "
                "this recipe against live rows. "
                "When a metric reports `computable: false` it names the missing "
                "column in `missing_attributes` — say which column is missing "
                "rather than reporting that the metric does not work."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "metric": {
                        "type": "string",
                        "description": (
                            "The metric's name or its path, e.g. "
                            "'Attrition rate' or 'metrics/attrition-rate'."
                        ),
                    },
                },
                "required": ["metric"],
            },
        },
        {
            "name": "traverse_graph",
            "title": "Walk the graph from a concept",
            "scope": "index:read",
            "annotations": READ,
            "description": (
                "Walk from one concept to what governs, constrains or relates to "
                "it. This is how you find the rule that applies to an entity "
                "without knowing its name — the relationship is structural, and "
                "no amount of searching for similar words will surface a rule "
                "that shares no vocabulary with the thing it governs."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "from_path": {"type": "string", "description": "Starting concept path."},
                    "depth": {"type": "integer",
                              "description": "Hops, capped at 3.", "default": 2},
                },
                "required": ["from_path"],
            },
        },
        {
            "name": "resolve_entity",
            "title": "Find which row a name refers to",
            "scope": "data:query",
            "annotations": READ,
            "description": (
                "Turn a name somebody typed into the ROW it means. `resolve_terms` "
                "resolves a word to a DEFINITION; this resolves a word to a "
                "RECORD -- a person, a team, a product, a place. Call it BEFORE "
                "asking a question about a named individual: people name each "
                "other incompletely, and 'Ananya' is stored as 'Ananya Pillai', "
                "so a question passed straight through returns zero rows and "
                "reads as though the person does not exist. Returns CANDIDATES "
                "with their identifiers, never a decision: where more than one "
                "comes back the name is ambiguous, and saying so is the answer. "
                "Then ask your real question using the identifier."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "term": {"type": "string",
                             "description": "The name as it was said, whole or "
                                            "partial. At least 3 characters."},
                    "concept_path": {"type": "string",
                                     "description": "Optional. Restrict to one "
                                                    "Source Table concept; "
                                                    "otherwise every table this "
                                                    "product exposes is searched."},
                },
                "required": ["term"],
            },
        },
        {
            "name": "query_table",
            "title": "Read governed rows",
            "scope": "data:query",
            "annotations": READ,
            "description": (
                "Read rows from one catalogued source table, with this "
                "consumer's row filters and field masking applied by the server. "
                "For a QUESTION prefer `ask_hybrid`, which plans the SQL and "
                "cites the answer; use this when you genuinely need the rows "
                "themselves, such as to build a report."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "concept_path": {"type": "string",
                                     "description": "A Source Table concept path, "
                                                    "from `list_index`."},
                    "columns": {"type": "array", "items": {"type": "string"},
                                "description": "Optional. Defaults to every column "
                                               "you may read."},
                    "limit": {"type": "integer", "description": "Rows, capped at 500."},
                },
                "required": ["concept_path"],
            },
        },
        {
            "name": "describe_product",
            "title": "Describe this product and its binding",
            "scope": "index:read",
            "annotations": READ,
            "description": (
                "What this product is, which version answers for this consumer, "
                "which stage, and whether the grant is pinned. Call this when "
                "generating any artefact: an agent or dashboard that cannot say "
                "which product version it encodes cannot be audited when the "
                "product changes."
            ),
            "inputSchema": {"type": "object", "properties": {}},
        },
        {
            "name": "check_product_health",
            "title": "Coverage and staleness report",
            "scope": "index:read",
            "annotations": READ,
            "description": (
                "What is thin, stale or unverified in this product. Advisory — "
                "none of it invalidates the knowledge — but read it before "
                "building: a gap found in week three has already been costed "
                "wrongly. Returns counts by default; pass `signal` for the "
                "concepts behind one count."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "as_of": {"type": "string",
                              "description": "ISO date to judge staleness against; "
                                             "defaults to today."},
                    "signal": {"type": "string",
                               "description": "Return the full findings for one "
                                              "signal instead of counts."},
                },
            },
        },
        {
            "name": "validate_product_structure",
            "title": "Validate the knowledge bundle",
            "scope": "index:read",
            "annotations": READ,
            "description": (
                "Structural conformance of the product's knowledge bundle — "
                "broken references, orphaned concepts, schema violations. Use "
                "when diagnosing why a product answers poorly."
            ),
            "inputSchema": {"type": "object", "properties": {}},
        },
        {
            "name": "rate_answer",
            "title": "Rate an answer",
            "scope": "feedback:write",
            "annotations": WRITE_PROPOSAL,
            "description": (
                "Record a human's judgement on one answer, by its ledger id. "
                "This is a SIGNAL, not an edit — it changes no concept. Send it "
                "only when a person has actually judged the answer; an agent "
                "rating its own results turns a review signal into noise that "
                "the product owners then have to filter out."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "ledger_id": {"type": "string",
                                  "description": "The `ledger_id` from the answer."},
                    "vote": {"type": "string", "enum": ["up", "down"]},
                    "reason": {"type": "string",
                               "description": "Why, in the person's own words."},
                },
                "required": ["ledger_id", "vote"],
            },
        },
    ]


def _graph_catalogue(product_name: str) -> list[dict[str, Any]]:
    """Tools a CONTEXT GRAPH can answer and a concept list cannot.

    **The traversal is the whole reason to add anything here.** The base
    catalogue flattens a graph into descriptions: `search_concepts` finds an
    entity, `get_concept` describes it, and both lose the edges. A consumer
    asking *"what connects a customer to a refund"* gets two independent
    answers about customers and refunds and no path between them — which is the
    one question the graph was built to answer.

    Deliberately NOT a Cypher endpoint. Handing a consumer a query language
    would make the tenant predicate, the cost ceiling and injection a
    consumer-facing concern; these take a starting point and a hop budget, and
    the scope stays where it belongs.
    """
    return [
        {
            "name": "traverse_context_graph",
            "title": "Walk the context graph",
            "scope": "index:read",
            "annotations": READ,
            "description": (
                f"Walk {product_name}'s context graph from one entity to what it "
                f"connects to, following the real relationship names. Use this "
                f"when the question is about how things RELATE — 'what connects a "
                f"customer to a refund', 'what feeds this report' — rather than "
                f"what one thing means. Returns each path with the relationship "
                f"types traversed, so you can see HOW two things are connected "
                f"and not merely that they are."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "start": {
                        "type": "string",
                        "description": (
                            "Entity type or record name to start from, e.g. "
                            "'Customer' or 'Acme Ltd'."
                        ),
                    },
                    "depth": {
                        "type": "integer",
                        "description": "Hops to follow, capped at 4.",
                        "default": 2,
                    },
                },
                "required": ["start"],
            },
        },
        {
            "name": "locate_data",
            "title": "Find where data actually lives",
            "scope": "index:read",
            "annotations": READ,
            "description": (
                f"Given a business term, return the tables and columns in "
                f"{product_name} that hold it, with what each table means, what "
                f"one row is, how to join it, and any caveat that would make a "
                f"query wrong. Use this BEFORE writing SQL against this estate. "
                f"It returns where the data is, never the data — the rows stay "
                f"in the source system and this tells you which one to ask."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "term": {
                        "type": "string",
                        "description": "What you are looking for, e.g. 'customer churn'.",
                    },
                },
                "required": ["term"],
            },
        },
    ]


def org_catalogue() -> list[dict[str, Any]]:
    """Tools that exist BEFORE a product is chosen.

    The per-product endpoint requires a product id, which the developer asking
    *"build me an agent using the context in Helix"* does not have yet. Without
    these, discovery happened outside the protocol — a person read the product
    id off a web page and pasted it into a config, and the coding agent's first
    autonomous act was to be told the answer.
    """
    return [
        {
            "name": "search_products",
            "title": "Find context products",
            "scope": "index:read",
            "annotations": READ,
            "description": (
                "List the Context Products this token can reach, with what each "
                "one covers. START HERE when you do not already know which "
                "product to use. Returns product ids you then pass to the "
                "per-product tools, plus the stage and version each grant is "
                "bound to. If nothing matches, say so and offer to file an "
                "access request — do not guess at a product id."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "query": {"type": "string",
                              "description": "Optional. A domain or topic to match, "
                                             "e.g. 'debt collections'."},
                },
            },
            "outputSchema": {
                "type": "object",
                "properties": {
                    "products": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "product_id": {"type": "string"},
                                "name": {"type": "string"},
                                "description": {"type": "string"},
                                "stage": {"type": "string"},
                                "product_version_id": {"type": ["string", "null"]},
                                "pinned": {"type": "boolean"},
                                "scopes": {"type": "array", "items": {"type": "string"}},
                            },
                        },
                    },
                },
                "required": ["products"],
            },
        },
        {
            "name": "request_product_access",
            "title": "Request access to a product",
            "scope": "index:read",
            "annotations": WRITE_PROPOSAL,
            "description": (
                "File a request for access to a Context Product this token "
                "cannot currently reach. This creates a PROPOSAL that the owning "
                "workspace approves in Helix — it does not grant anything, and "
                "you must not proceed as though it had. Report the request id to "
                "the human and continue with what you can already reach."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "product_id": {"type": "string",
                                   "description": "The product, from `search_products`."},
                    "reason": {"type": "string",
                               "description": "What is being built and why this "
                                              "product is needed. The approver "
                                              "reads this."},
                    "scopes": {"type": "array", "items": {"type": "string"},
                               "description": "Scopes requested, e.g. "
                                              "['answer:read','index:read']."},
                },
                "required": ["product_id", "reason"],
            },
        },
    ]


def wire(tools: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Strip the server-side fields. `scope` and `requires` are policy, not protocol."""
    return [
        {k: v for k, v in tool.items() if k not in ("scope", "requires")}
        for tool in tools
    ]


def visible(tool: dict[str, Any], *, may) -> bool:
    """Advertise a multi-authority tool only when every scope is present."""
    return all(may(scope) for scope in tool.get("requires", [tool["scope"]]))
