"""
Context Product Node

Drag-and-drop node that consumes a governed Helix Context Product.

Canvas wiring:
  [Question / Query] ---> [Context Product] ---+---> Answer      (Message)
                                               +---> Citations   (Data)
                                               +---> Trace       (Data)

**Why this is not the generic MCP Connector.** The MCP Connector can already
reach this endpoint — it is a registered MCP server like any other, and anyone
who wants raw tool access should use it. What it cannot do is carry the three
things that make an answer from a Context Product *governed* rather than merely
returned:

* **Citations as a first-class output.** An answer without its evidence is a
  confident paragraph. Wired through the generic connector, citations arrive
  buried inside a tool payload and are usually dropped on the way to the prompt,
  which is how a cited system quietly becomes an uncited one.
* **The version it answered from.** Every answer is produced by one released
  version of one product. A flow that cannot say which one cannot be audited
  when the version changes — which is exactly when somebody asks.
* **A refusal to resolve "latest" silently.** If the grant is not pinned to a
  product version, this node says so in its trace and in its status line. It
  does not fail: following the current release is a legitimate configuration.
  What it must never do is let a builder *believe* they are pinned.

**Governance is enforced at the server, not here.** This node holds no policy of
its own. Scopes, masking, row filters and release binding are decided by the
Gateway's policy enforcement point on every call, so a node that is misconfigured
gets refused rather than over-served. Nothing here can widen a grant, and that is
deliberate — a client-side capability check is a suggestion.

**Read-only, deliberately.** This node offers no mutating operation at all —
not even answer feedback, which the Gateway does support. Feedback is a human's
judgement on one answer; a graph node would fire it on every run, turning a
review signal into automated noise. A human rates an answer in the product's own
surface, where the answer and its citations are in front of them.
"""

from __future__ import annotations

from typing import Any

from agentcore.custom.custom_node.node import Node
from agentcore.io import (
    DropdownInput,
    IntInput,
    Output,
    QueryInput,
    SecretStrInput,
    StrInput,
)
from agentcore.schema.data import Data
from agentcore.schema.message import Message

#: The operations a Context Product exposes, in the Gateway's own vocabulary.
#: Named here so a builder picks from a list rather than discovering tool names,
#: and so an operation that is removed server-side fails visibly at design time.
OPERATIONS = [
    "Ask (grounded answer with citations)",
    "Ask hybrid (live data + governed context)",
    "Search concepts",
    "Get concept by path",
    "List index",
    "List certified metrics",
    "Traverse graph",
    # APPENDED, NEVER INSERTED. `_TOOL_FOR` keys on OPERATIONS[i], and a saved
    # flow stores the operation by its STRING -- but anything keyed on position
    # would silently re-point every existing node if these went in the middle.
    #
    # Offered to every product, and refused by the gateway for one that has no
    # context graph. That refusal is a sentence the builder can read; hiding the
    # options instead would need this node to know the product's compilation
    # method before it has spoken to the gateway, which it cannot.
    "Traverse context graph (Neo4j)",
    "Locate data (where a term lives)",
]

#: The gateway tool each operation calls.
#:
#: Renamed with the Helix MCP catalogue: `ask_question` -> `ask_question`,
#: `ask_with_live_data` -> `ask_with_live_data`, `list_concepts` -> `list_concepts`. The
#: names on the LEFT are what a builder picks on the canvas and they have not
#: moved; only the wire names did.
_TOOL_FOR = {
    OPERATIONS[0]: "ask_question",
    OPERATIONS[1]: "ask_with_live_data",
    OPERATIONS[2]: "search_concepts",
    OPERATIONS[3]: "get_concept",
    OPERATIONS[4]: "list_concepts",
    OPERATIONS[5]: "list_metrics",
    OPERATIONS[6]: "traverse_graph",
    # The context-graph tools. `traverse_graph` walks CONCEPT edges; these walk
    # the graph itself, which is where a Neo4j product's relationships live.
    OPERATIONS[7]: "traverse_context_graph",
    OPERATIONS[8]: "locate_data",
}

#: Operations that need the query box; the rest ignore it. Checked before the
#: call rather than left to the server, because an empty question is refused as
#: a malformed request — which bills a ledger entry, spends a round trip, and
#: tells a builder less than "this operation needs a question" would.
_NEEDS_QUERY = {
    "ask_question", "ask_with_live_data", "search_concepts", "get_concept",
    "traverse_graph",
    # Both graph tools need one too. `traverse_context_graph` with no `start`
    # and `locate_data` with no `term` are not errors at the gateway — they
    # return "give me something to work from", which a builder reads as an
    # empty graph rather than an empty box.
    "traverse_context_graph", "locate_data",
}

# Hybrid may make a reasoning call to plan SQL and another to synthesise the
# cited answer. The Gateway bounds each call; the canvas must not give up first.
_TIMEOUT = 660.0


class ContextProductComponent(Node):
    """Consume a governed Context Product: answers, citations and provenance."""

    display_name: str = "Context Product"
    description: str = (
        "Ask a governed Context Product a question and receive a grounded "
        "answer with its citations and the product version that produced it."
    )
    icon = "Library"
    name = "ContextProduct"
    documentation: str = "https://helix.pwc.com/docs/consume"

    inputs = [
        StrInput(
            name="gateway_url",
            display_name="Gateway URL",
            info="Base URL of the Helix Gateway, e.g. https://helix.pwc.com",
            value="https://helix.pwc.com",
            required=True,
        ),
        StrInput(
            name="product_id",
            display_name="Context Product ID",
            info=(
                "The product to consume. Find it on the product's page in "
                "Helix, or in the client configuration it publishes."
            ),
            required=True,
        ),
        StrInput(
            name="client_id",
            display_name="Client ID",
            info="The service account's client id.",
            required=True,
        ),
        SecretStrInput(
            name="client_secret",
            display_name="Client Secret",
            info=(
                "Stored as a secret, never in the flow. The grant behind these "
                "credentials decides what this node may read; nothing here can "
                "widen it."
            ),
            required=True,
        ),
        DropdownInput(
            name="operation",
            display_name="Operation",
            options=OPERATIONS,
            value=OPERATIONS[0],
            info="What to ask the product for.",
            required=True,
        ),
        QueryInput(
            name="query",
            display_name="Question / Query / Path",
            info=(
                "The question to answer, the text to search for, or the concept "
                "path to fetch. Ignored by List index and List metrics."
            ),
            tool_mode=True,
        ),
        IntInput(
            name="limit",
            display_name="Result limit",
            value=10,
            info="Search only. The server caps this at 50.",
            advanced=True,
        ),
        IntInput(
            name="depth",
            display_name="Traversal depth",
            value=2,
            info="Traverse only. The server caps this at 3.",
            advanced=True,
        ),
    ]

    outputs = [
        # `build_answer` is the ONLY tool-mode output, deliberately. AgentCore
        # derives every tool's description from the COMPONENT, not the output,
        # so exposing three would hand a supervisor three tools with identical
        # descriptions and no way to choose between them — it would pick one at
        # random, or call all three and pay three times.
        #
        # The answer carries its own sources in the text, so a tool caller is
        # not short of provenance. Citations and Trace remain full outputs for
        # canvas wiring, where they are labelled and unambiguous.
        Output(display_name="Answer", name="answer", method="build_answer"),
        Output(display_name="Citations", name="citations", method="build_citations",
               tool_mode=False),
        Output(display_name="Trace", name="trace", method="build_trace",
               tool_mode=False),
    ]

    # ----------------------------------------------------------------- #
    #  Outputs
    # ----------------------------------------------------------------- #

    def build_answer(self) -> Message:
        """The prose answer, or the structured payload rendered for a prompt."""
        payload = self._payload()
        if err := payload.get("_error"):
            # The same status line as a success, so a builder scanning a canvas
            # sees "Refused" in the node's own summary rather than having to
            # open it and read prose that could be mistaken for an answer.
            self.status = self._status_line(payload)
            return Message(text=f"The Context Product could not answer: {err}")

        text = payload.get("answer") or payload.get("text")
        if not text:
            text = self._render_structured(payload)

        self.status = self._status_line(payload)
        return Message(text=text)

    def build_citations(self) -> Data:
        """The evidence behind the answer, as its own output.

        Separate from the answer on purpose. A flow that pipes only the prose
        into a prompt drops the evidence, and an uncited answer from a system
        built to cite is worse than one from a system that never claimed to.
        """
        payload = self._payload()
        citations = payload.get("citations") or []
        return Data(
            text_key="text",
            data={
                "text": self._render_citations(citations),
                "citations": citations,
                "count": len(citations),
                # Stated rather than left to be inferred from an empty list: an
                # index listing legitimately has no citations, and a grounded
                # answer with none is a finding.
                "note": (
                    "This operation does not produce citations."
                    if payload.get("_operation") not in {"ask_question", "ask_with_live_data"}
                    else "No citations were returned for this answer."
                    if not citations
                    else f"{len(citations)} citation(s) support this answer."
                ),
            },
        )

    def build_trace(self) -> Data:
        """Provenance: which version answered, under which grant, and whether
        the binding is pinned."""
        payload = self._payload()
        binding = payload.get("_binding") or {}
        version = binding.get("product_version_id")

        return Data(
            text_key="text",
            data={
                "text": self._status_line(payload),
                "product_id": self.product_id,
                "operation": payload.get("_operation"),
                "stage": binding.get("stage"),
                "product_version_id": version,
                "pinned": bool(version),
                "ledger_id": payload.get("ledger_id"),
                "grant_id": binding.get("grant_id"),
                # The honest statement. Following the current release is a valid
                # configuration; believing you are pinned when you are not is
                # not, and this is the only place a builder would find out.
                "version_note": (
                    f"Answered from product version {version}."
                    if version
                    else "This grant is NOT pinned to a product version: it "
                         "follows whatever is currently released to this stage, "
                         "so answers will change when a new version is "
                         "published. Pin the grant if this flow needs "
                         "reproducible answers."
                ),
                "writes": "Read-only. Nothing in this flow can edit the product.",
            },
        )

    # ----------------------------------------------------------------- #
    #  The call
    # ----------------------------------------------------------------- #

    def _payload(self) -> dict[str, Any]:
        """One call per question, memoised across the three outputs.

        Without memoisation a flow wiring all three outputs asks the product the
        same question three times — three ledger entries, three charges, and
        three chances for the outputs to describe different answers.

        **Keyed on the question, and that is not optional.** As a tool, a
        supervisor reuses ONE node instance for every call it makes: it sets
        `query`, reads the result, sets a new `query`, reads again. An unkeyed
        cache returns the first question's answer to every later question —
        silently, with a plausible answer and real citations attached to the
        wrong thing. Measured against a live supervisor loop, which is the only
        way this shows up.
        """
        key = (self.operation, (self.query or "").strip(), self.limit, self.depth)
        cache = getattr(self, "_payload_cache", None)
        if cache is None:
            cache = self._payload_cache = {}
        if key not in cache:
            cache[key] = self._invoke()
        return cache[key]

    def _invoke(self) -> dict[str, Any]:
        import httpx

        base = (self.gateway_url or "").rstrip("/")
        tool = _TOOL_FOR.get(self.operation, "ask_question")

        try:
            token = self._token(base)
        except Exception as exc:  # noqa: BLE001
            return {"_error": f"Could not obtain a token: {exc}", "_operation": tool}

        if tool in _NEEDS_QUERY and not (self.query or "").strip():
            return {
                "_error": (
                    f"{self.operation!r} needs a question, query or concept "
                    f"path. The Question field is empty."
                ),
                "_operation": tool,
            }

        args = self._arguments(tool)
        try:
            resp = httpx.post(
                f"{base}/v2/mcp/{self.product_id}",
                headers={"Authorization": f"Bearer {token}"},
                json={
                    "jsonrpc": "2.0", "id": 1, "method": "tools/call",
                    "params": {"name": tool, "arguments": args},
                },
                timeout=_TIMEOUT,
            )
        except Exception as exc:  # noqa: BLE001
            return {"_error": f"The Gateway could not be reached: {exc}",
                    "_operation": tool}

        if resp.status_code >= 400:
            return {"_error": f"HTTP {resp.status_code}: {resp.text[:300]}",
                    "_operation": tool}

        body = resp.json()
        if "error" in body:
            err = body["error"]
            return {"_error": f"{err.get('message', 'refused')}", "_operation": tool}

        result = body.get("result") or {}
        # A refusal arrives as a tool result with `isError`, not as a protocol
        # error, so that a model reads it and explains itself to the human
        # instead of a framework treating it as a transport fault and retrying.
        if result.get("isError"):
            text = ""
            for item in result.get("content") or []:
                text += item.get("text", "")
            return {"_error": text or "The Gateway refused this call.",
                    "_operation": tool}

        payload = result.get("structuredContent")
        if not isinstance(payload, dict):
            payload = {"text": "".join(
                i.get("text", "") for i in (result.get("content") or [])
            )}

        payload["_operation"] = tool
        payload["_binding"] = self._binding(base, token)
        return payload

    def _arguments(self, tool: str) -> dict[str, Any]:
        q = (self.query or "").strip() if self.query else ""
        if tool in {"ask_question", "ask_with_live_data"}:
            return {"question": q}
        if tool == "search_concepts":
            return {"query": q, "limit": int(self.limit or 10)}
        if tool == "get_concept":
            return {"path": q}
        if tool == "traverse_graph":
            return {"from_path": q, "depth": int(self.depth or 2)}
        # `start`, not `from_path`: this walks the graph from an entity TYPE or a
        # record name ("Customer", "Acme Ltd"), not from a concept path.
        if tool == "traverse_context_graph":
            return {"start": q, "depth": int(self.depth or 2)}
        # `term`, not `question`. Sending the wrong key is not an error — the
        # tool answers "Give a business term to locate", which reads as the
        # graph being empty.
        if tool == "locate_data":
            return {"term": q}
        return {}

    def _token(self, base: str) -> str:
        import httpx

        resp = httpx.post(
            f"{base}/v2/oauth/token",
            json={
                "grant_type": "client_credentials",
                "client_id": self.client_id,
                "client_secret": self.client_secret,
            },
            timeout=_TIMEOUT,
        )
        resp.raise_for_status()
        return resp.json()["access_token"]

    def _binding(self, base: str, token: str) -> dict[str, Any]:
        """What the product says about this grant's release binding.

        Fetched rather than assumed, and a failure here is recorded rather than
        defaulted — reporting "pinned" because a lookup failed would be the one
        outcome worse than reporting nothing.
        """
        import httpx

        try:
            resp = httpx.get(
                f"{base}/v2/mcp/{self.product_id}/client-config",
                headers={"Authorization": f"Bearer {token}"},
                timeout=_TIMEOUT,
            )
            resp.raise_for_status()
            return dict(resp.json().get("binding") or {})
        except Exception as exc:  # noqa: BLE001
            return {"unavailable": f"{type(exc).__name__}: {exc}"[:160]}

    # ----------------------------------------------------------------- #
    #  Rendering
    # ----------------------------------------------------------------- #

    def _status_line(self, payload: dict[str, Any]) -> str:
        if err := payload.get("_error"):
            return f"Refused: {err[:120]}"

        binding = payload.get("_binding") or {}
        if binding.get("unavailable"):
            where = "version unknown (binding lookup failed)"
        elif binding.get("product_version_id"):
            where = f"v{str(binding['product_version_id'])[:8]}"
        else:
            where = "UNPINNED — follows the current release"

        n = len(payload.get("citations") or [])
        return f"{payload.get('_operation', '?')} · {where} · {n} citation(s)"

    @staticmethod
    def _render_citations(citations: list) -> str:
        if not citations:
            return ""
        lines = []
        for c in citations:
            if isinstance(c, dict):
                bits = [str(c.get("path") or c.get("title") or "")]
                if c.get("version"):
                    bits.append(f"v{c['version']}")
                if c.get("anchor"):
                    bits.append(str(c["anchor"]))
                lines.append("· " + " ".join(b for b in bits if b))
            else:
                lines.append(f"· {c}")
        return "\n".join(lines)

    @staticmethod
    def _render_structured(payload: dict[str, Any]) -> str:
        """A readable rendering for the operations that return records.

        Kept deliberately plain: this feeds a prompt, and a JSON blob spends an
        agent's context on punctuation.
        """
        # `list_concepts` returns `concepts_by_type`: a dict of node type -> items,
        # not a flat list. Measured against the live Gateway — the flat-list-only
        # renderer reported "no records" over a 104-concept index.
        grouped = payload.get("concepts_by_type")
        if isinstance(grouped, dict) and grouped:
            lines = []
            for node_type, items in grouped.items():
                lines.append(f"{node_type} ({len(items)}):")
                for it in (items or [])[:25]:
                    if isinstance(it, dict):
                        lines.append(f"· {it.get('title') or it.get('path')}")
                if len(items or []) > 25:
                    lines.append(f"… and {len(items) - 25} more")
            return "\n".join(lines)

        for key in ("concepts", "results", "metrics", "index", "nodes"):
            items = payload.get(key)
            if isinstance(items, list) and items:
                lines = [f"{key}:"]
                for it in items[:50]:
                    if isinstance(it, dict):
                        title = it.get("title") or it.get("path") or ""
                        desc = (it.get("description") or "").strip()
                        lines.append(f"· {title}" + (f" — {desc}" if desc else ""))
                    else:
                        lines.append(f"· {it}")
                if len(items) > 50:
                    lines.append(f"… and {len(items) - 50} more")
                return "\n".join(lines)
        return str(payload.get("note") or "The product returned no records.")
