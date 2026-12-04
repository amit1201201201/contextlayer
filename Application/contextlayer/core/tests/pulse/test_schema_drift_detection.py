"""What rediscovery can see — the four changes it previously could not.

The active discovery route carried its own comparison that diffed the set of
column NAMES. Four things were therefore invisible, and each is a different kind
of wrong:

* **a column whose TYPE changed** — the name set is identical, so nothing fired.
  A metric that summed an integer now sums something else and the query still
  succeeds, which makes a retype more dangerous than a drop;
* **an object that was REMOVED** — `disappeared_at` existed on the row and
  nothing on this path ever set it, so a dropped table stayed selectable as a
  product source forever;
* **a file whose CONTENT changed** — a file's "columns" are its metadata
  (filename, extension, size_bytes, relative_path) and those NAMES never move,
  so a rewritten document looked identical to its old self;
* **two objects of the same name in different schemas** — the richer helper
  keyed on name alone and reported one as a retype of the other on every run.

Meanwhile `spi.diff_schema` already handled retypes and removals, and had no
callers. Two implementations of "what changed", and the live one was weaker —
the same shape of defect this codebase has produced repeatedly.
"""

from __future__ import annotations

from app.connect.spi import DiscoveredObject, diff_schema


def _prev(name, cols, *, schema=None, content_hash=None, kind="table"):
    return {"object_name": name, "schema_name": schema, "object_kind": kind,
            "columns": cols, "content_hash": content_hash}


def _cur(name, cols, *, schema=None, content_hash=None, kind="table"):
    o = DiscoveredObject(object_kind=kind, object_name=name, schema_name=schema,
                         columns=cols)
    o.content_hash = content_hash
    return o


def _kinds(events):
    return {e["change_kind"] for e in events}


class TestTheFourBlindSpots:
    def test_a_column_type_change_is_detected(self):
        prev = [_prev("orders", [{"name": "total", "type": "integer"}])]
        cur = [_cur("orders", [{"name": "total", "type": "text"}])]

        events = diff_schema(prev, cur)
        assert "column_retyped" in _kinds(events)
        e = next(x for x in events if x["change_kind"] == "column_retyped")
        assert e["detail"] == {"column": "total", "from": "integer", "to": "text"}
        assert e["breaking"] is True, (
            "a retype is breaking: the query still succeeds and the number is wrong"
        )

    def test_a_removed_object_is_detected(self):
        events = diff_schema([_prev("gone", []), _prev("stays", [])],
                             [_cur("stays", [])])
        removed = [e for e in events if e["change_kind"] == "object_removed"]
        assert [e["object_name"] for e in removed] == ["gone"]
        assert removed[0]["breaking"] is True

    def test_a_modified_file_is_detected_by_content(self):
        """The case that matters most for a document corpus: same name, same
        size class, different words."""
        prev = [_prev("policy.md", [{"name": "filename", "type": "text"}],
                      kind="document", content_hash="aaa")]
        cur = [_cur("policy.md", [{"name": "filename", "type": "text"}],
                    kind="document", content_hash="bbb")]

        events = diff_schema(prev, cur)
        assert "content_changed" in _kinds(events)
        assert next(e for e in events
                    if e["change_kind"] == "content_changed")["breaking"] is True

    def test_same_name_in_two_schemas_is_not_a_change(self):
        cols = [{"name": "id", "type": "integer"}]
        prev = [_prev("orders", cols, schema="public"),
                _prev("orders", cols, schema="staging")]
        cur = [_cur("orders", cols, schema="public"),
               _cur("orders", cols, schema="staging")]

        assert diff_schema(prev, cur) == [], (
            "keyed on name alone, one schema's table reads as a change to the "
            "other's on every single run"
        )


class TestItStillSeesWhatItAlwaysSaw:
    def test_a_new_object(self):
        assert "object_added" in _kinds(diff_schema([], [_cur("new", [])]))

    def test_an_added_column(self):
        events = diff_schema(
            [_prev("t", [{"name": "a", "type": "int"}])],
            [_cur("t", [{"name": "a", "type": "int"}, {"name": "b", "type": "int"}])],
        )
        assert "column_added" in _kinds(events)
        assert next(e for e in events
                    if e["change_kind"] == "column_added")["breaking"] is False

    def test_a_removed_column(self):
        events = diff_schema(
            [_prev("t", [{"name": "a", "type": "int"}, {"name": "b", "type": "int"}])],
            [_cur("t", [{"name": "a", "type": "int"}])],
        )
        assert "column_removed" in _kinds(events)


class TestNoFalsePositives:
    def test_an_unchanged_estate_raises_nothing(self):
        """An unchanged source must cost no events and no LLM work. Noise here
        becomes a review queue nobody reads."""
        cols = [{"name": "a", "type": "int"}, {"name": "b", "type": "text"}]
        snap = [_prev("t", cols, schema="public", content_hash="h")]
        cur = [_cur("t", cols, schema="public", content_hash="h")]
        assert diff_schema(snap, cur) == []

    def test_a_first_sighting_of_a_hash_is_not_a_change(self):
        """Rolling out fingerprinting must not report every existing object as
        modified on the first pass after deployment."""
        prev = [_prev("policy.md", [], kind="document", content_hash=None)]
        cur = [_cur("policy.md", [], kind="document", content_hash="new")]
        assert "content_changed" not in _kinds(diff_schema(prev, cur))


class TestTheRouteUsesTheOneComparison:
    def test_discovery_calls_diff_schema(self):
        import inspect

        from app.api import build_routes

        src = inspect.getsource(build_routes.discover_connection)
        assert "diff_schema(" in src, "the route grew a second comparison again"

    def test_discovery_tombstones_what_vanished(self):
        import inspect

        from app.api import build_routes

        src = inspect.getsource(build_routes.discover_connection)
        assert "disappeared_at = now()" in src

    def test_the_change_kind_reaches_the_classifier(self):
        """`risk.classify` reads `detail["change"]`; the route only ever put the
        kind in `op`, so every event classified as though nothing structural had
        happened."""
        import inspect

        from app.api import build_routes

        src = inspect.getsource(build_routes.discover_connection)
        assert '"change": c["change_kind"]' in src


class TestRiskUnderstandsTheNewKinds:
    def test_a_retype_is_review_required(self):
        from app.pulse import risk

        cls, why = risk.classify("schema_change", {
            "change": "column_retyped", "column": "total",
            "from": "integer", "to": "text"})
        assert cls == risk.REVIEW_REQUIRED
        assert "type" in why

    def test_a_content_change_is_review_required(self):
        from app.pulse import risk

        cls, why = risk.classify("schema_change", {"change": "content_changed"})
        assert cls == risk.REVIEW_REQUIRED
        assert "citation" in why or "passage" in why

    def test_a_removed_object_is_blocked(self):
        from app.pulse import risk

        cls, _ = risk.classify("schema_change", {"change": "object_removed"})
        assert cls == risk.BLOCKED

    def test_the_older_aggregate_shape_still_classifies(self):
        """Events already in the Pulse tab carry `added`/`removed` lists. They
        must not all fall through to 'shape unknown' after this change."""
        from app.pulse import risk

        cls, _ = risk.classify("schema_change", {"removed": ["price"]})
        assert cls == risk.REVIEW_REQUIRED
