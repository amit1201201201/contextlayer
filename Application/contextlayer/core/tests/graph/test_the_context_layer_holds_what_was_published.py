"""The Atlas's context layer must hold everything the sync published.

`node_layer` classified by node type, and `_CONTEXT_NODES` lists two: `Policy`
and `Guardrail`. The Context Studio publishes NINE kinds onto FIVE types — those
two, plus `Process` (procedure), `Glossary Term` (terminology) and
`Anti-Pattern` (anti_pattern), which already existed because the semantic build
writes them too.

So 43 of 110 published artifacts were drawn in the meaning layer, mixed in with
the model they had just been approved to govern, and the Atlas reported
`Context · 67` for a product with 110. Nothing failed; the number was simply
smaller than the truth, and only a reader who counted would notice.

Adding those three types to `_CONTEXT_NODES` makes the same error in the other
direction — every Glossary Term the SEMANTIC build produced would be filed as
approved context. The path separates them exactly: `context/` is written by the
sync and by nothing else.
"""
from __future__ import annotations

import pytest

from app.context.sync import FOLDER, NODE_TYPE
from app.graph.layers import node_layer


@pytest.mark.parametrize("kind", sorted(NODE_TYPE))
def test_every_published_kind_lands_in_the_context_layer(kind):
    path = f"{FOLDER[kind]}/some-artifact"
    assert node_layer(NODE_TYPE[kind], path) == "context", (
        f"{kind} publishes as {NODE_TYPE[kind]!r} at {path!r} and was not "
        f"drawn in the context layer"
    )


def test_the_uploaded_documents_are_context_too():
    """They are the evidence the layer is grounded in, not estate."""
    assert node_layer("Document", "context/documents/hr_standard") == "context"


@pytest.mark.parametrize("node_type,path,expected", [
    # The SEMANTIC build writes these three types outside `context/`, and they
    # must stay where they are — this is the half that fails if the fix is a
    # wider `_CONTEXT_NODES`.
    ("Glossary Term", "glossary/hrbp", "semantic"),
    ("Process", "processes/payroll-run", "semantic"),
    ("Anti-Pattern", "rules/do-not-join-on-grade", "semantic"),
    ("Business Rule", "rules/headcount", "semantic"),
    ("Entity", "entities/employee", "business"),
    ("Source Table", "okf_hr_core/tables/public--employees", "technical"),
    ("Document", "okf_hr_core/documents/spec", "technical"),
])
def test_concepts_outside_the_context_directory_keep_their_layer(
    node_type, path, expected,
):
    assert node_layer(node_type, path) == expected


def test_the_path_is_optional():
    """Callers that have only a type still get the old answer."""
    assert node_layer("Policy") == "context"
    assert node_layer("Entity") == "business"
    assert node_layer("Glossary Term") == "semantic"
