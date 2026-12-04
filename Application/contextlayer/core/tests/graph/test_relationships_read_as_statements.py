"""The Relationships surface: one statement per row, one number for all of it.

The Semantic Model showed relationships as a COUNT and nothing else — "421
typed edges" — which tells somebody the wiring exists without letting them read
a single thing it says. Making it readable turned up the reason a count alone
had been easy to live with: three different numbers were all defensible.

  · 421  live rows in `helix_edges`
  · 413  what the compiled OKF projection reported
  · 405  DISTINCT (subject, predicate, object) triples

They are all true of something. Only one of them is true of a list of
*definitions*, and a header that disagrees with the rows beneath it is read as
a bug in whichever the reader trusts less. So the count and the list are
derived from a single SQL string, and this file is what keeps them that way.
"""
from __future__ import annotations

import uuid

import pytest
from sqlalchemy import text as T

pytestmark = pytest.mark.graph


#: BUILT, NOT BORROWED. The first version of these tests looked for "a product
#: that already has edges". In this database the fixture organisation has none
#: — the edges live in the tenant org — so three of the four skipped, and a
#: test that always skips guards nothing while reporting green. Building the
#: rows makes them deterministic and makes them run on a fresh install.
def _fixture_graph(scoped, *, duplicate=True):
    """Two concepts and the edges between them. Returns the product id.

    `duplicate` writes the SAME (subject, predicate, object) twice, which is
    what the build does when two sources support one statement — and is exactly
    the case the DISTINCT exists for.
    """
    lake = scoped.session.execute(
        T("SELECT id FROM helix_lakes WHERE org_id = :o LIMIT 1"), {"o": scoped.org_id},
    ).scalar()
    workspace = scoped.session.execute(
        T("SELECT workspace_id FROM helix_context_products WHERE org_id = :o LIMIT 1"),
        {"o": scoped.org_id},
    ).scalar()
    # SCOPED TO THE ORG, because the foreign keys here are COMPOSITE:
    # `(org_id, edge_type_id)`. An unscoped `LIMIT 1` picked a registry row
    # belonging to another tenant, which is not a subtle failure — the insert
    # is refused — but it is the reason a test fixture cannot borrow a type id
    # the way application code, already inside a tenant context, can.
    et = scoped.session.execute(
        T("SELECT id, family FROM helix_edge_type_registry WHERE org_id = :o LIMIT 1"),
        {"o": scoped.org_id},
    ).first()
    nt = scoped.session.execute(
        T("SELECT id FROM helix_node_type_registry WHERE org_id = :o LIMIT 1"),
        {"o": scoped.org_id},
    ).scalar()
    if not (lake and workspace and et and nt):
        pytest.skip("this database has no lake, workspace, edge type or node type")

    pid = uuid.uuid4()
    scoped.session.execute(
        T(
            "INSERT INTO helix_context_products "
            "  (id, org_id, lake_id, workspace_id, key, name, owns_meaning_layer, created_at) "
            "VALUES (:id, :o, :l, :w, :k, :n, true, now())"
        ),
        {"id": pid, "o": scoped.org_id, "l": lake, "w": workspace,
         "k": f"rel_test_{pid.hex[:8]}", "n": f"rel-test-{pid.hex[:8]}"},
    )

    ids = []
    for name in ("Subject Concept", "Object Concept"):
        cid = uuid.uuid4()
        scoped.session.execute(
            T(
                "INSERT INTO helix_concepts "
                "  (id, org_id, lake_id, product_id, namespace, path, title, node_type_id, "
                "   frontmatter, body_md, lifecycle, sensitivity, content_hash, data_class) "
                "VALUES (:id, :o, :l, :p, 'test', :path, :title, :nt, "
                "        CAST('{}' AS jsonb), 'body', 'draft', 'internal', :h, 'content')"
            ),
            {"id": cid, "o": scoped.org_id, "l": lake, "p": pid,
             "path": f"test/{name.lower().replace(' ', '-')}-{pid.hex[:6]}",
             "title": name, "nt": nt, "h": uuid.uuid4().hex},
        )
        ids.append(cid)

    # THE DUPLICATE IS NOW WRITTEN AS A SECOND JOIN, NOT A SECOND COPY.
    #
    # This inserted the identical row twice, which `uq_helix_edges_natural`
    # refuses since 0072 -- and the reason it USED to succeed is the bug that
    # migration closed: `effective_from` was NULL on every row and two NULLs are
    # not equal for uniqueness, so the natural key never fired.
    #
    # What the read layer must still collapse is two edges that are genuinely
    # distinct as ROWS and one statement as DEFINITION -- which is what two
    # foreign keys between the same pair are. That is the case the display was
    # always about, and it survives the constraint.
    for i in range(2 if duplicate else 1):
        scoped.session.execute(
            T(
                "INSERT INTO helix_edges "
                "  (id, org_id, lake_id, product_id, from_concept_id, to_concept_id, "
                "   edge_type_id, family, properties) "
                "VALUES (:id, :o, :l, :p, :f, :t, :et, :fam, CAST(:props AS jsonb))"
            ),
            {"id": uuid.uuid4(), "o": scoped.org_id, "l": lake, "p": pid,
             "f": ids[0], "t": ids[1], "et": et.id, "fam": et.family,
             "props": '{"from_column": "col_%d"}' % i},
        )
    return pid, ids


def test_the_count_and_the_list_come_from_one_query(scoped_session):
    """Asserted on the MODULE, not by comparing two numbers.

    Comparing the two results would pass the day someone writes a second query
    that happens to agree on this data. The guarantee being tested is that
    there is only one query to disagree with.
    """
    from app.api import product_routes

    src = product_routes.product_relationships.__doc__ or ""
    assert "_RELATIONSHIP_SELECT" in dir(product_routes) or hasattr(
        product_routes, "_RELATIONSHIP_SELECT"
    ), "the shared relationship query is gone; the count and the list can now drift"
    assert src  # the route still explains itself

    import inspect

    concepts_src = inspect.getsource(product_routes.product_concepts)
    rel_src = inspect.getsource(product_routes.product_relationships)
    assert "_RELATIONSHIP_SELECT" in concepts_src, (
        "the concept board's edge count no longer uses the shared definition"
    )
    assert "_RELATIONSHIP_SELECT" in rel_src, (
        "the relationships list no longer uses the shared definition"
    )


def test_a_statement_is_never_listed_twice(scoped_session):
    """The build asserts the same relationship more than once when two keys
    carry it. As rows that is correct and worth keeping -- two foreign keys are
    two joins -- but as definitions it is one statement, and
    "Employee → assigned_to → Department" appearing twice reads as a rendering
    fault rather than as corroboration.

    Two IDENTICAL rows are a separate matter and are now refused outright by
    `uq_helix_edges_natural`; see `test_one_fact_is_one_edge`. This test is
    about the distinct-rows case, which is the one that survives."""
    from app.api.product_routes import _RELATIONSHIP_SELECT

    pid, _ = _fixture_graph(scoped_session, duplicate=True)

    raw = scoped_session.session.execute(
        T("SELECT count(*) FROM helix_edges WHERE product_id = :p AND recorded_to IS NULL"),
        {"p": pid},
    ).scalar_one()
    rows = scoped_session.session.execute(
        T(_RELATIONSHIP_SELECT), {"org": scoped_session.org_id, "p": pid},
    ).all()

    assert raw == 2, "the fixture did not write the duplicate it is testing"
    assert len(rows) == 1, f"the duplicate statement was listed {len(rows)} times"

    triples = [(r.subject_path, r.predicate, r.object_path) for r in rows]
    assert len(triples) == len(set(triples))


def test_every_row_has_all_three_parts(scoped_session):
    """A dangling half-statement is worse than a missing one: it names a subject
    and a verb and leaves the reader to assume the object was too long to show.
    The joins drop an endpoint that no longer resolves to a live concept."""
    from app.api.product_routes import _RELATIONSHIP_SELECT

    pid, _ = _fixture_graph(scoped_session)
    rows = scoped_session.session.execute(
        T(_RELATIONSHIP_SELECT), {"org": scoped_session.org_id, "p": pid},
    ).all()
    assert rows, "the fixture wrote no resolvable relationship"

    incomplete = [
        r for r in rows
        if not (r.subject_path and r.predicate and r.object_path)
        or not (r.subject_type and r.object_type)
    ]
    assert not incomplete, f"{len(incomplete)} relationship row(s) are missing a part"


def test_a_superseded_endpoint_drops_its_statement(scoped_session):
    """An edge survives its concept being rewritten — `write_concept` inserts a
    NEW row and closes the old one, and the edge still points at the closed id.
    Rendering that would show a statement about a definition nobody can open."""
    from app.api.product_routes import _RELATIONSHIP_SELECT

    pid, ids = _fixture_graph(scoped_session)
    before = scoped_session.session.execute(
        T(f"SELECT count(*) FROM ({_RELATIONSHIP_SELECT}) d"),
        {"org": scoped_session.org_id, "p": pid},
    ).scalar_one()
    assert before, "the fixture wrote no resolvable relationship"

    # NOT `now()`. Inside one transaction `now()` is fixed, so it equals the
    # row's own `recorded_from` and the ordering CHECK refuses it. Real closes
    # happen in a later transaction; the fixture has to say so explicitly.
    scoped_session.session.execute(
        T("UPDATE helix_concepts SET recorded_to = recorded_from + interval '1 second' "
          "WHERE id = :id"),
        {"id": ids[0]},
    )

    after = scoped_session.session.execute(
        T(f"SELECT count(*) FROM ({_RELATIONSHIP_SELECT}) d"),
        {"org": scoped_session.org_id, "p": pid},
    ).scalar_one()
    assert after < before, (
        "closing a concept left its statements in the list, pointing at a row "
        "no longer live"
    )
