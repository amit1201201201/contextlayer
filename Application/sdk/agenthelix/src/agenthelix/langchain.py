"""LangChain and LangGraph on the platform: the organisation's models, guardrails and traces, through the gateway.

    pip install "agenthelix[langchain]"

    from agenthelix.langchain import ChatHelix, HelixEmbeddings, HelixTracer, guardrail

    chat = ChatHelix(model="gpt-6.1-sol")                    # or HELIX_MODEL; any ChatOpenAI option works
    chain = guardrail("pii-mask") | chat
    chain.invoke("...", config={"callbacks": [HelixTracer()]})
    graph.invoke(state, config={"callbacks": [HelixTracer()]})      # a LangGraph graph, the same way

`ChatHelix` and `HelixEmbeddings` are langchain-openai's classes pointed at the gateway with the app's key, so tools,
structured output and streaming work as they do there. Every call is checked, limited and counted for this app.
`HelixTracer` sends each run (chain, LangGraph node, model call, tool, retriever) as a span of this app's traces.
"""
from __future__ import annotations

import json
import os
import time

from langchain_core.callbacks import BaseCallbackHandler
from langchain_core.runnables import RunnableLambda
from langchain_openai import ChatOpenAI, OpenAIEmbeddings

from . import _gateway, guardrails, trace
from ._gateway import HelixError

__all__ = ["ChatHelix", "GuardrailBlocked", "HelixEmbeddings", "HelixRetriever", "HelixTracer", "agent_runnable",
           "guardrail", "mcp_tools"]


def _named(model: str | None, env: str, what: str) -> str:
    chosen = model or os.environ.get(env)
    if not chosen:
        raise HelixError(400, f"say which {what} to use: model=... or set {env}")
    return chosen


class ChatHelix(ChatOpenAI):
    """A chat model from the organisation's catalogue (`agenthelix.catalog.list("models")`)."""

    def __init__(self, model: str | None = None, **kwargs):
        base, key = _gateway._config()
        super().__init__(model=_named(model, "HELIX_MODEL", "model"), base_url=base, api_key=key, **kwargs)


class HelixEmbeddings(OpenAIEmbeddings):
    """An embedding model from the organisation's catalogue (`agenthelix.catalog.list("embeddings")`)."""

    def __init__(self, model: str | None = None, **kwargs):
        base, key = _gateway._config()
        # Plain strings: the gateway takes text, not langchain-openai's pre-tokenised arrays.
        kwargs.setdefault("check_embedding_ctx_length", False)
        super().__init__(model=_named(model, "HELIX_EMBEDDING_MODEL", "embedding model"), base_url=base,
                         api_key=key, **kwargs)


GuardrailBlocked = guardrails.GuardrailBlocked   # one class: guardrails.guard() raises the same one


def guardrail(name: str | None = None, *, fail_open: bool = False) -> RunnableLambda:
    """A runnable that checks text: passes it on (masked or rewritten when the guardrail did), or raises
    GuardrailBlocked. Takes a string, a message, or a dict with an "input" or "question" field."""

    def run(value):
        text = value if isinstance(value, str) else getattr(value, "content", None)
        if text is None and isinstance(value, dict):
            text = value.get("input") or value.get("question")
        if not isinstance(text, str):
            raise HelixError(400, "guardrail(): give it a string, a message, or a dict with 'input' or 'question'")
        check = guardrails.check(text, guardrail=name, fail_open=fail_open)
        if check.blocked:
            raise GuardrailBlocked(check)
        return check.text

    return RunnableLambda(run, name=f"guardrail {name or ''}".strip())


def mcp_tools(server: str) -> list:
    """A bound MCP server's tools (the binding's allowlist) as LangChain tools, each call made through the
    platform. Give them to an agent: `create_react_agent(ChatHelix(), mcp_tools("jira"))`."""
    from langchain_core.tools import StructuredTool

    from . import mcp

    def tool(spec: dict) -> StructuredTool:
        def run(**arguments) -> str:
            result = mcp.call(server, spec["name"], **arguments)
            text = "".join(i.get("text", "") for i in result.get("content") or [] if isinstance(i, dict))
            return text or json.dumps(result, default=str)

        return StructuredTool(name=spec["name"], description=spec.get("description") or spec["name"], func=run,
                              args_schema=spec.get("inputSchema") or {"type": "object", "properties": {}})

    return [tool(spec) for spec in mcp.tools(server)]


def HelixRetriever(knowledge_base: str, *, k: int = 4, filter: dict | None = None):  # noqa: N802,A002
    """A LangChain retriever over a bound knowledge base: `create_retrieval_chain(HelixRetriever("hr-handbook"), ...)`."""
    from langchain_core.documents import Document
    from langchain_core.retrievers import BaseRetriever

    from . import retrieval

    class _Retriever(BaseRetriever):
        def _get_relevant_documents(self, query, *, run_manager=None):
            return [Document(page_content=h.get("text") or "", metadata={**(h.get("metadata") or {}),
                                                                         "score": h.get("score")})
                    for h in retrieval.search(knowledge_base, query, k=k, filter=filter)]

    return _Retriever()


def agent_runnable(agent: str) -> RunnableLambda:
    """A bound canvas agent as a runnable over {"messages": [...]} (or a plain string): a worker for
    `agenthelix.patterns.supervisor`, or a step in any chain. It sends the last message and returns the reply."""
    from langchain_core.messages import AIMessage

    from . import agents

    def run(value):
        if isinstance(value, str):
            return agents.invoke(agent, value)["output"]
        messages = value.get("messages") or []
        last = messages[-1] if messages else ""
        text = getattr(last, "content", None) or (last[1] if isinstance(last, tuple) else str(last))
        return {"messages": [AIMessage(agents.invoke(agent, text)["output"] or "", name=agent)]}

    return RunnableLambda(run, name=f"agent {agent}")


def _text(value) -> str | None:
    if value is None or isinstance(value, str):
        return value
    try:
        return json.dumps(value, default=str)[:8000]
    except (TypeError, ValueError):
        return str(value)[:8000]


class HelixTracer(BaseCallbackHandler):
    """LangChain and LangGraph runs as spans of this app's traces, nested as they ran (under the current
    `trace.span`, if any). Never breaks the run: spans are dropped quietly when the platform is unreachable."""

    def __init__(self) -> None:
        self._open: dict = {}

    def _start(self, kind: str, serialized, value, run_id, parent_run_id, kwargs) -> None:
        serialized = serialized or {}
        name = kwargs.get("name") or serialized.get("name") or (serialized.get("id") or [kind])[-1]
        parent = self._open.get(parent_run_id) or trace.current()
        self._open[run_id] = trace.Span(str(name), kind, _text(value), {}, parent)

    def _end(self, run_id, output=None, error: BaseException | None = None, **fields) -> None:
        span = self._open.pop(run_id, None)
        if span is None:
            return
        if error is not None:
            span.status, span.output = "error", f"{type(error).__name__}: {error}"
        else:
            span.output = _text(output)
        for field, value in fields.items():
            setattr(span, field, value)
        trace._enqueue(span.record(int((time.time() - span.start) * 1000)))

    # chains and LangGraph nodes
    def on_chain_start(self, serialized, inputs, *, run_id, parent_run_id=None, **kwargs):
        self._start("chain", serialized, inputs, run_id, parent_run_id, kwargs)

    def on_chain_end(self, outputs, *, run_id, **kwargs):
        self._end(run_id, outputs)

    def on_chain_error(self, error, *, run_id, **kwargs):
        self._end(run_id, error=error)

    # model calls
    def on_chat_model_start(self, serialized, messages, *, run_id, parent_run_id=None, **kwargs):
        last = messages[0][-1].content if messages and messages[0] else None
        self._start("llm", serialized, last, run_id, parent_run_id, kwargs)

    def on_llm_start(self, serialized, prompts, *, run_id, parent_run_id=None, **kwargs):
        self._start("llm", serialized, prompts[-1] if prompts else None, run_id, parent_run_id, kwargs)

    def on_llm_end(self, response, *, run_id, **kwargs):
        meta = response.llm_output or {}
        first = response.generations[0][0] if response.generations and response.generations[0] else None
        usage = meta.get("token_usage") or {}
        self._end(run_id, first.text if first else None, model=meta.get("model_name"),
                  usage={k: usage.get(k) for k in ("prompt_tokens", "completion_tokens")} if usage else None)

    def on_llm_error(self, error, *, run_id, **kwargs):
        self._end(run_id, error=error)

    # tools and retrievers
    def on_tool_start(self, serialized, input_str, *, run_id, parent_run_id=None, **kwargs):
        self._start("tool", serialized, input_str, run_id, parent_run_id, kwargs)

    def on_tool_end(self, output, *, run_id, **kwargs):
        self._end(run_id, getattr(output, "content", output))

    def on_tool_error(self, error, *, run_id, **kwargs):
        self._end(run_id, error=error)

    def on_retriever_start(self, serialized, query, *, run_id, parent_run_id=None, **kwargs):
        self._start("retrieval", serialized, query, run_id, parent_run_id, kwargs)

    def on_retriever_end(self, documents, *, run_id, **kwargs):
        self._end(run_id, f"{len(documents)} document(s)")

    def on_retriever_error(self, error, *, run_id, **kwargs):
        self._end(run_id, error=error)
