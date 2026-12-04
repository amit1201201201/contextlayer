"""Read the text of a document (PDF, image, Office file) with the platform's Document Intelligence resource.

    from agenthelix import ocr

    text = ocr.read("scan.pdf")                  # a path, or bytes
    text = ocr.read(upload_bytes, filename="claim.png")

Nothing to bind: every app may use it (decision 7). The document is not kept. Up to 20 MB.
"""
from __future__ import annotations

import base64
from pathlib import Path

from . import _gateway, trace
from ._gateway import HelixError

__all__ = ["HelixError", "read"]


def read(document: str | Path | bytes, *, filename: str | None = None) -> str:
    if not isinstance(document, (bytes, bytearray)):
        path = Path(document)
        document, filename = path.read_bytes(), filename or path.name
    with trace.span(f"ocr {filename or 'document'}", kind="tool", input=f"{len(document)} bytes") as span:
        out = _gateway.request("POST", "/ocr/read", {"content_base64": base64.b64encode(document).decode(),
                                                     "filename": filename}, timeout=300)
        span.output = f"{out.get('characters', 0)} characters"
    return out["text"]
