"""Terminology — the vocabulary that existed and did not work.

The ontology engine proposed aliases and a steward typed synonyms, both into
`frontmatter`, and **nothing read either**. So a search for what a thing is
commonly called found nothing at all, while the platform displayed the aliases
as though they were doing something.

The behaviours worth holding are the ones a rename depends on.
"""
from __future__ import annotations

import uuid

import pytest
from sqlalchemy import text

from app.ontology import terms


class _Scoped:
    def __init__(self, session, org_id):
        self.session = session
        self.org_id = org_id


@pytest.fixture
def lake(owner_engine, org_a):
    ids = {k: uuid.uuid4() for k in ("lake", "prod", "concept")}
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
        "VALUES (:i, :o, :w, :k, 'terms fixture', :p)"),
        {"i": ids["lake"], "o": org_a, "w": ws, "k": f"trm-{tag}", "p": f"trm_{tag}"})
    conn.execute(text(
        "INSERT INTO helix_context_products (id, org_id, workspace_id, lake_id, key, name) "
        "VALUES (:i, :o, :w, :l, :k, 'Terms Product')"),
        {"i": ids["prod"], "o": org_a, "w": ws, "l": ids["lake"], "k": f"tp-{tag}"})

    nt = conn.execute(text(
        "SELECT id FROM helix_node_type_registry WHERE key = 'Entity'")).scalar()
    conn.execute(text(
        "INSERT INTO helix_concepts (id, org_id, lake_id, product_id, path, title, "
        "  node_type_id, lifecycle, frontmatter) "
        "VALUES (:i, :o, :l, :p, :path, 'Widget', :nt, 'active', "
        '        \'{"aliases": ["Doohickey"], "synonyms": ["Gizmo"]}\'::jsonb)'),
        {"i": ids["concept"], "o": org_a, "l": ids["lake"], "p": ids["prod"],
         "path": f"t/widget-{tag}", "nt": nt})

    yield ids, _Scoped(conn, org_a)
    tx.rollback()
    conn.close()


def test_a_retired_name_still_finds_the_current_concept(lake):
    """The behaviour a rename depends on.

    Refusing to match an old name is how a rename becomes a silent hole in
    retrieval: the thing is still there, and the word people know for it stops
    working.
    """
    ids, scoped = lake
    terms.add(scoped, lake_id=ids["lake"], product_id=ids["prod"],
              concept_id=ids["concept"], term="Thingamajig", kind="deprecated",
              source="steward")

    hits = terms.concepts_for_terms(
        scoped, lake_id=ids["lake"], product_id=ids["prod"], terms=["thingamajig"])
    assert len(hits) == 1
    assert hits[0]["title"] == "Widget"
    assert hits[0]["retired"] is True, (
        "the result must say the term is retired, or the answer silently comes "
        "back under a name nobody uses"
    )


def test_a_retired_name_is_never_offered_as_a_label(lake):
    """Matching and displaying are different questions.

    A deprecated term that still appeared in the label list would make the
    retirement decorative.
    """
    ids, scoped = lake
    terms.add(scoped, lake_id=ids["lake"], product_id=ids["prod"],
              concept_id=ids["concept"], term="Thingamajig", kind="deprecated",
              source="steward", approved_by=scoped.org_id)

    labels = terms.labels_for(scoped, concept_id=ids["concept"])
    for kind in terms.DISPLAY_KINDS:
        assert "Thingamajig" not in labels.get(kind, [])
    assert "Thingamajig" in labels.get("deprecated", []), (
        "it must still be visible AS deprecated — hiding it entirely loses the "
        "record that the name existed"
    )


def test_an_unapproved_term_is_searchable(lake):
    """Approval gates display, not matching.

    A machine-proposed alternate that cannot be searched until somebody clicks
    approve means the review queue's depth decides whether search works.
    """
    ids, scoped = lake
    terms.add(scoped, lake_id=ids["lake"], product_id=ids["prod"],
              concept_id=ids["concept"], term="Sprocket", kind="alternate",
              source="ontology-engine")

    hits = terms.concepts_for_terms(
        scoped, lake_id=ids["lake"], product_id=ids["prod"], terms=["sprocket"])
    assert hits and hits[0]["state"] == "proposed"
    assert terms.labels_for(scoped, concept_id=ids["concept"]) == {}, (
        "unapproved terms must not be displayed"
    )


def test_the_backfill_promotes_both_frontmatter_shapes(lake):
    """Two producers wrote to two keys and neither had a reader."""
    ids, scoped = lake
    out = terms.backfill_from_frontmatter(
        scoped, lake_id=ids["lake"], product_id=ids["prod"])

    assert out["terms"] >= 3, out
    found = {
        h["matched"] for h in terms.concepts_for_terms(
            scoped, lake_id=ids["lake"], product_id=ids["prod"],
            terms=["doohickey", "gizmo", "widget"])
    }
    assert {"Doohickey", "Gizmo", "Widget"} <= found


def test_the_title_is_recorded_as_the_preferred_label(lake):
    """A consumer reading the term table alone must see the whole vocabulary,
    not everything except the main name."""
    ids, scoped = lake
    terms.backfill_from_frontmatter(
        scoped, lake_id=ids["lake"], product_id=ids["prod"])

    row = scoped.session.execute(text(
        "SELECT kind FROM helix_terms WHERE concept_id = :c AND term = 'Widget'"),
        {"c": ids["concept"]}).scalar()
    assert row == "preferred"


def test_the_backfill_is_idempotent(lake):
    """It runs on every build. A second pass must add nothing."""
    ids, scoped = lake
    terms.backfill_from_frontmatter(scoped, lake_id=ids["lake"], product_id=ids["prod"])
    again = terms.backfill_from_frontmatter(
        scoped, lake_id=ids["lake"], product_id=ids["prod"])
    assert again["terms"] == 0


def test_a_second_write_does_not_reset_a_human_decision(lake):
    """`ON CONFLICT DO NOTHING`, not an update.

    A term already present may have been approved or deprecated by a person,
    and a re-run of the engine that silently reset it would undo that with no
    trace.
    """
    ids, scoped = lake
    terms.add(scoped, lake_id=ids["lake"], product_id=ids["prod"],
              concept_id=ids["concept"], term="Sprocket", kind="deprecated",
              source="steward", approved_by=scoped.org_id)
    terms.add(scoped, lake_id=ids["lake"], product_id=ids["prod"],
              concept_id=ids["concept"], term="Sprocket", kind="alternate",
              source="ontology-engine")

    kind = scoped.session.execute(text(
        "SELECT kind FROM helix_terms WHERE concept_id = :c AND term = 'Sprocket'"),
        {"c": ids["concept"]}).scalar()
    assert kind == "deprecated", "the engine overwrote a steward's retirement"


def test_terms_are_scoped_to_a_layer(lake):
    """A product may call a shared concept something its own people use
    without renaming it for everybody."""
    ids, scoped = lake
    terms.add(scoped, lake_id=ids["lake"], product_id=ids["prod"],
              concept_id=ids["concept"], term="Sprocket", source="steward")

    assert terms.concepts_for_terms(
        scoped, lake_id=ids["lake"], product_id=None, terms=["sprocket"]) == []


def test_an_approved_term_must_name_its_approver(lake):
    """Otherwise "approved" means "written"."""
    ids, scoped = lake
    with pytest.raises(Exception):
        scoped.session.execute(text(
            "INSERT INTO helix_terms (org_id, lake_id, concept_id, term, source, state) "
            "VALUES (:o, :l, :c, 'Bare', 'steward', 'approved')"),
            {"o": scoped.org_id, "l": ids["lake"], "c": ids["concept"]})
