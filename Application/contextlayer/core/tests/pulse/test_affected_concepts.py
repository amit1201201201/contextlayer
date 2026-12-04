"""The blast radius Pulse writes into a derivation job.

Built as a real fixture in a transaction that rolls back, because every claim
here is about what a SQL predicate returns and a source-level assertion would
not have caught any of the three defects these tests pin down:

* the seed matched a business *title* against a *table name*, so a change to
  `payslips` never reached the concept called `Payslip` — the rename the
  ontology engine exists to make was invisible to the planner that must react
  to it;
* the closure walk filtered its EDGES for currency but never its CONCEPTS, so
  superseded revisions entered the radius;
* the same walk had no layer filter, one query below a roots query that has one
  and a comment explaining why.
"""
from __future__ import annotations

import uuid

import pytest
from sqlalchemy import text

from app.pulse import events


class _Scoped:
    """The two attributes `_affected_concepts` actually uses."""

    def __init__(self, session, org_id):
        self.session = session
        self.org_id = org_id


@pytest.fixture
def lake(owner_engine, org_a):
    """A lake with two products, four concepts, three edges and two mappings.

    ``payslips`` (a Source Table mirror) ← ``Payslip`` (Entity, mapped to two
    columns) ← ``Average gross pay`` (Metric, grounded at TABLE granularity with
    no column evidence). Product B holds its own ``Payslip`` in its own layer,
    and one superseded revision sits alongside the live one.
    """
    ids = {k: uuid.uuid4() for k in (
        "lake", "prod_a", "prod_b", "ws", "conn", "obj",
        "mirror", "entity", "metric", "mirror_b", "entity_b", "stale",
    )}
    with owner_engine.begin() as c:
        c.execute(text("SELECT set_config('app.org_id', :o, true)"), {"o": str(org_a)})
        c.execute(text("SELECT set_config('app.bypass_rls', 'off', true)"))

        # `workspace_id` points at the PLATFORM lineage's workspace table, which
        # this migration lineage cannot create — so an existing one is borrowed
        # rather than invented.
        ws = c.execute(text(
            "SELECT workspace_id FROM helix_lakes WHERE org_id = :o LIMIT 1"),
            {"o": org_a}).scalar()
        if ws is None:
            pytest.skip("no workspace in this org to hang a fixture lake from")

        tag = ids["lake"].hex[:8]
        c.execute(text(
            "INSERT INTO helix_lakes (id, org_id, workspace_id, key, name, scope_path) "
            "VALUES (:i, :o, :w, :k, 'radius fixture', :p)"),
            {"i": ids["lake"], "o": org_a, "w": ws, "k": f"radius-{tag}",
             # `scope_path` is an ltree: dotted labels of [A-Za-z0-9_] only, so
             # no slashes and no hyphens.
             "p": f"radius_{tag}"})
        for key, name in (("prod_a", "Product A"), ("prod_b", "Product B")):
            c.execute(text(
                "INSERT INTO helix_context_products "
                "  (id, org_id, workspace_id, lake_id, key, name) "
                "VALUES (:i, :o, :w, :l, :k, :n)"),
                {"i": ids[key], "o": org_a, "w": ws, "l": ids["lake"],
                 "k": f"{key}-{ids[key].hex[:8]}", "n": name})

        entity_t = c.execute(text(
            "SELECT id FROM helix_node_type_registry WHERE key = 'Entity'")).scalar()
        metric_t = c.execute(text(
            "SELECT id FROM helix_node_type_registry WHERE key = 'Metric'")).scalar()
        table_t = c.execute(text(
            "SELECT id FROM helix_node_type_registry WHERE key = 'Source Table'")).scalar()
        edge_t = c.execute(text(
            "SELECT id FROM helix_edge_type_registry WHERE key = 'grounded_in'")).scalar()

        def concept(key, path, title, ntype, product, *, superseded=False):
            c.execute(
                text(
                    # A superseded revision is dated in the PAST: the row is
                    # bitemporal and `ck_helix_concepts_record_time_ordered`
                    # requires recorded_to > recorded_from, so stamping both
                    # with now() in one statement is rejected — correctly.
                    "INSERT INTO helix_concepts "
                    "  (id, org_id, lake_id, product_id, path, title, node_type_id, "
                    "   lifecycle, recorded_from, recorded_to) "
                    "VALUES (:i, :o, :l, :p, :path, :t, :nt, 'draft', "
                    "        CASE WHEN :sup THEN now() - interval '1 day' ELSE now() END, "
                    "        CASE WHEN :sup THEN now() - interval '1 hour' ELSE NULL END)"
                ),
                {"i": ids[key], "o": org_a, "l": ids["lake"], "p": product,
                 "path": path, "t": title, "nt": ntype, "sup": superseded},
            )

        concept("mirror", "src/tables/payslips", "payslips", table_t, ids["prod_a"])
        concept("entity", "entities/payslip", "Payslip", entity_t, ids["prod_a"])
        concept("metric", "metrics/avg-gross", "Average gross pay", metric_t, ids["prod_a"])
        # Product B is the PRE-P3 shape: its own mirror and entity, no mappings.
        concept("mirror_b", "src/tables/payslips", "payslips", table_t, ids["prod_b"])
        concept("entity_b", "entities/payslip", "Payslip", entity_t, ids["prod_b"])
        concept("stale", "entities/payslip-old", "Payslip", entity_t, ids["prod_a"],
                superseded=True)

        def edge(frm, to):
            c.execute(text(
                "INSERT INTO helix_edges (id, org_id, lake_id, from_concept_id, "
                "  to_concept_id, edge_type_id, family, proposal_state) "
                "VALUES (gen_random_uuid(), :o, :l, :f, :t, :et, 'grounding', 'accepted')"),
                {"o": org_a, "l": ids["lake"], "f": ids[frm], "t": ids[to], "et": edge_t})

        edge("entity", "mirror")   # Payslip is grounded in the table
        edge("metric", "mirror")   # the metric too — at TABLE granularity
        edge("stale", "mirror")    # a superseded revision, still edged
        edge("entity_b", "mirror_b")

        conn_id = c.execute(text(
            "SELECT id FROM helix_connections WHERE org_id = :o LIMIT 1"), {"o": org_a}).scalar()
        obj_id = c.execute(text(
            "SELECT id FROM helix_discovered_objects WHERE org_id = :o "
            "  AND connection_id = :c LIMIT 1"), {"o": org_a, "c": conn_id}).scalar()
        if conn_id is None or obj_id is None:
            pytest.skip("no connection/object in this org to key mappings on")
        ids["conn"] = conn_id

        for col in ("gross_amount", "currency"):
            c.execute(text(
                "INSERT INTO helix_semantic_mappings (org_id, lake_id, product_id, "
                "  concept_id, attribute_name, connection_id, object_id, object_name, "
                "  column_name, semantic_role, source, state) "
                "VALUES (:o, :l, :p, :cid, :attr, :conn, :obj, 'payslips', :col, "
                "        'monetary', 'ontology-engine', 'active')"),
                {"o": org_a, "l": ids["lake"], "p": ids["prod_a"], "cid": ids["entity"],
                 "attr": col, "conn": conn_id, "obj": obj_id, "col": col})

        conn = c.connection
        yield ids, _Scoped(_Session(c), org_a)
        conn.rollback()


class _Session:
    """`scoped.session.execute` over a raw connection."""

    def __init__(self, c):
        self._c = c

    def execute(self, *a, **kw):
        return self._c.execute(*a, **kw)


def _titles(scoped, ids):
    if not ids:
        return set()
    return set(scoped.session.execute(
        text("SELECT title FROM helix_concepts WHERE id = ANY(:i)"),
        {"i": list(ids)}).scalars().all())


def test_the_business_concept_is_found_though_it_shares_no_name_with_the_table(lake):
    """The defect this change exists to fix.

    `payslips` → `Payslip` is exactly the rename the ontology engine is FOR, and
    `title = :entity OR path LIKE '%' || :entity` cannot see it. The old seed
    found the catalogue mirror and stopped.
    """
    ids, scoped = lake
    hit = _titles(scoped, events._affected_concepts(
        scoped, lake_id=ids["lake"], connection_id=ids["conn"],
        entity="payslips", product_id=ids["prod_a"]))

    assert "Payslip" in hit, "the mapping index did not reach the business concept"
    assert "payslips" in hit, "the catalogue mirror is still directly affected"
    assert "Average gross pay" in hit, "the closure must still reach dependents"


def test_a_superseded_revision_never_enters_the_blast_radius(lake):
    """The edge filter was there; the concept filter was not.

    A superseded revision reached a real radius in the reference lake, where 52
    of them exist. Re-deriving one rewrites history.
    """
    ids, scoped = lake
    hit = events._affected_concepts(
        scoped, lake_id=ids["lake"], connection_id=ids["conn"],
        entity="payslips", product_id=ids["prod_a"])

    assert ids["stale"] not in hit


def test_another_products_concept_is_never_in_this_products_radius(lake):
    """The roots query had this filter and a comment; the closure did not."""
    ids, scoped = lake
    hit = events._affected_concepts(
        scoped, lake_id=ids["lake"], connection_id=ids["conn"],
        entity="payslips", product_id=ids["prod_a"])

    assert ids["entity_b"] not in hit, (
        "Product B's Payslip is in Product A's blast radius; an executor reading "
        "that payload would rewrite another product's layer."
    )


def test_naming_the_changed_columns_clears_only_what_the_index_can_clear(lake):
    """Narrowing SUBTRACTS on evidence — it never restricts the walk.

    `Payslip` maps to the two changed columns, so a change to neither clears it.
    `Average gross pay` grounds at table granularity with no column mapping at
    all, so nothing can clear it and it stays — assuming otherwise is the
    under-reporting that ships a stale definition.
    """
    ids, scoped = lake

    matched = _titles(scoped, events._affected_concepts(
        scoped, lake_id=ids["lake"], connection_id=ids["conn"], entity="payslips",
        product_id=ids["prod_a"], columns=["gross_amount"]))
    assert "Payslip" in matched

    unmatched = _titles(scoped, events._affected_concepts(
        scoped, lake_id=ids["lake"], connection_id=ids["conn"], entity="payslips",
        product_id=ids["prod_a"], columns=["a_column_nothing_maps"]))
    assert "Payslip" not in unmatched, "the index affirmatively cleared this one"
    assert "Average gross pay" in unmatched, (
        "A concept with NO column evidence was dropped. Nothing knows whether "
        "it reads the changed column, so it must stay in the radius."
    )
    assert "payslips" in unmatched, "the table's own mirror always changed"


def test_an_unmapped_layer_still_falls_back_to_the_name_match(lake):
    """A lake built before P3 has no mappings, and must not lose its radius.

    Product B is that shape: its own catalogue mirror and entity, no mapping
    rows. The name match finds the mirror and the closure reaches the entity —
    exactly the behaviour that existed before, unchanged where it is all there
    is.
    """
    ids, scoped = lake
    hit = events._affected_concepts(
        scoped, lake_id=ids["lake"], connection_id=ids["conn"],
        entity="payslips", product_id=ids["prod_b"])

    assert set(hit) == {ids["mirror_b"], ids["entity_b"]}
    assert ids["entity"] not in hit, "Product A's mapped concept leaked into B"


@pytest.mark.parametrize(
    "detail,expected",
    [
        ({"columns": ["a", "b"]}, {"a", "b"}),          # object_added
        ({"added": ["c"], "removed": ["d"]}, {"c", "d"}),  # columns_changed
        ({"rows": 12}, set()),                          # names no column
        (None, set()),
        ("not a dict", set()),
    ],
)
def test_changed_columns_reads_every_shape_capture_actually_emits(detail, expected):
    """`build_routes.py:409,416` writes two shapes; both are read.

    An event naming no columns must yield the empty set, NOT None — the caller
    treats "no columns mentioned" as "the whole object", and a None here would
    silently narrow the radius to nothing.
    """
    assert set(events._changed_columns(detail)) == expected
