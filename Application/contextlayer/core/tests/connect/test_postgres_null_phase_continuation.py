"""DB-touching regression test for `read()`'s NULL-phase -> phase-B continuation within
one call.

REGRESSION covered: `read()`'s NULL-watermark phase used to `return` immediately after
yielding whatever NULL-phase rows it found, even when that phase was fully exhausted well
within the caller's requested `limit` -- silently stranding any phase-B (non-NULL-watermark)
rows behind it for a caller using the natural "a batch shorter than `limit` means done"
convention. The fix makes a single `read()` call continue into phase B with the remaining
budget once phase A is confirmed exhausted (its `limit + 1`-row peek-ahead fetch returned
`<= limit` rows), rather than returning early.

Uses the test database convention from `tests/conftest.py`: the `owner_url`/`owner_engine`
fixtures, which read HELIX_MIGRATION_DATABASE_URL (falling back to HELIX_DATABASE_URL) from
the environment or the repo-root .env, and `pytest.skip()` cleanly rather than erroring when
no database is reachable. `owner_engine` is used because these fixtures need `CREATE
SCHEMA`/`CREATE TABLE`, which the migration role has and the application role is not
guaranteed to. (`tests/connect/test_postgres_azure.py` is NOT this convention -- it is fully
`monkeypatch`-based and never opens a real connection, so it has no DSN to match.)

This is a narrow, single-scenario regression test for the specific bug fixed here -- the
full 5-check certification-derived suite (ties, resumability, delimiter keys, exactly-once,
...) lives in `test_postgres_pagination.py`.
"""
import uuid

import pytest
from sqlalchemy import text

from app.connect.postgres import PostgresConnector


@pytest.fixture
def pg_schema(owner_engine):
    schema = f"nullphase_{uuid.uuid4().hex[:8]}"
    with owner_engine.connect() as conn:
        conn.execute(text(f'CREATE SCHEMA "{schema}"'))
        conn.commit()
        yield conn, schema
        conn.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        conn.commit()


def test_read_continues_into_phase_b_within_one_call_when_null_phase_is_exhausted(
    pg_schema, owner_url
):
    conn, schema = pg_schema
    conn.execute(text(
        f'CREATE TABLE "{schema}".mixed (id int PRIMARY KEY, updated_at timestamptz)'
    ))
    conn.execute(text(
        f'INSERT INTO "{schema}".mixed VALUES '
        "(1, NULL), (2, NULL), (3, '2026-01-01T00:00:00Z')"
    ))
    conn.commit()

    connector = PostgresConnector()
    rows = list(connector.read(
        {"url": owner_url},
        {"schema_name": schema, "object": "mixed", "limit": 3, "cursor_column": "updated_at"},
    ))

    assert len(rows) == 3, (
        f"got {len(rows)} of 3 rows in one call — phase B rows were stranded behind an "
        "exhausted NULL phase"
    )
    assert {r["id"] for r in rows} == {1, 2, 3}


def test_read_stays_in_phase_a_when_more_null_rows_remain_beyond_the_page(
    pg_schema, owner_url
):
    # Sanity counterpart: when phase A is NOT exhausted (more NULL rows than the page can
    # hold), a call must still return exactly `limit` NULL-phase rows and not spill into
    # phase B early — the continuation must be conditional on genuine exhaustion, not
    # unconditional.
    conn, schema = pg_schema
    conn.execute(text(
        f'CREATE TABLE "{schema}".manynull (id int PRIMARY KEY, updated_at timestamptz)'
    ))
    conn.execute(text(
        f'INSERT INTO "{schema}".manynull VALUES '
        "(1, NULL), (2, NULL), (3, NULL), (4, '2026-01-01T00:00:00Z')"
    ))
    conn.commit()

    connector = PostgresConnector()
    rows = list(connector.read(
        {"url": owner_url},
        {"schema_name": schema, "object": "manynull", "limit": 2, "cursor_column": "updated_at"},
    ))

    assert len(rows) == 2
    assert {r["id"] for r in rows} == {1, 2}
    assert all(r["updated_at"] is None for r in rows)


def test_read_skips_null_phase_without_a_tie_break_column(pg_schema, owner_url):
    # No primary key -> discover()'s PK lookup finds nothing -> pk_col stays None ->
    # tie_ident is falsy throughout read(). Traced against the current control flow: with
    # tie_ident falsy, `null_rows` stays `[]`, `len(null_rows) > limit` is False, so the
    # block falls straight through to "exhausted" handling with nothing yielded, `remaining
    # = limit - 0 = limit`, and it drops into phase B with the ORIGINAL limit and no
    # tie-break in ORDER BY.
    #
    # Phase B used to unconditionally filter `WHERE {oc_ident} IS NOT NULL`, which meant a
    # NULL-watermark row was never returned by this path on ANY call, ever, when no
    # tie-break column exists -- a real regression against the pre-cursor-pagination
    # behaviour (a bare `SELECT * LIMIT n`, no filter). The fix drops that filter when
    # `wm is None` and there is no tie-break column, so PostgreSQL's default "NULL sorts
    # last under ascending ORDER BY" surfaces the NULL row whenever it fits in the batch --
    # both rows fit here, so both now come back.
    conn, schema = pg_schema
    conn.execute(text(
        f'CREATE TABLE "{schema}".no_pk_table (val text, updated_at timestamptz)'
    ))
    conn.execute(text(
        f'INSERT INTO "{schema}".no_pk_table VALUES '
        "('a', NULL), ('b', '2026-01-01T00:00:00Z')"
    ))
    conn.commit()

    connector = PostgresConnector()
    rows = list(connector.read(
        {"url": owner_url},
        {"schema_name": schema, "object": "no_pk_table", "limit": 10, "cursor_column": "updated_at"},
    ))

    assert len(rows) == 2, (
        f"got {len(rows)} of 2 rows -- the NULL-watermark row was dropped even though it "
        "fits within the batch limit"
    )
    assert {r["val"] for r in rows} == {"a", "b"}


def test_read_degrades_to_no_tie_break_for_a_composite_primary_key(pg_schema, owner_url):
    # A composite primary key (PRIMARY KEY (a, b)) is not unique in any single column
    # alone. The PK-discovery query orders candidate columns by their position in the
    # constraint (`ORDER BY k.ord`) -- taking just the first one, as a bare `LIMIT 1` used
    # to, would let the row-wise tie-break comparison `(oc, tie) > (:wm, :key)` silently
    # skip rows that share both the watermark and that first column but differ in the
    # second, the exact row-loss bug class this pagination scheme exists to prevent.
    #
    # The fix detects a composite PK (more than one column returned) and sets `pk_col` (and
    # therefore `tie_ident`) to `None`, degrading to the same documented no-tie-break
    # fallback already exercised for a no-PK table above
    # (`test_read_skips_null_phase_without_a_tie_break_column`). This test's job is to
    # confirm that degrade actually happens: `read()` must not error against a genuinely
    # composite PK, and must not silently corrupt results by pretending a single column of
    # it is a valid tie-break.
    conn, schema = pg_schema
    conn.execute(text(
        f'CREATE TABLE "{schema}".composite_pk_table '
        "(a int, b int, val text, updated_at timestamptz, PRIMARY KEY (a, b))"
    ))
    conn.execute(text(
        f'INSERT INTO "{schema}".composite_pk_table VALUES '
        "(1, 1, 'null-wm', NULL), (1, 2, 'has-wm', '2026-01-01T00:00:00Z')"
    ))
    conn.commit()

    connector = PostgresConnector()
    # Both rows share `a = 1` -- if the composite PK were mistakenly treated as a valid
    # single-column tie-break on `a`, this would be exactly the row-loss scenario Finding 3
    # exists to prevent. Must not raise, either: a naive tie-break column choice here could
    # also surface as a SQL error rather than a silent drop, depending on the comparison.
    rows = list(connector.read(
        {"url": owner_url},
        {
            "schema_name": schema, "object": "composite_pk_table", "limit": 10,
            "cursor_column": "updated_at",
        },
    ))

    # Same outcome as the no-PK fallback above: no usable tie-break column, so both rows
    # come back via the plain `ORDER BY updated_at LIMIT n` path (Finding 4) rather than a
    # keyset comparison that would be unsound over `a` alone.
    assert len(rows) == 2, (
        f"got {len(rows)} of 2 rows -- a composite primary key was not correctly degraded "
        "to the no-tie-break fallback"
    )
    assert {r["val"] for r in rows} == {"null-wm", "has-wm"}
