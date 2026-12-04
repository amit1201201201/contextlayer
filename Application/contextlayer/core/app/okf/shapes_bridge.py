"""One-way adapter from the SHACL shapes to the JSON Schema generator.

A thin module rather than a direct import, so `app.okf` does not depend on
`app.graph`. The OKF layer is the part of this platform that a customer might
lift out and run against a bundle on disk with no database behind it; making it
import the graph package would end that.
"""

from __future__ import annotations

from typing import Any


def shape_for(node_type: str) -> list[dict[str, Any]]:
    """The SHACL shape rules for a node type, or an empty list."""
    try:
        from ..graph.shapes import SHAPES  # noqa: PLC0415
    except ImportError:  # pragma: no cover
        # Running standalone against a bundle on disk. The generated schema is
        # then the OKF common contract only, which is correct rather than
        # degraded — there are no platform shapes to reflect.
        return []
    return list(SHAPES.get(node_type, []))
