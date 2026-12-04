"""A Row only carries the columns somebody selected.

`_ingest_document` reads its object by ATTRIBUTE. A SQLAlchemy Row raises
`AttributeError` for a column that was never in the SELECT — not at the top of
the function where it would be obvious, but wherever the attribute is first
touched, which here is five statements in, after the file has been read and the
concept path built.

`keep_going` then swallows it as one failed item. The visible result was a
document that converts perfectly well producing no passages, no error on screen,
and no reason anywhere: pressing "Read documents" appeared to do nothing.

This is statically checkable, so it is checked statically.
"""

from __future__ import annotations

import inspect
import re

from app.api import graph_build_routes
from app.graph import compile_stages


def _attributes_read_off(func_name: str) -> set[str]:
    """Every `obj.<attr>` the named function touches."""
    body = inspect.getsource(getattr(compile_stages, func_name))
    return set(re.findall(r"\bobj\.([a-z_]+)", body))


def _columns_selected_by(func) -> set[str]:
    """Every `o.<column>` a function's SQL asks for."""
    return set(re.findall(r"\bo\.([a-z_]+)", inspect.getsource(func)))


def test_read_sources_selects_every_column_the_ingest_reads() -> None:
    needed = _attributes_read_off("_ingest_document")
    selected = _columns_selected_by(graph_build_routes.read_sources)
    missing = needed - selected
    assert not missing, (
        f"read_sources hands `_ingest_document` a Row without {sorted(missing)}. "
        f"It will raise AttributeError partway through the ingest and be "
        f"swallowed as a generic failure."
    )


def test_the_checkpoint_column_is_selected_too() -> None:
    """Without `content_hash` the resume key is always None, so every build
    re-reads every document — expensive, and silently so."""
    assert "content_hash" in _columns_selected_by(graph_build_routes.read_sources)


class TestTheOutcomeReachesTheCaller:
    def test_a_failure_carries_its_real_reason(self) -> None:
        """"the write failed" made an AttributeError indistinguishable from a
        corrupt PDF, and neither was actionable."""
        source = inspect.getsource(graph_build_routes.read_sources)
        assert "type(exc).__name__" in source
        assert 'why or "the write failed"' in source

    def test_the_savepoint_still_rolls_back(self) -> None:
        """Catching the reason must not stop `keep_going` doing its job — on
        PostgreSQL one raised statement aborts the whole transaction."""
        source = inspect.getsource(graph_build_routes.read_sources)
        caught = source.index("why = f\"{type(exc).__name__}")
        reraised = source.index("raise", caught)
        assert reraised > caught, "the exception must be re-raised into keep_going"

    def test_ingested_but_unreadable_is_not_reported_as_read(self) -> None:
        """The concept lands and the passages do not. Counting it as read
        leaves somebody looking at "1 read, 0 passages" with no explanation."""
        source = inspect.getsource(graph_build_routes.read_sources)
        assert "document_unreadable" in source

    def test_the_narration_is_not_thrown_away(self) -> None:
        """`emit=lambda _: None` discarded the only account of what happened."""
        source = inspect.getsource(graph_build_routes.read_sources)
        assert "emit=lambda _: None" not in source
