"""Rewriting a concept must not orphan its relationships.

`write_concept` supersedes and inserts: the old row gets `recorded_to` and a NEW
ROW WITH A NEW ID takes its place at the same path. Nothing moved the edges, so
every relationship written against the old row pointed at a retired revision —
and the exporter, the OKF projection and the graph route all join
`recorded_to IS NULL` on both endpoints.

Those edges did not come back broken. They came back ABSENT, which is why a
freshly generated product reported

    "17 concepts and 0 relationships are compiled"

with eight accepted `joins_via` rows — every join found from real declared
foreign keys — sitting in the table. Measured on the reference deployment:
0 of 8 reachable on that product, 108 of 140 on an older one that had simply
been rewritten less often.

Nothing raises in that failure. A run that loses every relationship and a schema
that genuinely has none produce the same screen, so the loss is only visible to
somebody who already suspects it.
"""
from __future__ import annotations

import uuid

import pytest
from sqlalchemy import text as T

from app import ledger
from app.graph.repository import ConceptWrite, write_concept, write_edge

pytestmark = pytest.mark.usefixtures("edge_lake")

ACTOR = ledger.Actor("user", str(uuid.uuid4()))


@pytest.fixture()
def edge_lake(scoped_session):
    """A lake with two Source Tables, so `joins_via` is a legal edge."""
    from app.graph.registry_seed import ensure_registry

    s = scoped_session.session
    # The fixture takes whichever org owns the first lake, and this database has
    # more than one — a test-only org can have an empty registry, where
    # `write_concept` refuses with "Unknown node type 'Source Table'". Idempotent
    # and the same call every lake creation makes.
    ensure_registry(scoped_session)
    s.flush()
    lake_id = uuid.uuid4()
    s.execute(
        T("""INSERT INTO helix_lakes
               (id, org_id, workspace_id, key, name, description, scope_path,
                domain_tags, status)
             SELECT :i, helix_current_org(), l.workspace_id, :k, 'edge test', '',
                    CAST('org' AS ltree), '[]'::jsonb, 'active'
               FROM helix_lakes l LIMIT 1"""),
        {"i": lake_id, "k": f"edge{lake_id.hex[:8]}"},
    )
    s.flush()

    def table(path: str, note: str = "a table") -> uuid.UUID:
        """Write (or rewrite) a Source Table at `path`.

        `note` goes into the FRONTMATTER, not the description. `content_hash`
        digests frontmatter and body only, and `write_concept` returns the
        existing id unchanged when the digest matches — correct behaviour, and
        it means a test that varies anything else never supersedes and proves
        nothing about edges surviving a rewrite.
        """
        return write_concept(
            scoped_session, lake_id=lake_id, actor=ACTOR, record_ledger=False,
            spec=ConceptWrite(
                path=path, node_type="Source Table", title=path.rsplit("/", 1)[-1],
                description="a table", frontmatter={"note": note},
                lifecycle="draft",
            ),
        )

    yield {"lake_id": lake_id, "table": table, "session": s}

    s.execute(T("DELETE FROM helix_edges WHERE lake_id = :l"), {"l": lake_id})
    s.execute(T("DELETE FROM helix_concept_revisions WHERE concept_id IN "
                "(SELECT id FROM helix_concepts WHERE lake_id = :l)"), {"l": lake_id})
    s.execute(T("DELETE FROM helix_concepts WHERE lake_id = :l"), {"l": lake_id})
    s.execute(T("DELETE FROM helix_lakes WHERE id = :l"), {"l": lake_id})
    s.commit()


def _live_edges(session, lake_id) -> int:
    """Edges reachable the way every reader reaches them: both ends live."""
    return session.execute(
        T("""SELECT count(*) FROM helix_edges e
               JOIN helix_concepts a ON a.id = e.from_concept_id
                AND a.recorded_to IS NULL
               JOIN helix_concepts b ON b.id = e.to_concept_id
                AND b.recorded_to IS NULL
              WHERE e.lake_id = :l AND e.recorded_to IS NULL"""),
        {"l": lake_id},
    ).scalar()


def test_an_edge_survives_the_rewrite_of_the_concept_it_points_from(
        scoped_session, edge_lake):
    lake_id = edge_lake["lake_id"]
    a = edge_lake["table"]("src/tables/orders")
    b = edge_lake["table"]("src/tables/customers")
    write_edge(scoped_session, lake_id=lake_id, from_id=a, to_id=b,
               edge_type="joins_via", actor=ACTOR, record_ledger=False)
    edge_lake["session"].flush()
    assert _live_edges(edge_lake["session"], lake_id) == 1

    # The same path, written again — which is what every re-compile does.
    a2 = edge_lake["table"]("src/tables/orders", "rewritten")
    edge_lake["session"].flush()
    assert a2 != a, "the fixture must actually supersede, or this proves nothing"

    assert _live_edges(edge_lake["session"], lake_id) == 1, (
        "the edge was left pointing at the retired revision, so every reader "
        "that joins on `recorded_to IS NULL` sees no relationship at all"
    )


def test_an_edge_survives_the_rewrite_of_the_concept_it_points_TO(
        scoped_session, edge_lake):
    """Both endpoints, because only one was ever the obvious half."""
    lake_id = edge_lake["lake_id"]
    a = edge_lake["table"]("src/tables/orders")
    b = edge_lake["table"]("src/tables/customers")
    write_edge(scoped_session, lake_id=lake_id, from_id=a, to_id=b,
               edge_type="joins_via", actor=ACTOR, record_ledger=False)
    edge_lake["session"].flush()

    edge_lake["table"]("src/tables/customers", "rewritten")
    edge_lake["session"].flush()

    assert _live_edges(edge_lake["session"], lake_id) == 1


def test_it_survives_repeated_rewrites(scoped_session, edge_lake):
    """A concept rewritten four times leaves three retired rows.

    The edge has to reach the fourth, not stop at the second — which is why the
    repair walks `superseded_by_id` transitively rather than one hop.
    """
    lake_id = edge_lake["lake_id"]
    a = edge_lake["table"]("src/tables/orders")
    b = edge_lake["table"]("src/tables/customers")
    write_edge(scoped_session, lake_id=lake_id, from_id=a, to_id=b,
               edge_type="joins_via", actor=ACTOR, record_ledger=False)
    edge_lake["session"].flush()

    for n in range(4):
        edge_lake["table"]("src/tables/orders", f"pass {n}")
        edge_lake["table"]("src/tables/customers", f"pass {n}")
        edge_lake["session"].flush()

    assert _live_edges(edge_lake["session"], lake_id) == 1


def test_two_different_keys_between_the_same_pair_both_survive(
        scoped_session, edge_lake):
    """The real case that made a collision guard necessary.

    `performance_reviews` reached `employees` twice — once on `employee_no` and
    once on `reviewer_employee_no`. Both carry `effective_from IS NULL`, which
    Postgres treats as distinct in the natural unique index, so re-pointing must
    keep both rather than collapsing them into one relationship.
    """
    lake_id = edge_lake["lake_id"]
    a = edge_lake["table"]("src/tables/reviews")
    b = edge_lake["table"]("src/tables/employees")
    for column in ("employee_no", "reviewer_employee_no"):
        write_edge(scoped_session, lake_id=lake_id, from_id=a, to_id=b,
                   edge_type="joins_via", actor=ACTOR, record_ledger=False,
                   properties={"from_column": column})
    edge_lake["session"].flush()
    assert _live_edges(edge_lake["session"], lake_id) == 2

    edge_lake["table"]("src/tables/reviews", "rewritten")
    edge_lake["session"].flush()

    assert _live_edges(edge_lake["session"], lake_id) == 2, (
        "two distinct foreign keys collapsed into one relationship"
    )


def test_a_retired_edge_is_left_where_it_was(scoped_session, edge_lake):
    """History is not rewritten.

    A retired edge was true of the revision it names. Moving it would falsify
    what the ledger says was asserted at the time, which is a worse defect than
    the one this fixes.
    """
    lake_id = edge_lake["lake_id"]
    a = edge_lake["table"]("src/tables/orders")
    b = edge_lake["table"]("src/tables/customers")
    edge_id = write_edge(scoped_session, lake_id=lake_id, from_id=a, to_id=b,
                         edge_type="joins_via", actor=ACTOR, record_ledger=False)
    edge_lake["session"].execute(
        # `clock_timestamp()`, not `now()`: inside one transaction `now()` is
        # the transaction stamp, and the table checks `recorded_to >
        # recorded_from`.
        T("UPDATE helix_edges SET recorded_to = clock_timestamp() WHERE id = :e"),
        {"e": edge_id})
    edge_lake["session"].flush()

    edge_lake["table"]("src/tables/orders", "rewritten")
    edge_lake["session"].flush()

    still_points_at_the_old_row = edge_lake["session"].execute(
        T("SELECT from_concept_id FROM helix_edges WHERE id = :e"), {"e": edge_id},
    ).scalar()
    assert still_points_at_the_old_row == a


# --------------------------------------------------------------------------- #
#  One digest, one owner
# --------------------------------------------------------------------------- #
def test_the_renderer_and_the_staleness_check_agree(scoped_session, edge_lake):
    """A bundle must not report stale the instant after it was rendered.

    `exporter` stores a `source_digest`; `method_okf._is_stale` recomputes it and
    compares. The freshness signal IS the assertion that the two agree — so when
    the check gained an edge term the renderer lacked, they could never match and
    every bundle read stale FOR EVER, including immediately after a successful
    re-render. "Refresh the projection" could not clear it.

    A permanently-on warning carries no information and teaches the reader to
    ignore the one that matters, which is worse than the gap it was closing.
    """
    from app.compile.method_okf import OkfFiles
    from app.okf import exporter

    lake_id = edge_lake["lake_id"]
    a = edge_lake["table"]("src/tables/orders")
    b = edge_lake["table"]("src/tables/customers")
    write_edge(scoped_session, lake_id=lake_id, from_id=a, to_id=b,
               edge_type="joins_via", actor=ACTOR, record_ledger=False)
    edge_lake["session"].flush()

    rendered = exporter.bundle_for_lake(
        scoped_session, lake_id=lake_id, product_id=None, bundle_name="x",
    ).source_digest

    assert not OkfFiles()._is_stale(
        scoped_session, lake_id=lake_id, product_id=None, stored=rendered,
    ), "a freshly rendered bundle reported itself stale"


def test_moving_an_edge_alone_does_make_it_stale(scoped_session, edge_lake):
    """The gap the edge term was added for is real and must stay closed.

    Hashing concepts alone left an edge write invisible: the bundle reported
    current while its relationships had moved, and relationships are the half of
    this graph that changes most often.
    """
    from app.compile.method_okf import OkfFiles
    from app.okf import exporter

    lake_id = edge_lake["lake_id"]
    a = edge_lake["table"]("src/tables/orders")
    b = edge_lake["table"]("src/tables/customers")
    edge_lake["session"].flush()

    rendered = exporter.bundle_for_lake(
        scoped_session, lake_id=lake_id, product_id=None, bundle_name="x",
    ).source_digest

    # Nothing about the CONCEPTS changes here — only an edge appears.
    write_edge(scoped_session, lake_id=lake_id, from_id=a, to_id=b,
               edge_type="joins_via", actor=ACTOR, record_ledger=False)
    edge_lake["session"].flush()

    assert OkfFiles()._is_stale(
        scoped_session, lake_id=lake_id, product_id=None, stored=rendered,
    ), "an edge was written and the bundle still claimed to be current"
