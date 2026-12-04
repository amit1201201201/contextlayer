"""The planner is told WHICH BUSINESS THING each table holds.

A catalogue card described a table by its own description — "table in
HR Master Data.public" — which distinguishes it from every other table in the
same schema, i.e. from nothing. So a question that arrives with a definition
attached gave the planner a threshold and ten look-alike tables:

    "An absence exceeding twenty consecutive working days is managed as a
     long-term absence."

It took the twenty, put it on `employees.hire_date`, counted 113 people who had
been EMPLOYED for twenty days, and reported that nobody was on long-term
absence. Eight people were, in a table called `absence_records` that was sitting
in the catalogue the whole time.

Nothing was missing. `Absence Record -grounded_in-> absence_records` is written
by every ontology build and read at query time by nothing. This is the read.
"""
from __future__ import annotations

import inspect
import uuid

import pytest
from sqlalchemy import text as T

pytestmark = pytest.mark.graph

from app.gateway import hybrid  # noqa: E402


def test_the_card_carries_the_entities(scoped_session):
    """The field exists and reaches the planner's JSON."""
    src = hybrid.Source(
        concept_id=uuid.uuid4(), concept_path="db/tables/public--absence_records",
        title="absence_records", description="table in HR.public",
        connection_id=uuid.uuid4(), schema="public", table="absence_records",
        columns=("absence_id", "days_taken"), foreign_keys=(),
        entities=("Absence Record",),
    )
    card = hybrid._source_card(src)
    assert card["records_entities"] == ["Absence Record"], (
        "the planner is choosing between tables with no idea what they hold"
    )


def test_it_defaults_to_empty_not_missing():
    """A product whose build never wrote the edge still plans. The field is a
    help, not a precondition — an unmodelled estate must not stop answering."""
    src = hybrid.Source(
        concept_id=uuid.uuid4(), concept_path="p", title="t", description="",
        connection_id=uuid.uuid4(), schema="public", table="t",
        columns=("a",), foreign_keys=(),
    )
    assert hybrid._source_card(src)["records_entities"] == []


def test_the_loader_reads_the_grounding_edge(scoped_session):
    """The half that matters, against rows this test PLANTS.

    It used to look for a lake that already had a grounded entity and skip when
    it found none -- and it found none, because the fixture picks an arbitrary
    org and the modelled data lives in the other one. It passed by skipping,
    which is the failure this file exists to stop.
    """
    s = scoped_session.session
    lake = s.execute(T("SELECT id FROM helix_lakes WHERE org_id = :o LIMIT 1"),
                     {"o": scoped_session.org_id}).scalar()
    if not lake:
        pytest.skip("this database has no lake at all")

    ent_t, tbl_t = s.execute(
        T("SELECT (SELECT id FROM helix_node_type_registry"
          "         WHERE org_id = helix_current_org() AND key = 'Entity'),"
          "       (SELECT id FROM helix_node_type_registry"
          "         WHERE org_id = helix_current_org() AND key = 'Source Table')")
    ).first()
    edge_t = s.execute(
        T("SELECT id FROM helix_edge_type_registry"
          " WHERE org_id = helix_current_org() AND key = 'grounded_in'")
    ).scalar()
    assert ent_t and tbl_t and edge_t, "the registry is not seeded"

    tag = uuid.uuid4().hex[:8]
    table_path = f"probe_{tag}/tables/public--widgets"
    ids = {}
    for name, ntype, path in (("Widget", ent_t, f"entities/widget_{tag}"),
                              ("widgets", tbl_t, table_path)):
        cid = uuid.uuid4()
        s.execute(
            T("INSERT INTO helix_concepts"
              "  (id, org_id, lake_id, node_type_id, path, title, recorded_from)"
              " VALUES (:i, :o, :l, :n, :p, :t, now())"),
            {"i": cid, "o": scoped_session.org_id, "l": lake,
             "n": ntype, "p": path, "t": name},
        )
        ids[name] = cid

    s.execute(
        T("INSERT INTO helix_edges"
          "  (id, org_id, lake_id, edge_type_id, from_concept_id, to_concept_id,"
          "   family, proposal_state, provenance, recorded_from)"
          " VALUES (:i, :o, :l, :e, :f, :t, 'structure', 'accepted', 'human', now())"),
        {"i": uuid.uuid4(), "o": scoped_session.org_id, "l": lake, "e": edge_t,
         "f": ids["Widget"], "t": ids["widgets"]},
    )

    got = hybrid.entities_by_table(scoped_session, lake_id=lake, paths=[table_path])
    assert got == {table_path: ["Widget"]}, (
        f"the grounding edge is not being read: {got}"
    )


def test_a_table_nothing_grounds_comes_back_absent(scoped_session):
    """The negative half, so the test above cannot pass for the wrong reason."""
    lake = scoped_session.session.execute(
        T("SELECT id FROM helix_lakes WHERE org_id = :o LIMIT 1"),
        {"o": scoped_session.org_id}).scalar()
    if not lake:
        pytest.skip("this database has no lake at all")
    assert hybrid.entities_by_table(
        scoped_session, lake_id=lake, paths=["nothing/grounds--this"]) == {}


def test_the_planner_is_told_to_use_it():
    """The instruction, asserted so the field cannot be quietly orphaned: a
    card nobody is told to read is a card nobody reads."""
    assert "records_entities" in hybrid.PLANNER_PROMPT
    assert "CHOOSE THE TABLE BY WHAT IT RECORDS" in hybrid.PLANNER_PROMPT


def test_the_answer_may_not_claim_the_estate_lacks_data():
    """The second half of the same failure. Having queried the wrong table, the
    answer step explained the empty result by asserting the product held no
    absence-duration records — from a position that cannot see the estate."""
    assert 'DOES NOT INCLUDE' in hybrid.ANSWER_PROMPT
    assert "A NEGATIVE ANSWER IS A MEASURED RESULT" in hybrid.ANSWER_PROMPT
