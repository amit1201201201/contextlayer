"""Two decisions that cost money or trust when they are wrong.

**The enrichment fingerprint decides what a rebuild costs.** Describing a table
is the only expensive part of building a context graph over a database, so the
cache key has to move when the schema moves and stay still when it does not. Too
eager and a nightly rebuild re-describes an unchanged estate every night; too
lazy and a consumer reads prose about columns that are gone.

**Version pinning decides what a released consumer sees.** Neo4j cannot be read
"as of" a timestamp the way concepts can, so a freeze copies the graph. If a
pinned grant still reads the live name, that copy bought nothing and a UAT
consumer gets development data with nothing to mark it as such.
"""

from __future__ import annotations

import uuid
from types import SimpleNamespace

from app.graph import graph_enrich


def _catalogue(columns=("id", "name"), types=None, fks=(), rows=100):
    return {
        "sales.customers": {
            "connection": "wh",
            "schema": "sales",
            "table": "customers",
            "columns": list(columns),
            "column_types": types or {c: "text" for c in columns},
            "foreign_keys": list(fks),
            "rows": rows,
        }
    }


class TestEnrichmentCacheKey:
    def test_row_growth_does_not_re_enrich(self) -> None:
        """A table that grew overnight has not changed what it MEANS.

        A fingerprint that moved on volume would re-describe the whole estate
        daily, for prose that would come back the same.
        """
        before = graph_enrich.fingerprint(_catalogue(rows=100))
        after = graph_enrich.fingerprint(_catalogue(rows=50_000_000))
        assert before == after

    def test_a_new_column_does_re_enrich(self) -> None:
        """This is the moment the cached description is genuinely stale."""
        before = graph_enrich.fingerprint(_catalogue())
        after = graph_enrich.fingerprint(_catalogue(columns=("id", "name", "status")))
        assert before != after

    def test_a_changed_type_re_enriches(self) -> None:
        """`created_at` as text and as timestamptz are different facts about
        the column, and a description written for one misleads about the other."""
        before = graph_enrich.fingerprint(_catalogue(types={"id": "int", "name": "text"}))
        after = graph_enrich.fingerprint(_catalogue(types={"id": "text", "name": "text"}))
        assert before != after

    def test_a_new_foreign_key_re_enriches(self) -> None:
        """A declared key is a join the enrichment should stop inferring."""
        before = graph_enrich.fingerprint(_catalogue())
        after = graph_enrich.fingerprint(
            _catalogue(fks=[{"column": "id", "references_table": "o",
                             "references_column": "cid"}])
        )
        assert before != after

    def test_column_order_does_not_re_enrich(self) -> None:
        """Discovery does not promise an order, and a hash that depended on one
        would re-describe the estate whenever a driver changed its mind."""
        a = graph_enrich.fingerprint(_catalogue(columns=("id", "name")))
        b = graph_enrich.fingerprint(_catalogue(columns=("name", "id")))
        assert a == b


class TestModelNameMatching:
    """A model answers about `orders` when asked about `sales.orders`.

    All three forms mean one table, and discarding two of them would throw away
    work that was correct.
    """

    def test_the_qualified_name_matches(self) -> None:
        assert graph_enrich._match_table("sales.customers", _catalogue()) == "sales.customers"

    def test_a_bare_name_matches_its_qualified_table(self) -> None:
        assert graph_enrich._match_table("customers", _catalogue()) == "sales.customers"

    def test_case_does_not_matter(self) -> None:
        assert graph_enrich._match_table("Sales.Customers", _catalogue()) == "sales.customers"

    def test_a_table_nothing_grounds_is_not_invented(self) -> None:
        """A model describing a table we never asked about must not create an
        entry — nothing is grounded in it, so it would describe a table this
        product does not read."""
        assert graph_enrich._match_table("hr.employees", _catalogue()) is None


class _Scoped:
    """Just enough session to resolve a version row."""

    def __init__(self, row):
        self._row = row
        self.session = self

    def execute(self, *_a, **_k):
        row = self._row

        class _R:
            @staticmethod
            def mappings():
                class _M:
                    @staticmethod
                    def first():
                        return row

                return _M()

        return _R()


class TestVersionPinning:
    def test_an_unpinned_grant_reads_the_live_graph(self) -> None:
        from app.graph.graph_mcp import _pinned_graph_id

        gid, version = _pinned_graph_id(_Scoped(None), None, "my-graph")
        assert (gid, version) == ("my-graph", None)

    def test_a_pinned_grant_reads_the_version_snapshot(self) -> None:
        """The whole point of copying the graph at freeze.

        A pinned grant that kept reading the live name would receive whatever
        dev last rebuilt — approved and unapproved data indistinguishable.
        """
        from app.graph.graph_mcp import _pinned_graph_id

        grant = SimpleNamespace(product_version_id=uuid.uuid4())
        scoped = _Scoped({"version": "1.2.0", "stage": "prod"})
        gid, version = _pinned_graph_id(scoped, grant, "my-graph")
        assert gid == "my-graph@1.2.0"
        assert version == "1.2.0"

    def test_a_version_that_no_longer_exists_falls_back(self) -> None:
        from app.graph.graph_mcp import _pinned_graph_id

        grant = SimpleNamespace(product_version_id=uuid.uuid4())
        gid, version = _pinned_graph_id(_Scoped(None), grant, "my-graph")
        assert (gid, version) == ("my-graph", None)

    def test_the_snapshot_name_is_derivable_from_the_version_alone(self) -> None:
        """Derived rather than stored, so a snapshot cannot be orphaned by a row
        that lost its pointer."""
        from app.api.release_routes import version_graph_id

        assert version_graph_id("my-graph", "1.2.0") == "my-graph@1.2.0"
