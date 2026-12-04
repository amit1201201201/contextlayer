"""Embeddings through the platform, counted for this app and traced.

    from agenthelix import embeddings

    vector = embeddings.embed("hello", model="text-embedding-3-large")        # one text -> one vector
    vectors = embeddings.embed(["a", "b"])                                     # model from HELIX_EMBEDDING_MODEL
"""
from __future__ import annotations

import os

from . import _gateway, trace
from ._gateway import HelixError

__all__ = ["HelixError", "embed"]


def embed(texts, *, model: str | None = None, dimensions: int | None = None):
    single = isinstance(texts, str)
    model = model or os.environ.get("HELIX_EMBEDDING_MODEL")
    if not model:
        raise HelixError(400, "say which model to use: embeddings.embed(..., model=...) or set HELIX_EMBEDDING_MODEL")
    batch = [texts] if single else list(texts)
    with trace.span(f"embeddings {model}", kind="embedding", input=f"{len(batch)} text(s)") as span:
        body = {"model": model, "input": batch} | ({"dimensions": dimensions} if dimensions else {})
        raw = _gateway.request("POST", "/embeddings", body)
        vectors = [d["embedding"] for d in sorted(raw.get("data") or [], key=lambda d: d.get("index", 0))]
        span.model, span.usage, span.output = model, raw.get("usage") or {}, f"{len(vectors)} vector(s)"
    return vectors[0] if single else vectors
