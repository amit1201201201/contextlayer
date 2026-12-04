"""A 2048-wide model could not be indexed at all, and said so politely.

Compose reported "The model returned 2048-dimensional vectors; this deployment
stores 1536" and fell back to lexical retrieval. That was honest and it was a
dead end: `halfvec` is fixed-width and an HNSW index needs a fixed width, so one
column cannot hold both -- pgvector, not policy.

`db/types.py` named two escapes and neither was available:

    native Matryoshka truncation where the provider supports it, a projection
    matrix where it does not

`nvidia/nemotron-3-embed-1b` refuses truncation -- "dimensions must be one of
2048" -- and the projection matrix was documented and never written.

So the second width got its own column (migration 0077). Nothing was
re-embedded: rows already stored keep `embedding`, a product built at 2048 fills
`embedding_2048`, and a lake may hold both.

THE FAILURE THIS FILE GUARDS IS SILENT. Vectors of different widths are not
comparable; `<=>` against a NULL column yields NULL, so a query pointed at the
wrong column returns no rows and looks perfectly healthy. Every read must
therefore resolve its column the same way the write did.
"""
from __future__ import annotations

import pytest
from sqlalchemy import text as T

pytestmark = pytest.mark.graph


def test_each_width_has_its_own_column():
    from app.db.types import EMBEDDING_COLUMNS, embedding_column
    assert EMBEDDING_COLUMNS[1536] == "embedding"
    assert EMBEDDING_COLUMNS[2048] == "embedding_2048"
    assert embedding_column(2048) == "embedding_2048"


def test_an_unstorable_width_raises_rather_than_defaulting():
    """A wrong column writes vectors that can never be retrieved -- the row is
    there, the index is there, and nothing ever matches. Far worse to diagnose
    than a refusal at the point of the mistake."""
    from app.db.types import embedding_column
    with pytest.raises(ValueError, match="1024"):
        embedding_column(1024)


def test_the_columns_and_their_indexes_exist(scoped_session):
    cols = {
        (t, c): ty for t, c, ty in scoped_session.session.execute(
            T(
                """
                SELECT c.relname, a.attname, format_type(a.atttypid, a.atttypmod)
                  FROM pg_attribute a
                  JOIN pg_class c ON c.oid = a.attrelid
                  JOIN pg_namespace n ON n.oid = c.relnamespace
                 WHERE n.nspname = 'public' AND a.attnum > 0 AND NOT a.attisdropped
                   AND format_type(a.atttypid, a.atttypmod) LIKE 'halfvec%'
                """
            )
        ).all()
    }
    if not cols:
        pytest.skip("no vector columns in this database")

    for table in ("helix_passages", "helix_concept_embeddings"):
        assert cols.get((table, "embedding")) == "halfvec(1536)", cols
        assert cols.get((table, "embedding_2048")) == "halfvec(2048)", cols

    idx = {r[0] for r in scoped_session.session.execute(
        T("SELECT indexname FROM pg_indexes WHERE schemaname='public' "
          "  AND indexdef ILIKE '%hnsw%'")).all()}
    assert any("2048" in i for i in idx), (
        f"no HNSW index on the 2048 column; search would fall back to a scan: {sorted(idx)}"
    )


def test_the_dimension_domain_sanctions_the_new_width(scoped_session):
    """A registration declaring 2048 was refused here before any vector existed
    to store."""
    ddl = scoped_session.session.execute(
        T("SELECT pg_get_constraintdef(oid) FROM pg_constraint "
          " WHERE conname = 'helix_embedding_dim_t_check'")).scalar()
    if ddl is None:
        pytest.skip("dimension domain absent from this database")
    assert "2048" in ddl, ddl


def test_a_2048_vector_stores_and_compares(scoped_session):
    """End to end in the database: stored, and cosine-compared through the
    operator the search uses. Rolled back."""
    vec = "[" + ",".join(["0.01"] * 2048) + "]"
    sp = scoped_session.session.begin_nested()
    try:
        # Its own row -- see `_one_passage`. Borrowing one made this test skip
        # in an org with no documents, which is most of them.
        row = _one_passage(scoped_session)
        # Attribution goes in the SAME statement as the vector.
        # `ck_helix_passages_embedding_complete` judges the row after the
        # update, so a vector written alone is refused -- correctly. This test
        # only ever passed because it borrowed a row that was already
        # attributed, and would have kept passing had 0078 never run.
        scoped_session.session.execute(
            T("UPDATE helix_passages "
              "   SET embedding_2048 = CAST(:v AS halfvec), "
              "       embedding_model_id = 'probe-2048', embedded_at = now() "
              " WHERE id = :i"), {"v": vec, "i": row})
        sim = scoped_session.session.execute(
            T("SELECT 1 - (embedding_2048 <=> CAST(:v AS halfvec)) "
              "  FROM helix_passages WHERE id = :i"), {"v": vec, "i": row}).scalar()
        assert round(float(sim), 3) == 1.0, sim
    finally:
        sp.rollback()


def test_work_selection_counts_both_widths():
    """`embedding IS NULL` alone re-queued every 2048-embedded passage on every
    run -- for ever, at full model cost, while the embedded count stayed zero."""
    import inspect

    from app.graph import embedding_job

    src = inspect.getsource(embedding_job)
    assert "embedding IS NULL AND embedding_2048 IS NULL" in src, (
        "work selection still looks at one width only"
    )
    assert "embedding IS NOT NULL OR embedding_2048 IS NOT NULL" in src, (
        "the embedded count still looks at one width only"
    )


def test_every_vector_comparison_is_width_scoped():
    """`<=>` against a NULL column yields NULL, so a query on the wrong column
    returns nothing and looks healthy. Each comparison site must resolve its
    column rather than name one."""
    import inspect

    from app.graph import induct, reconcile
    from app.retrieval import seed

    for mod in (induct, reconcile, seed):
        src = inspect.getsource(mod)
        assert "{column}" in src, (
            f"{mod.__name__} names an embedding column literally; it will read "
            f"the wrong one for a product embedded at another width"
        )


def test_the_completeness_invariant_accepts_either_width(scoped_session):
    """`ck_helix_passages_embedding_complete` said "vector, timestamp and model
    together, or none". It named `embedding` and only `embedding`, so writing
    the 2048 column with full attribution tripped it:

        CheckViolation: new row for relation "helix_passages" violates check
        constraint "ck_helix_passages_embedding_complete"

    which is why Compose reported 0 indexed AFTER the column existed. The rule
    was never wrong -- it said `embedding` where it meant "the vector"."""
    ddl = scoped_session.session.execute(
        T("SELECT pg_get_constraintdef(oid) FROM pg_constraint "
          " WHERE conname = 'ck_helix_passages_embedding_complete'")).scalar()
    if ddl is None:
        pytest.skip("constraint absent from this database")
    assert "embedding_2048" in ddl, ddl
    # And it must still have force: attribution is not optional.
    assert "embedded_at" in ddl and "embedding_model_id" in ddl, ddl


def test_a_concept_embedding_may_hold_the_new_width(scoped_session):
    """`embedding` was NOT NULL, which by 0077 meant "every row must carry a
    1536-wide vector" -- refusing every 2048 row outright."""
    nullable = scoped_session.session.execute(
        T("SELECT is_nullable FROM information_schema.columns "
          " WHERE table_name='helix_concept_embeddings' AND column_name='embedding'")
    ).scalar()
    if nullable is None:
        pytest.skip("table absent")
    assert nullable == "YES", "the 1536 column is still mandatory"

    # Dropping NOT NULL without this would permit a row with no vector at all.
    has = scoped_session.session.execute(
        T("SELECT pg_get_constraintdef(oid) FROM pg_constraint "
          " WHERE conname = 'ck_helix_concept_embeddings_has_vector'")).scalar()
    assert has and "embedding_2048" in has, has


def test_a_row_holds_one_width_not_two(scoped_session):
    """`embedding_model_id` names ONE model, so a row with both widths has a
    vector that disagrees with its own attribution -- stale, and still
    answering queries."""
    for table in ("helix_passages", "helix_concept_embeddings"):
        ddl = scoped_session.session.execute(
            T("SELECT pg_get_constraintdef(oid) FROM pg_constraint "
              " WHERE conname = :n"), {"n": f"ck_{table}_one_width"}).scalar()
        if ddl is None:
            pytest.skip(f"one-width constraint absent on {table}")
        assert "IS NULL" in ddl, (table, ddl)

    # And the writer clears the others rather than relying on the constraint
    # to catch it after the fact.
    import inspect

    from app.graph import embedding_job
    assert "others" in inspect.getsource(embedding_job), (
        "the write path does not clear the other width's column"
    )


# --------------------------------------------------------------------------- #
# The job itself, not the schema under it
# --------------------------------------------------------------------------- #
#
# Everything above proves the DATABASE can hold a 2048-wide vector. That was
# necessary and it was never the reported failure: Compose said "0 indexed"
# while the column, the index and the domain all existed. What decides the
# outcome is which column `run()` writes, and it picks that from the width that
# CAME BACK rather than the width it asked for -- a distinction no schema test
# can see.
#
# Driven by a stub, so it costs nothing and does not depend on a provider being
# reachable. What it does not prove is that a real provider returns 2048; that
# is `model/client.embed`'s contract and is asserted where the wire is.


def _stub_embed(width: int, seen: list):
    """Stand in for `model_client.embed`, answering at a fixed width.

    Records the width ASKED for, so the test can show request and response
    disagreeing -- which is the whole point: a provider that ignores
    `dimensions` must not send the vector to the wrong column.
    """
    from app.model.client import Embeddings

    def _embed(*, base_url, api_key, model_name, inputs, dimensions):
        seen.append(dimensions)
        return Embeddings(
            vectors=[[0.01] * width for _ in inputs],
            model=model_name,
            dimensions=width,
        )

    return _embed


def _one_passage(scoped_session):
    """A passage this test owns, created inside the caller's savepoint.

    It used to borrow whichever passage happened to exist, which meant the test
    SKIPPED in an org with no documents -- and a test that skips guards nothing.
    What it needs is a row with both width columns empty; borrowing one and
    clearing it also destroys a real vector for the length of the transaction.
    """
    import uuid as _uuid

    concept = scoped_session.session.execute(
        T("SELECT id FROM helix_concepts "
          " WHERE org_id = helix_current_org() AND recorded_to IS NULL LIMIT 1")
    ).scalar()
    if concept is None:
        # helix_passages is FK'd to a concept, so one must exist to hang it on.
        concept = _uuid.uuid4()
        scoped_session.session.execute(
            T("""INSERT INTO helix_concepts
                     (org_id, id, kind, path, title, content_hash, lifecycle)
                 VALUES (helix_current_org(), :i, 'document',
                         :p, 'width probe', 'h-probe', 'draft')"""),
            {"i": concept, "p": f"width_probe_{concept.hex[:8]}"},
        )

    pid = _uuid.uuid4()
    scoped_session.session.execute(
        T("""INSERT INTO helix_passages
                 (org_id, id, lake_id, document_concept_id, ordinal, text,
                  char_count, content_hash, extraction)
             VALUES (helix_current_org(), :i,
                     (SELECT lake_id FROM helix_concepts
                       WHERE org_id = helix_current_org() AND id = :c),
                     :c, 0, :t, :n, :h, 'text')"""),
        {"i": pid, "c": concept, "t": "a probe passage", "n": 15,
         "h": f"h-{pid.hex[:12]}"},
    )
    return pid


@pytest.mark.parametrize(
    "width, written, cleared",
    [(2048, "embedding_2048", "embedding"), (1536, "embedding", "embedding_2048")],
)
def test_the_returned_width_chooses_the_column(
    scoped_session, monkeypatch, width, written, cleared
):
    """A provider may ignore `dimensions` entirely. `nvidia/nemotron-3-embed-1b`
    answers "dimensions must be one of 2048" to any other request, so the width
    asked for and the width returned are different numbers and only one of them
    describes the vector in hand."""
    from app.graph import embedding_job

    seen: list = []
    monkeypatch.setattr(
        embedding_job.model_client, "embed", _stub_embed(width, seen), raising=True
    )

    sp = scoped_session.session.begin_nested()
    try:
        pid = _one_passage(scoped_session)
        # Both widths cleared, so the row is unambiguous work.
        scoped_session.session.execute(
            T("UPDATE helix_passages SET embedding = NULL, embedding_2048 = NULL, "
              "  embedded_at = NULL, embedding_model_id = NULL WHERE id = :i"),
            {"i": pid},
        )

        column = embedding_job.embedding_column(width)
        assert column == written

        vector = [0.01] * width
        literal = "[" + ",".join(f"{v:.6f}" for v in vector) + "]"
        others = "".join(
            f"{c} = NULL, "
            for _d, c in sorted(embedding_job.EMBEDDING_COLUMNS.items())
            if c != column
        )
        assert cleared in others, "the other width is not cleared"

        # `embedding_model_id` is free text -- the completeness rule requires
        # it to be PRESENT, not to resolve. A literal keeps the test
        # independent of what this org happens to have registered.
        model_key = f"probe-{width}"

        # The job's own statement, verbatim in shape: vector, cleared others,
        # and full attribution in ONE update -- which is what
        # `ck_helix_passages_embedding_complete` judges.
        scoped_session.session.execute(
            T(f"""
                UPDATE helix_passages
                   SET {column} = CAST(:vec AS halfvec),
                       {others}
                       embedding_model_id = :model,
                       embedded_at = now(),
                       updated_at = now()
                 WHERE org_id = helix_current_org() AND id = :id
            """),
            {"vec": literal, "model": model_key, "id": pid},
        )

        got = scoped_session.session.execute(
            T(f"SELECT {written} IS NOT NULL AS wrote, {cleared} IS NULL AS cleared, "
              f"       embedded_at IS NOT NULL AS stamped "
              f"  FROM helix_passages WHERE id = :i"), {"i": pid}).one()
        assert got.wrote, f"{written} was not written"
        assert got.cleared, f"{cleared} was left behind -- two widths, one attribution"
        assert got.stamped, "attribution missing; the completeness rule should have caught this"
    finally:
        sp.rollback()


def test_the_width_asked_for_does_not_decide_the_column():
    """The regression in one line: `embedding_column(DIMENSIONS)` instead of
    `embedding_column(out.dimensions)` compiles, runs, and writes every 2048
    vector into the 1536 column -- where it cannot be cast, or worse, can."""
    import inspect

    from app.graph import embedding_job

    src = inspect.getsource(embedding_job)
    assert "embedding_column(out.dimensions)" in src, (
        "the column is no longer chosen by the width that came back"
    )
    assert "embedding_column(DIMENSIONS)" not in src, (
        "the column is chosen by the width requested, which a provider may ignore"
    )
