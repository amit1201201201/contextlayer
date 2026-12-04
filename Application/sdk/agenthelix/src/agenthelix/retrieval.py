"""Search the knowledge bases and knowledge graphs bound to this app (`helix bind knowledge-base|graph <name>`).

    from agenthelix import retrieval

    for hit in retrieval.search("hr-handbook", "probation period for G5", k=5):
        hit["text"], hit["score"], hit["metadata"]

    retrieval.graph_search("hr-graph", "who approves leave?")      # entities with their neighbours

The platform embeds the query with the model the index was built with (recorded on the binding) and picks the
index, namespace or graph for the app's stage. The app never names them. LangChain:
`agenthelix.langchain.HelixRetriever("hr-handbook")`.
"""
from __future__ import annotations

from urllib.parse import quote

from . import _gateway, trace
from ._gateway import HelixError

__all__ = ["HelixError", "graph_search", "search"]


def search(knowledge_base: str, query: str, *, k: int = 4, filter: dict | None = None,  # noqa: A002
           text_key: str = "text") -> list[dict]:
    """The `k` passages closest to `query`: [{"text", "score", "metadata", ...}]."""
    with trace.span(f"retrieve {knowledge_base}", kind="retrieval", input=query) as span:
        body = {"query": query, "k": k, "text_key": text_key} | ({"filter": filter} if filter else {})
        hits = _gateway.request("POST", f"/retrieval/{quote(knowledge_base, safe='')}/search", body)["results"]
        span.output = f"{len(hits)} passage(s)"
    return hits


def graph_search(graph: str, query: str, *, k: int = 10, search_type: str | None = None, hops: int = 2,
                 include_source_chunks: bool = True) -> list[dict]:
    """Entities for `query` with their neighbours. search_type: vector_similarity, keyword or hybrid (default:
    vector when the graph was bound with an embedding model, else keyword)."""
    with trace.span(f"graph {graph}", kind="retrieval", input=query) as span:
        body = {"query": query, "k": k, "hops": hops, "include_source_chunks": include_source_chunks} | (
            {"search_type": search_type} if search_type else {})
        hits = _gateway.request("POST", f"/graph/{quote(graph, safe='')}/search", body)["results"]
        span.output = f"{len(hits)} entit(ies)"
    return hits
