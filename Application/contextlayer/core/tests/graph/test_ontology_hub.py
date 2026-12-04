"""Every installed pack must be adoptable, and every stored edge legal.

These are the two defects the Ontology Hub shipped with, and neither was
visible from the catalogue's own numbers:

1. **Nineteen of twenty packs could not be previewed.** ``preview`` resolved
   packs through the Python module registry, which holds only the hand-authored
   ones, so every OGIT vertical, W3C vocabulary and Schema.org branch raised
   ``Unknown pack``. The catalogue listed 951 concepts nobody could adopt.

2. **Ninety-eight stored edges joined node types the registry refuses.** The
   install gate checked structure and never checked the type constraints, so
   packs installed clean and failed at accept — after concepts had been written
   and before any relationship was.

Both are properties of the catalogue as a whole, so both are asserted over every
pack rather than over a fixture. A test that checked one pack would have passed
throughout: the one pack that worked was the one a fixture would have picked.
"""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import Engine, text

pytestmark = pytest.mark.graph


@pytest.fixture(scope="module")
def scoped_session(owner_engine: Engine):
    """A tenant session on the org that owns the installed catalogue."""
    from app.db.session import Principal, unit_of_work

    with owner_engine.connect() as c:
        row = c.execute(text("SELECT org_id FROM helix_ontology_packs LIMIT 1")).first()
    if row is None:
        pytest.skip("No ontology packs installed — run scripts/install_packs.py")

    principal = Principal(
        user_id=uuid.UUID("bbbbbbbb-0000-4000-8000-000000000001"),
        org_id=row.org_id, scope_paths=("root",), actor_kind="system",
    )
    with unit_of_work(principal) as s:
        yield s


def test_the_catalogue_is_not_empty(scoped_session):
    """The negative control. Every assertion below is vacuously true on an
    empty catalogue, so the count is asserted first."""
    from app.graph import pack_import

    packs = pack_import.list_packs(scoped_session)
    assert len(packs) >= 15, f"expected the full catalogue, found {len(packs)}"


def test_every_installed_pack_can_be_read_from_the_catalogue(scoped_session):
    """`catalogue_items` is the single reader preview and accept share.

    If it cannot resolve a pack, that pack is unadoptable no matter what the
    listing says about it.
    """
    from app.graph import pack_import

    unreadable = []
    for p in pack_import.list_packs(scoped_session):
        try:
            items = pack_import.catalogue_items(scoped_session, p["key"])
        except ValueError as exc:
            unreadable.append(f"{p['key']}: {exc}")
            continue
        if not items:
            unreadable.append(f"{p['key']}: resolved to zero items")

    assert not unreadable, (
        "A pack in the catalogue that cannot be read cannot be previewed or "
        "accepted, so it is a listing rather than an offer:\n  "
        + "\n  ".join(unreadable)
    )


def test_no_stored_pack_edge_violates_the_type_registry(scoped_session):
    """The gate that was missing at install.

    An edge stored against node types the registry refuses fails at ACCEPT,
    part-way through the write, with concepts landed and no relationships. The
    only safe place to catch it is before the pack enters the catalogue.
    """
    from app.graph import pack_import, pack_validation

    constraints = pack_validation.load_constraints(scoped_session)
    assert constraints, "the edge type registry is empty; the check would be vacuous"

    violations: list[str] = []
    for p in pack_import.list_packs(scoped_session):
        items = pack_import.catalogue_items(scoped_session, p["key"])
        report = pack_validation.validate(
            [{"path": i["path"], "title": i["title"],
              "description": i["description"] or "", "node_type": i["node_type"]}
             for i in items if i["item_kind"] == "concept"],
            [{"edge_type": i["edge_type"], "from_path": i["from_path"],
              "to_path": i["to_path"]}
             for i in items if i["item_kind"] == "edge"],
            constraints,
        )
        for finding in report.blocking:
            if finding.code == "edge_type_violation":
                violations.append(f"{p['key']}: {len(finding.subjects)} edge(s)")

    assert not violations, (
        "These packs carry edges the write path refuses:\n  " + "\n  ".join(violations)
    )


def test_no_installed_pack_has_any_blocking_finding(scoped_session):
    """The catalogue's own quality claim, asserted rather than reported."""
    from app.graph import pack_import, pack_validation

    constraints = pack_validation.load_constraints(scoped_session)
    failing: list[str] = []
    for p in pack_import.list_packs(scoped_session):
        items = pack_import.catalogue_items(scoped_session, p["key"])
        report = pack_validation.validate(
            [{"path": i["path"], "title": i["title"],
              "description": i["description"] or "", "node_type": i["node_type"]}
             for i in items if i["item_kind"] == "concept"],
            [{"edge_type": i["edge_type"], "from_path": i["from_path"],
              "to_path": i["to_path"]}
             for i in items if i["item_kind"] == "edge"],
            constraints,
        )
        if not report.ok:
            codes = ", ".join(f.code for f in report.blocking)
            failing.append(f"{p['key']} (score {report.score}): {codes}")

    assert not failing, "\n  ".join(["Packs with blocking findings:", *failing])


def test_every_pack_edge_endpoint_exists_within_its_own_pack(scoped_session):
    """A relationship pointing at nothing is a relationship the steward
    believed they were accepting and did not get."""
    from app.graph import pack_import

    dangling: list[str] = []
    for p in pack_import.list_packs(scoped_session):
        items = pack_import.catalogue_items(scoped_session, p["key"])
        paths = {i["path"] for i in items if i["item_kind"] == "concept"}
        for e in (i for i in items if i["item_kind"] == "edge"):
            for end in ("from_path", "to_path"):
                if e[end] not in paths:
                    dangling.append(f"{p['key']}: {e['edge_type']} -> missing {e[end]}")

    assert not dangling, "Edges with endpoints absent from their pack:\n  " + "\n  ".join(
        dangling[:20])


def test_write_edge_records_who_accepted_it(scoped_session):
    """An edge in state `accepted` with no `accepted_by` is a fact nobody
    asserted.

    ``write_edge`` took an ``actor`` argument and never read it, so every direct
    edge write produced exactly that — and every caller passed an actor
    believing the write was attributed.

    The assertion exercises the write rather than surveying existing rows.
    A survey would have to pick a time window, which makes it flaky, and it
    could not distinguish "the invariant holds" from "nothing was written".
    """
    from app.graph.repository import ConceptWrite, write_concept, write_edge
    from app.ledger import Actor

    lake = scoped_session.session.execute(text(
        "SELECT id FROM helix_lakes WHERE org_id = :org ORDER BY created_at LIMIT 1"
    ), {"org": scoped_session.org_id}).scalar()
    if lake is None:
        pytest.skip("no lake in this org")

    human = uuid.UUID("dddddddd-0000-4000-8000-00000000000f")
    actor = Actor.user(human)
    suffix = uuid.uuid4().hex[:8]

    # A savepoint, so the assertion runs against a real write and leaves the
    # lake exactly as it found it.
    sp = scoped_session.session.begin_nested()
    try:
        src = write_concept(scoped_session, lake_id=lake, actor=actor, spec=ConceptWrite(
            path=f"_test/{suffix}/source", node_type="Entity", title="Test source"))
        tgt = write_concept(scoped_session, lake_id=lake, actor=actor, spec=ConceptWrite(
            path=f"_test/{suffix}/target", node_type="Entity", title="Test target"))
        edge_id = write_edge(scoped_session, lake_id=lake, from_id=src, to_id=tgt,
                             edge_type="part_of", actor=actor)

        row = scoped_session.session.execute(text(
            "SELECT proposal_state, accepted_by, accepted_at FROM helix_edges "
            " WHERE org_id = :org AND id = :id"
        ), {"org": scoped_session.org_id, "id": edge_id}).one()

        assert row.proposal_state == "accepted"
        assert row.accepted_by == human, (
            "an edge written straight to `accepted` must name its accepter")
        assert row.accepted_at is not None

        ledgered = scoped_session.session.execute(text(
            "SELECT count(*) FROM helix_ledger_entries "
            " WHERE org_id = :org AND subject_kind = 'edge' AND subject_id = :id"
        ), {"org": scoped_session.org_id, "id": edge_id}).scalar()
        assert ledgered == 1, (
            "concepts were ledgered and edges were not, so the audit trail "
            "recorded what a lake means and not how it is connected")
    finally:
        sp.rollback()


def test_a_proposed_edge_is_not_stamped_with_an_accepter(scoped_session):
    """The other half of the same invariant.

    An inferred edge arrives `proposed`; stamping an accepter on it would make
    an undecided proposal look decided, which is worse than the original bug.
    """
    from app.graph.repository import ConceptWrite, write_concept, write_edge
    from app.ledger import Actor

    lake = scoped_session.session.execute(text(
        "SELECT id FROM helix_lakes WHERE org_id = :org ORDER BY created_at LIMIT 1"
    ), {"org": scoped_session.org_id}).scalar()
    if lake is None:
        pytest.skip("no lake in this org")

    actor = Actor.user(uuid.UUID("dddddddd-0000-4000-8000-00000000000f"))
    suffix = uuid.uuid4().hex[:8]

    sp = scoped_session.session.begin_nested()
    try:
        src = write_concept(scoped_session, lake_id=lake, actor=actor, spec=ConceptWrite(
            path=f"_test/{suffix}/a", node_type="Entity", title="A"))
        tgt = write_concept(scoped_session, lake_id=lake, actor=actor, spec=ConceptWrite(
            path=f"_test/{suffix}/b", node_type="Entity", title="B"))
        edge_id = write_edge(scoped_session, lake_id=lake, from_id=src, to_id=tgt,
                             edge_type="part_of", actor=actor, provenance="inferred",
                             inferred_by_rule="test.rule")

        row = scoped_session.session.execute(text(
            "SELECT proposal_state, accepted_by, accepted_at FROM helix_edges "
            " WHERE org_id = :org AND id = :id"
        ), {"org": scoped_session.org_id, "id": edge_id}).one()

        assert row.proposal_state == "proposed"
        assert row.accepted_by is None
        assert row.accepted_at is None
    finally:
        sp.rollback()
