"""The shape engine, which had no test at all.

`app/graph/shapes.py` declares SHACL shapes as data, emits real Turtle, and
carries a docstring asserting that the native engine and pyshacl agree. Nothing
had ever executed any of it, so that assertion was unearned — and two defects
were sitting underneath it:

* the Skill shape's `invokes` check counted `applies_to`, a different edge type,
  so the rule that keeps the no-LLM-math split honest was reading the wrong
  relationship;
* `validate` had no product filter, so a product's report counted violations on
  concepts belonging to a sibling product — which its steward can neither open
  nor fix.
"""
from __future__ import annotations

import uuid

import pytest
from sqlalchemy import text

from app.graph import shapes


class _Scoped:
    def __init__(self, session, org_id):
        self.session = session
        self.org_id = org_id


@pytest.fixture
def lake(owner_engine, org_a):
    """Two products, each with a Skill; one Skill invokes, the other applies_to."""
    ids = {k: uuid.uuid4() for k in
           ("lake", "prod_a", "prod_b", "skill_a", "skill_b", "artifact")}
    conn = owner_engine.connect()
    tx = conn.begin()
    conn.execute(text("SELECT set_config('app.org_id', :o, true)"), {"o": str(org_a)})

    ws = conn.execute(text(
        "SELECT workspace_id FROM helix_lakes WHERE org_id = :o LIMIT 1"),
        {"o": org_a}).scalar()
    if ws is None:
        tx.rollback(); conn.close()
        pytest.skip("no workspace in this org")

    tag = ids["lake"].hex[:8]
    conn.execute(text(
        "INSERT INTO helix_lakes (id, org_id, workspace_id, key, name, scope_path) "
        "VALUES (:i, :o, :w, :k, 'shapes fixture', :p)"),
        {"i": ids["lake"], "o": org_a, "w": ws, "k": f"shp-{tag}", "p": f"shp_{tag}"})
    for key in ("prod_a", "prod_b"):
        conn.execute(text(
            "INSERT INTO helix_context_products "
            "  (id, org_id, workspace_id, lake_id, key, name) "
            "VALUES (:i, :o, :w, :l, :k, :n)"),
            {"i": ids[key], "o": org_a, "w": ws, "l": ids["lake"],
             "k": f"{key}-{ids[key].hex[:8]}", "n": key})

    def concept(key, type_key, product, description):
        nt = conn.execute(text(
            "SELECT id FROM helix_node_type_registry WHERE key = :k"), {"k": type_key}).scalar()
        conn.execute(text(
            "INSERT INTO helix_concepts (id, org_id, lake_id, product_id, path, "
            "  title, description, node_type_id, lifecycle) "
            "VALUES (:i, :o, :l, :p, :path, :t, :d, :nt, 'active')"),
            {"i": ids[key], "o": org_a, "l": ids["lake"], "p": product,
             "path": f"t/{key}-{tag}", "t": key, "d": description, "nt": nt})

    long_enough = "A reasoning playbook long enough to satisfy the Skill shape's minimum description length requirement."
    concept("artifact", "Entity", ids["prod_a"], long_enough)
    concept("skill_a", "Skill", ids["prod_a"], long_enough)
    concept("skill_b", "Skill", ids["prod_b"], long_enough)

    def edge(frm, to, key):
        # SCOPED TO THE ORG. Unscoped, this read crosses tenants — these tests
        # connect as `postgres`, a superuser, and a superuser bypasses RLS — so
        # it returned whichever org's row the heap happened to yield first and
        # the composite FK `(org_id, edge_type_id)` then refused the edge. It
        # passed for a long time on luck: a migration that merely UPDATEd this
        # table rewrote the rows, the order changed, and seven tests failed with
        # a foreign key error that named nothing about ordering.
        et = conn.execute(text(
            "SELECT id FROM helix_edge_type_registry "
            " WHERE key = :k AND org_id = :o"), {"k": key, "o": org_a}).first()
        conn.execute(text(
            "INSERT INTO helix_edges (id, org_id, lake_id, product_id, from_concept_id, "
            "  to_concept_id, edge_type_id, family, proposal_state) "
            "SELECT gen_random_uuid(), :o, :l, :p, :f, :t, :et, family, 'accepted' "
            "  FROM helix_edge_type_registry WHERE id = :et"),
            {"o": org_a, "l": ids["lake"], "p": ids["prod_a"],
             "f": ids[frm], "t": ids[to], "et": et.id})

    # Product A's Skill INVOKES its artifact — the shape's actual requirement.
    edge("skill_a", "artifact", "invokes")

    yield ids, _Scoped(conn, org_a)
    tx.rollback()
    conn.close()


def _violations(report, shape_path, *, title=None):
    """Violations for one shape rule, optionally on one concept.

    Reads `report.violations` and `Violation.shape_path` — the real field names.
    The first version of this helper invented `findings` / `path`, found nothing,
    and reported the engine broken when the engine was right. A helper that
    silently matches nothing turns every assertion in the file into a
    tautology.
    """
    out = [v for v in report.violations if v.shape_path == shape_path]
    if title is not None:
        out = [v for v in out if v.concept_title == title]
    return out


def test_a_skill_that_invokes_is_not_reported_as_missing_invokes(lake):
    """The bug: the check counted `applies_to` and called it `invokes`.

    Both are real, distinct edge types. So a Skill correctly bound to its
    deterministic artifact was reported as violating "a Skill must invoke at
    least one deterministic artifact" — the rule that keeps the no-LLM-math
    split honest was reading a different relationship entirely.
    """
    ids, scoped = lake
    report = shapes.validate(scoped, lake_id=ids["lake"], product_id=ids["prod_a"])

    offending = _violations(report, "invokes", title="skill_a")
    assert not offending, (
        "A Skill with an `invokes` edge was reported as having none.\n"
        f"violations: {[v.as_dict() for v in report.violations]}"
    )


def test_a_skill_with_no_invokes_edge_IS_reported(lake):
    """The other direction — the check must still catch the real case.

    Without this, "the bug is fixed" and "the check does nothing" look the same.
    """
    ids, scoped = lake
    report = shapes.validate(scoped, lake_id=ids["lake"], product_id=ids["prod_b"])
    assert _violations(report, "invokes", title="skill_b"), (
        "Product B's Skill invokes nothing and was not reported."
    )


def test_the_report_is_scoped_to_one_product(lake):
    """A steward cannot fix a violation on a concept they cannot see.

    This validated every concept in the lake regardless of layer, so a
    product's report counted a sibling product's problems — and if the gate
    ever blocks on it, blocks on them too.
    """
    ids, scoped = lake
    a = shapes.validate(scoped, lake_id=ids["lake"], product_id=ids["prod_a"])
    b = shapes.validate(scoped, lake_id=ids["lake"], product_id=ids["prod_b"])

    assert a.checked >= 2, "Product A has an Entity and a Skill"
    assert b.checked == 1, f"Product B has exactly one concept, saw {b.checked}"
    assert a.checked != b.checked, "the two products cannot report identically"


def test_a_lake_scoped_report_sees_only_the_shared_layer(lake):
    """No product means the shared layer, matching every other overlay read."""
    ids, scoped = lake
    report = shapes.validate(scoped, lake_id=ids["lake"], product_id=None)
    assert report.checked == 0, (
        "Every fixture concept is product-owned; a lake-scoped report must see "
        "none of them."
    )


def test_every_declared_shape_names_a_registered_node_type(owner_engine, org_a):
    """A shape keyed on a type that does not exist validates nothing, silently.

    `SHAPES` is a dict keyed by node-type name. A typo — or a type renamed in
    the registry — produces no error and no coverage: the shape is simply never
    consulted, and the report says everything passed.
    """
    with owner_engine.connect() as c:
        c.execute(text("SELECT set_config('app.org_id', :o, true)"), {"o": str(org_a)})
        registered = set(c.execute(text(
            "SELECT key FROM helix_node_type_registry WHERE org_id = :o"),
            {"o": org_a}).scalars().all())

    if not registered:
        pytest.skip("no node types registered in this org")

    unknown = sorted(set(shapes.SHAPES) - registered)
    assert not unknown, (
        f"These shapes are keyed on node types that are not registered, so they "
        f"never run and never report: {unknown}"
    )


def test_every_edge_shape_names_a_registered_edge_type(owner_engine, org_a):
    """The same trap one level down — and the one that actually bit.

    The Skill shape's `invokes` was satisfied by a query counting `applies_to`.
    A shape naming an edge key nothing registers is a rule that cannot fail.
    """
    with owner_engine.connect() as c:
        c.execute(text("SELECT set_config('app.org_id', :o, true)"), {"o": str(org_a)})
        edges = set(c.execute(text(
            "SELECT key FROM helix_edge_type_registry WHERE org_id = :o"),
            {"o": org_a}).scalars().all())

    if not edges:
        pytest.skip("no edge types registered in this org")

    named = {
        s["path"] for rules in shapes.SHAPES.values() for s in rules
        if s.get("kind") == "edge"
    }
    unknown = sorted(named - edges)
    assert not unknown, f"edge shapes naming unregistered edge types: {unknown}"


# --------------------------------------------------------------------------- #
#  The reference engine, and what it can honestly say
# --------------------------------------------------------------------------- #
def test_the_reference_run_separates_absent_from_merely_renamed(lake):
    """The docstring claims the two engines agree. Measured, they did not.

    On the reference lake the native engine reported 0 violations and pyshacl
    reported 5, all *"a rule with no owner"* — and the rules DO have owners. The
    native engine reads the column; the RDF projection emits no owner triple at
    all, so `sh:minCount 1` on `helix:owner_user_id` is correctly unsatisfied in
    a graph that lacks the property.

    Both engines were right. The SHAPES and the EXPORTER disagree about
    vocabulary, and until they agree the reference run reports a violation for
    every constrained property the export omits. Presenting those as findings
    would send an ontology team to fix concepts that are not broken.

    Two cases, two fixes, so they are reported separately:
      * `aliased`  — exported under BETTER vocabulary (`skos:definition`).
                     Fix the shape path, not the concept.
      * `absent`   — not in the projection at all. Fix the exporter.
    """
    from app.graph import shapes as shapes_mod

    ids, scoped = lake
    ref = shapes_mod.validate_with_pyshacl(
        scoped, lake_id=ids["lake"], product_id=ids["prod_a"])

    if not ref.get("available"):
        pytest.skip("pyshacl is not installed in this environment")

    assert "not_evaluable" in ref, "the caveat must travel with the result"
    assert set(ref["not_evaluable"]) == {"aliased", "absent"}
    assert ref["caveat"], "a comparison with a known gap must state it"


def test_description_is_reported_as_renamed_not_as_missing(lake):
    """A false alarm about a property that is right there under a better name.

    `skos:definition` is the RIGHT predicate for a definition in an
    interoperable projection. Saying "the export drops your descriptions" would
    send somebody to fix an exporter that is behaving correctly.
    """
    from app.graph import shapes as shapes_mod

    ids, scoped = lake
    ref = shapes_mod.validate_with_pyshacl(
        scoped, lake_id=ids["lake"], product_id=ids["prod_a"])
    if not ref.get("available"):
        pytest.skip("pyshacl is not installed in this environment")

    assert "description" not in ref["not_evaluable"]["absent"], (
        "description is exported as skos:definition; calling it absent is a "
        "false alarm about a correctly-behaving exporter"
    )


def test_both_engines_run_over_the_same_scope(lake):
    """Otherwise any disagreement between them is unreadable.

    The reference run exported the whole lake while the native engine was
    scoped, so the two were comparing different corpora and every difference
    was ambiguous between "the engines disagree" and "they saw different rows".
    """
    import inspect

    from app.graph import shapes as shapes_mod

    src = inspect.getsource(shapes_mod.validate_with_pyshacl)
    assert "product_id=product_id" in src, (
        "the reference engine must project the same scope the native one checks"
    )
