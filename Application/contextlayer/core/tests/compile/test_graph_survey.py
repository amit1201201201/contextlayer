"""A zero must mean zero.

This is the bug the screen actually shipped with: four different situations —
nothing chosen, chosen but never scanned, genuinely empty, and the resolver
raising — all arrived at the operator as `0 structured, 0 documents`. Each has a
different remedy (pick a source, run discovery, pick a different source, retry),
so a reader shown the wrong one takes the wrong action and the screen keeps
agreeing with them.

A count that means *I could not tell* is worse than an error, because it reads
as a fact about the product.
"""

from __future__ import annotations

from types import SimpleNamespace

from app.graph import graph_pipeline as gp

PRODUCT = "p-1"


def _conn(name, kind="postgres", objects=0, cid=None):
    return SimpleNamespace(id=cid or name, name=name, connector_kind=kind, objects=objects)


class _Session:
    """Answers the two queries `survey` makes after it has resolved sources."""

    def __init__(self, kinds=(), passages=0):
        self._kinds = kinds
        self._passages = passages
        self.session = self

    def execute(self, statement, params=None):
        sql = str(statement)
        if "helix_discovered_objects" in sql:
            rows = [SimpleNamespace(object_kind=k, n=v) for k, v in self._kinds]
            return SimpleNamespace(all=lambda: rows)
        return SimpleNamespace(scalar=lambda: self._passages)


def _resolve(monkeypatch, rows, bound):
    from app.api import product_routes

    monkeypatch.setattr(
        product_routes, "_resolve_sources",
        lambda *_a, **_k: (rows, {"bound_ids": set(bound)}),
    )


class TestTheFourStates:
    def test_nothing_chosen_says_so_and_says_what_is_available(
        self, monkeypatch
    ) -> None:
        _resolve(monkeypatch, [_conn("warehouse"), _conn("drive", "files")], bound=[])
        out = gp.survey(_Session(), product_id=PRODUCT)
        assert out["chosen"] == 0
        assert out["available"] == 2
        assert out["error"] is None

    def test_chosen_but_never_scanned_is_named(self, monkeypatch) -> None:
        """The remedy is a scan, not a different selection — opposite actions."""
        _resolve(monkeypatch, [_conn("warehouse", objects=0)], bound=["warehouse"])
        out = gp.survey(_Session(), product_id=PRODUCT)
        assert out["chosen"] == 1
        assert out["undiscovered"] == ["warehouse"]

    def test_a_scanned_source_reports_what_it_holds(self, monkeypatch) -> None:
        _resolve(monkeypatch, [_conn("drive", "files", objects=3)], bound=["drive"])
        out = gp.survey(
            _Session(kinds=[("text", 3)], passages=10), product_id=PRODUCT
        )
        assert out["documents"] == 3
        assert out["passages"] == 10
        assert out["undiscovered"] == []
        assert out["error"] is None

    def test_a_resolver_failure_is_an_error_not_a_count(self, monkeypatch) -> None:
        """The regression this file exists for.

        The old code caught this and returned zeros, so a broken resolver was
        indistinguishable from a product with no sources — and the screen
        confidently told the operator to go and choose one.
        """
        from app.api import product_routes

        def _boom(*_a, **_k):
            raise RuntimeError("connection pool exhausted")

        monkeypatch.setattr(product_routes, "_resolve_sources", _boom)
        out = gp.survey(_Session(), product_id=PRODUCT)
        assert out["error"]
        assert "pool exhausted" in out["error"]


class TestKindRouting:
    def test_tables_are_context_and_documents_are_records(self, monkeypatch) -> None:
        """The split the whole design rests on. Routing a table to the records
        side would extract rows into the graph — the one thing a context layer
        exists not to do."""
        _resolve(monkeypatch, [_conn("mixed", objects=9)], bound=["mixed"])
        out = gp.survey(
            _Session(kinds=[("table", 5), ("text", 3), ("pdf", 1)]), product_id=PRODUCT
        )
        assert out["structured"] == 5
        assert out["documents"] == 4

    def test_an_unfamiliar_kind_is_treated_as_structured(self, monkeypatch) -> None:
        """Structured is the safe default: it grounds an entity in a table and
        copies nothing. Guessing 'document' would send an unknown object into
        record extraction, which reads its content."""
        _resolve(monkeypatch, [_conn("odd", objects=1)], bound=["odd"])
        out = gp.survey(_Session(kinds=[("widget", 1)]), product_id=PRODUCT)
        assert out["structured"] == 1
        assert out["documents"] == 0


class TestTheGraphTargetIsNotASource:
    def test_the_neo4j_target_is_not_offered_as_a_source(self, monkeypatch) -> None:
        """The store the graph is WRITTEN to is not an input to itself.

        The catalogue is a flat list of active connections, so the Neo4j target
        sat in the picker beside the databases and counted toward "2 sources" —
        inviting an operator to bind it, get a product that reads nothing, and
        have nothing on screen explain why.
        """
        _resolve(
            monkeypatch,
            [_conn("kb", "neo4j"), _conn("Kbtest", "files", objects=1)],
            bound=["Kbtest"],
        )
        out = gp.survey(_Session(kinds=[("text", 1)]), product_id=PRODUCT)
        assert out["available"] == 1
        assert out["chosen"] == 1

    def test_a_target_bound_by_mistake_is_not_counted_as_scanned(
        self, monkeypatch
    ) -> None:
        """It has no discoverable objects, so it must not appear as a source
        awaiting discovery either — there is nothing to discover."""
        _resolve(monkeypatch, [_conn("kb", "neo4j")], bound=["kb"])
        out = gp.survey(_Session(), product_id=PRODUCT)
        assert out["chosen"] == 0
        assert out["undiscovered"] == []


def test_no_product_is_an_empty_survey_not_a_crash() -> None:
    assert gp.survey(_Session(), product_id=None)["error"] is None
