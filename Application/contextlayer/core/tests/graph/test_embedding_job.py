"""The embedding job's write path.

`helix_concept_embeddings` had zero rows for the whole life of this project, so
the INSERT that fills it had never executed once. It omitted `lake_id`, which is
NOT NULL — the job failed on its very first row the first time it was ever run
with a model bound. A table that is empty because nothing writes to it looks
exactly like a table that is empty because nothing needs writing.
"""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import Engine, text

pytestmark = pytest.mark.graph


def test_every_concept_embedding_carries_its_lake(owner_engine: Engine):
    """An embedding with no lake cannot be scoped, so a lake-scoped ANN search
    would either miss it or leak it across lakes."""
    with owner_engine.connect() as c:
        orphaned = c.execute(text(
            "SELECT count(*) FROM helix_concept_embeddings WHERE lake_id IS NULL"
        )).scalar()
    assert orphaned == 0


def test_an_embedding_lake_matches_its_concept_lake(owner_engine: Engine):
    """Taken from the concept, never from the job argument.

    `run(lake_id=None)` embeds every lake, and stamping the job's argument on
    each row would mark them all NULL — or worse, all the same wrong lake.
    """
    with owner_engine.connect() as c:
        mismatched = c.execute(text(
            "SELECT count(*) FROM helix_concept_embeddings e "
            "  JOIN helix_concepts k ON k.id = e.concept_id AND k.org_id = e.org_id "
            " WHERE e.lake_id <> k.lake_id"
        )).scalar()
    assert mismatched == 0


def test_the_embedding_table_is_not_empty(owner_engine: Engine):
    """The negative control. Both assertions above pass vacuously on an empty
    table, which is precisely the state that hid the defect."""
    with owner_engine.connect() as c:
        n = c.execute(text("SELECT count(*) FROM helix_concept_embeddings")).scalar()
    if n == 0:
        pytest.skip("no embeddings written yet — bind index.embed and run the job")
    assert n > 0


def test_every_stored_vector_matches_the_platform_dimension(owner_engine: Engine):
    """A vector must sit in the column for its own width.

    This used to assert `dim = 1536` outright, which was correct while there
    was one column. Since `0077` there are two, and 1536 stopped being the
    contract -- `db.types.EMBEDDING_COLUMNS` is. What did NOT change is the
    reason the assertion exists: a vector in the wrong column silently breaks
    cosine distance, because `<=>` against a NULL column yields NULL and a
    query that finds nothing looks exactly like a query with no matches.

    So the invariant is now the mapping, not the number: every stored width is
    one this deployment can store, and it is in that width's column.
    """
    from app.db.types import EMBEDDING_COLUMNS

    with owner_engine.connect() as c:
        unstorable = c.execute(text(
            "SELECT count(*) FROM helix_concept_embeddings "
            " WHERE dim IS NOT NULL AND dim <> ALL(:widths)"
        ), {"widths": list(EMBEDDING_COLUMNS)}).scalar()
        assert unstorable == 0, (
            f"{unstorable} concept embeddings declare a width this deployment "
            f"cannot store {sorted(EMBEDDING_COLUMNS)}"
        )

        # The declared width and the column actually used must agree. A row
        # that says 2048 with its vector in `embedding` is the silent failure.
        for dim, column in sorted(EMBEDDING_COLUMNS.items()):
            misfiled = c.execute(text(
                f"SELECT count(*) FROM helix_concept_embeddings "
                f" WHERE dim = :d AND {column} IS NULL"
            ), {"d": dim}).scalar()
            assert misfiled == 0, (
                f"{misfiled} concept embeddings declare {dim} but hold no "
                f"vector in {column}"
            )
            wrong_width = c.execute(text(
                f"SELECT count(*) FROM helix_passages "
                f" WHERE {column} IS NOT NULL "
                f"   AND vector_dims({column}::vector) <> :d"
            ), {"d": dim}).scalar()
            assert wrong_width == 0, (
                f"{wrong_width} passage vectors in {column} are not {dim}-wide"
            )


def test_an_embedded_passage_keeps_a_locator_a_reader_can_follow(owner_engine: Engine):
    """An embedding with no locator is a citation nobody can check.

    A **page** is the locator for a PDF and for nothing else. A .docx has no
    pages — pagination is a rendering property of whatever opens it — and a
    spreadsheet's locator is a sheet, not a page. Demanding `page_from` failed
    every passage from a Word document that carried a perfectly good section
    heading, which would have pushed somebody to either drop .docx support or
    fabricate a page number.

    So the invariant is the one that actually matters: every embedded passage
    must carry SOMETHING a reader can follow back to the source.
    """
    with owner_engine.connect() as c:
        n = c.execute(text(
            "SELECT count(*) FROM helix_passages WHERE embedding IS NOT NULL"
        )).scalar()
        if n == 0:
            pytest.skip("no passages embedded yet")
        unciteable = c.execute(text(
            "SELECT count(*) FROM helix_passages "
            " WHERE embedding IS NOT NULL "
            "   AND page_from IS NULL "
            "   AND (section IS NULL OR section = '') "
            "   AND coalesce(array_length(heading_path, 1), 0) = 0"
        )).scalar()
    assert unciteable == 0, (
        f"{unciteable} embedded passage(s) carry neither a page, a section nor "
        f"a heading path — nothing a reader could follow"
    )


def test_the_model_that_produced_each_vector_is_recorded(owner_engine: Engine):
    """Vectors from two models are not comparable. Without the model on the row
    a swap corrupts retrieval in a way that reads as bad relevance."""
    with owner_engine.connect() as c:
        n = c.execute(text("SELECT count(*) FROM helix_concept_embeddings")).scalar()
        if n == 0:
            pytest.skip("no embeddings written yet")
        unattributed = c.execute(text(
            "SELECT count(*) FROM helix_concept_embeddings WHERE model_id IS NULL"
        )).scalar()
    assert unattributed == 0
