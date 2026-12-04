"""A neighbourhood walk must be able to see edges pointing AT the seed.

`neighborhood()` followed `from_concept_id` and nothing else, so it answered
"what does this lead to" while every caller reading it as "what is connected to
this" got half an answer with no indication anything was missing.

The Business Graph in the concept drawer is that caller, and it sat directly
underneath the drawer's own edge list — which is computed by a different query
that does look both ways. So the two disagreed on screen:

  · `Training Certification` — "EDGES · 6", canvas drew 2. The four it dropped
    were `measures` from a metric and `governs` from three business rules.
  · `Department` — "EDGES · 14", canvas drew 2. It dropped `relates_to` from
    Employee and five `sliced_by` edges from metrics.

Every one of those is inbound, and inbound is where the meaning layer lives: a
rule GOVERNS an entity, a metric MEASURES it, a dimension SLICES it. A walk that
cannot go that way cannot see any of it.

`out` stays the default. Widening the retrieval pipeline's walk changes what
every agent is billed for, and that is a product decision, not a bug fix.
"""
from __future__ import annotations

import importlib
import uuid

import pytest
from sqlalchemy import text as T

pytestmark = pytest.mark.graph

graph_api = importlib.import_module("app.graph.api")


@pytest.fixture()
def pair(scoped_session):
    """Two concepts and ONE edge, `b -> governs -> a`.

    The seed is `a`, so the only edge in the database points at it. A directed
    walk from `a` finds nothing at all, which makes the assertions below
    unambiguous: any edge returned came from following the arrow backwards.
    """
    s = scoped_session.session
    lake = s.execute(
        T("SELECT id FROM helix_lakes WHERE org_id = :o LIMIT 1"),
        {"o": scoped_session.org_id},
    ).scalar()
    if not lake:
        pytest.skip("this database has no lake")

    node_type, edge_type = s.execute(
        T("SELECT (SELECT id FROM helix_node_type_registry"
          "         WHERE org_id = helix_current_org() AND key = 'Entity'),"
          "       (SELECT id FROM helix_edge_type_registry"
          "         WHERE org_id = helix_current_org() AND key = 'governs')")
    ).first()
    if not (node_type and edge_type):
        pytest.skip("the registry is not seeded in this database")

    ids = {}
    for name in ("a", "b"):
        cid = uuid.uuid4()
        s.execute(
            T("INSERT INTO helix_concepts"
              "  (id, org_id, lake_id, node_type_id, path, title, recorded_from)"
              " VALUES (:id, :o, :l, :nt, :p, :t, now())"),
            {"id": cid, "o": scoped_session.org_id, "l": lake, "nt": node_type,
             "p": f"test/dir_{cid.hex[:8]}", "t": f"dir-{name}"},
        )
        ids[name] = cid

    s.execute(
        T("INSERT INTO helix_edges"
          "  (id, org_id, lake_id, edge_type_id, from_concept_id, to_concept_id,"
          "   family, proposal_state, provenance, recorded_from)"
          " VALUES (:id, :o, :l, :et, :f, :t, 'governance', 'accepted',"
          "         'human', now())"),
        {"id": uuid.uuid4(), "o": scoped_session.org_id, "l": lake,
         "et": edge_type, "f": ids["b"], "t": ids["a"]},
    )
    return lake, ids


def test_the_default_still_follows_arrows_forwards(scoped_session, pair):
    """Unchanged, deliberately. The retrieval pipeline reads this default and
    a wider walk is a bigger context package on every agent call."""
    lake, ids = pair
    out = graph_api.neighborhood(
        scoped_session, lake_id=lake, seeds=[ids["a"]], depth=1,
    )
    assert out.edges == [], (
        "the default walk changed; retrieval now returns more than it did and "
        "nobody decided that"
    )


def test_both_finds_the_edge_pointing_at_the_seed(scoped_session, pair):
    """The fix."""
    lake, ids = pair
    out = graph_api.neighborhood(
        scoped_session, lake_id=lake, seeds=[ids["a"]], depth=1, direction="both",
    )
    assert len(out.edges) == 1, "the inbound edge is still invisible"
    assert out.edges[0].edge_type == "governs"
    assert out.edges[0].to_id == ids["a"]


def test_the_far_end_is_resolved_as_a_node(scoped_session, pair):
    """Not only the edge. The canvas draws NODES; an edge whose other end was
    never added to the visited set arrives with nothing to attach to, and the
    group renders with a count and no member."""
    lake, ids = pair
    out = graph_api.neighborhood(
        scoped_session, lake_id=lake, seeds=[ids["a"]], depth=1, direction="both",
    )
    got = {n.id for n in out.nodes}
    assert ids["b"] in got, (
        "the edge came back but the concept at the other end did not — the walk "
        "followed the arrow without stepping across it"
    )


def test_an_unknown_direction_is_refused(scoped_session, pair):
    """A typo must not silently fall back to the narrow walk — that is this
    whole bug returning with a spelling mistake instead of a default."""
    lake, ids = pair
    with pytest.raises(ValueError):
        graph_api.neighborhood(
            scoped_session, lake_id=lake, seeds=[ids["a"]], depth=1,
            direction="undirected",
        )
