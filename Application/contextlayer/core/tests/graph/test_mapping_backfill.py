"""Indexing the concepts that predate the mapping writer.

The pre-P3 frontmatter shape is a `maps_to` STRING and nothing else:

    "HR Payroll (Neon).payslips.gross_amount"

which embeds the connection's DISPLAY NAME. That is the defect the row format
exists to fix, and a backfill cannot fix it retroactively — a renamed connection
leaves a string naming something that no longer exists. What the backfill CAN
do is resolve what is resolvable and be explicit about the rest, which is what
these tests hold it to.
"""
from __future__ import annotations

import json
import uuid

import pytest
from sqlalchemy import text

from app.graph.ontology_engine import mappings


class _Scoped:
    def __init__(self, session, org_id):
        self.session = session
        self.org_id = org_id


@pytest.fixture
def pre_p3(owner_engine, org_a):
    """One concept in the pre-P3 shape, over the real connection catalogue."""
    conn = owner_engine.connect()
    tx = conn.begin()
    conn.execute(text("SELECT set_config('app.org_id', :o, true)"), {"o": str(org_a)})

    obj = conn.execute(text(
        "SELECT o.object_name, n.name AS conn_name, o.columns "
        "  FROM helix_discovered_objects o "
        "  JOIN helix_connections n ON n.id = o.connection_id "
        " WHERE o.org_id = :o AND o.object_kind = 'table' "
        "   AND o.disappeared_at IS NULL LIMIT 1"), {"o": org_a}).first()
    lake = conn.execute(text(
        "SELECT id FROM helix_lakes WHERE org_id = :o LIMIT 1"), {"o": org_a}).scalar()
    if obj is None or lake is None:
        tx.rollback()
        conn.close()
        pytest.skip("no discovered object in this org to resolve a mapping against")

    column = (obj.columns or [{}])[0].get("name")
    node_type = conn.execute(text(
        "SELECT id FROM helix_node_type_registry WHERE key = 'Entity'")).scalar()
    cid = uuid.uuid4()
    frontmatter = {"attributes": [
        # Resolvable: names a real connection and a real object.
        {"name": "Resolvable",
         "maps_to": f"{obj.conn_name}.{obj.object_name}.{column}",
         "semantic_role": "identifier"},
        # Orphaned: the connection was renamed after this was written.
        {"name": "Orphaned",
         "maps_to": f"A Connection Nobody Has.{obj.object_name}.{column}",
         "semantic_role": "monetary"},
        # Malformed: two segments, not three. Neither guessed at nor crashed on.
        {"name": "Malformed", "maps_to": "just.two", "semantic_role": "text"},
    ]}
    conn.execute(
        text("INSERT INTO helix_concepts "
             "  (id, org_id, lake_id, product_id, path, title, node_type_id, "
             "   lifecycle, frontmatter) "
             "VALUES (:i, :o, :l, NULL, :p, 'Pre-P3 Entity', :nt, 'draft', "
             "        CAST(:fm AS jsonb))"),
        {"i": cid, "o": org_a, "l": lake, "p": f"entities/pre-p3-{cid.hex[:8]}",
         "nt": node_type, "fm": json.dumps(frontmatter)},
    )

    yield cid, lake, column, obj.object_name, _Scoped(conn, org_a)
    tx.rollback()
    conn.close()


def test_a_resolvable_mapping_is_indexed_and_marked_as_a_backfill(pre_p3):
    cid, lake, column, object_name, scoped = pre_p3
    out = mappings.backfill(scoped, lake_id=lake, product_id=None)

    assert out["written"] >= 1
    row = scoped.session.execute(text(
        "SELECT attribute_name, object_name, column_name, source, object_id "
        "  FROM helix_semantic_mappings WHERE concept_id = :c"), {"c": cid}).first()

    assert row.attribute_name == "Resolvable"
    assert (row.object_name, row.column_name) == (object_name, column)
    assert row.source == "backfill", (
        "Provenance must distinguish a reconstructed mapping from one the "
        "engine asserted: the reconstruction rests on a display name."
    )
    assert row.object_id is not None, "the whole point is keying on the id"


def test_an_unresolvable_mapping_is_reported_rather_than_guessed(pre_p3):
    """A renamed connection has no correct answer, so none is invented.

    Attributing the concept to *some* connection with a similar name would be
    the silent semantic repair standing rule 1 forbids — and it would put the
    concept in the wrong blast radius, which is worse than leaving it in a
    conservative one.
    """
    cid, lake, _, _, scoped = pre_p3
    out = mappings.backfill(scoped, lake_id=lake, product_id=None)

    assert out["unresolved"] == 2, "the orphan and the malformed string"
    assert any("A Connection Nobody Has" in s for s in out["unresolved_examples"])

    names = scoped.session.execute(text(
        "SELECT attribute_name FROM helix_semantic_mappings WHERE concept_id = :c"),
        {"c": cid}).scalars().all()
    assert "Orphaned" not in names
    assert "Malformed" not in names


def test_running_it_twice_writes_nothing_the_second_time(pre_p3):
    """Idempotent by the NOT EXISTS guard, so it can sit in every build."""
    _, lake, _, _, scoped = pre_p3
    first = mappings.backfill(scoped, lake_id=lake, product_id=None)
    second = mappings.backfill(scoped, lake_id=lake, product_id=None)

    assert first["written"] >= 1
    assert second["written"] == 0
    assert second["concepts"] == 0
