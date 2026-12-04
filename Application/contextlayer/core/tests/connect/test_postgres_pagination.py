"""Behavioural regression tests for PostgresConnector.read()'s cursor handling.

Adapted from the certification harness's `profile_conformance` read() checks
(contexthelix-ather/contextlayer-main/helix/connectors/certification/profiles.py).
The 3 capture()-behaviour checks from that suite are not ported: this connector declares
change_feed=False and has no capture() override to certify.

Two corrections vs. the certification harness's original snapshot, both required by
Task 3's cursor-handling fixes (commits 753a2e9, 71114cb, f8cab54, b3d6905):

1. The cursor for the next `read()` call is built with the real `_encode_cursor`, not a
   manual `json.dumps([str(watermark), str(key)])`. `str(None)` produces the literal string
   "None", which `read()` no longer recognises as "resume the NULL phase" — that's what the
   private `_NULL_PHASE` sentinel is for, and only `_encode_cursor` knows to substitute it.
2. Assertions target final outcomes (total row count, row identity/uniqueness) rather than
   an assumed number of `read()` calls or a call-by-call sequence. Task 3's second fix lets
   one `read()` call return rows from both the NULL-watermark phase and the non-NULL phase
   when the NULL phase is exhausted within that call's `limit` budget, so a scenario that
   once needed multiple calls may now complete in fewer — that is correct, improved
   behaviour, not something to pin a call count against.

A third, self-discovered correction (not one of the two called out in the task brief, but
required for the same reason -- the brief's snapshot doesn't match the actual current
`read()`): `test_read_returns_every_row_exactly_once`'s brief version calls `_read_all`
without a `cursor_column`. Traced against the real `read()`, no `cursor_column` means the
"no watermark column" branch runs every call -- a single stateless `SELECT * LIMIT n` with
no `ORDER BY` and no cursor advancement at all. `_read_all`'s `while not seen_empty:` loop
then never terminates whenever that fixed batch is not shorter than the requested size
(true for every size the brief tries against its 7-row table). The fix is to pass
`cursor_column="id"` -- the table's own primary key -- so `read()` does genuine keyset
pagination instead.
"""
import uuid

import pytest
from sqlalchemy import text

from app.connect.postgres import PostgresConnector, _encode_cursor

# Test database convention: tests/conftest.py's `owner_url`/`owner_engine` fixtures, which
# read HELIX_MIGRATION_DATABASE_URL (falling back to HELIX_DATABASE_URL) from the
# environment or the repo-root .env, and `pytest.skip()` cleanly rather than erroring when
# no database is reachable. `owner_engine` is used (not `app_engine`) because these fixtures
# need `CREATE SCHEMA`/`CREATE TABLE`, which the migration role has and the application role
# is not guaranteed to.
#
# (`tests/connect/test_postgres_azure.py` is NOT this convention -- it is fully
# `monkeypatch`-based and never opens a real connection, so it has no DSN to match.)


@pytest.fixture
def pg_config(owner_url):
    return {"url": owner_url}


@pytest.fixture
def pg_connector():
    return PostgresConnector()


@pytest.fixture
def pg_conn(owner_engine):
    """A throwaway schema, and a connection that is CLEAN when it goes back.

    `SET search_path` without `LOCAL` outlives the transaction and rides the
    connection back into the pool. This fixture pointed the path at a temp
    schema, dropped the schema, and returned the connection still pointing at
    it -- so the next test to borrow it could not resolve `public`, and six
    embedding tests failed with the pagination tests nowhere in their
    traceback. They pass alone and fail in a full run, which is the most
    expensive kind of failure to diagnose.

    `public` stays on the path so shared objects remain reachable, and the
    path is reset in teardown even if the body raised.
    """
    schema = f"pagetest_{uuid.uuid4().hex[:8]}"
    with owner_engine.connect() as conn:
        conn.execute(text(f'CREATE SCHEMA "{schema}"'))
        conn.execute(text(f'SET search_path TO "{schema}", public'))
        conn.commit()
        try:
            yield conn
        finally:
            conn.execute(text(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'))
            conn.execute(text("RESET search_path"))
            conn.commit()


def _read_all(connector, config, schema, table, batch_size, cursor_column=None):
    """Page through the whole table using the connector's own cursor contract, i.e. the
    caller builds the next `spec["cursor"]` from the last row it received.

    Uses the real `_encode_cursor` (not a manual `json.dumps`) so that a batch ending on a
    NULL-watermark row resumes correctly via the `_NULL_PHASE` sentinel rather than the
    literal string "None".
    """
    rows: list[dict] = []
    cursor = None
    seen_empty = False
    while not seen_empty:
        spec = {"schema_name": schema, "object": table, "limit": batch_size}
        if cursor_column:
            spec["cursor_column"] = cursor_column
            spec["cursor"] = cursor
        batch = list(connector.read(config, spec))
        if not batch:
            break
        rows.extend(batch)
        if cursor_column:
            last = batch[-1]
            cursor = _encode_cursor(last[cursor_column], last.get("id"))
        if len(batch) < batch_size:
            seen_empty = True
    return rows


def test_read_returns_every_row_exactly_once(pg_connector, pg_config, pg_conn):
    pg_conn.execute(text(
        "CREATE TABLE plain (id int PRIMARY KEY, val text)"))
    for i in range(7):
        pg_conn.execute(text("INSERT INTO plain VALUES (:i, :v)"), {"i": i, "v": f"v{i}"})
    pg_conn.commit()

    schema = pg_conn.execute(text("SELECT current_schema()")).scalar_one()

    for size in (1, 2, 6, 7):
        # cursor_column="id": the "plain" table has no timestamp column, so its own
        # primary key is the only column available for keyset pagination. Without a
        # cursor_column at all, read() takes its "no watermark column" branch -- a single
        # stateless `SELECT * LIMIT n` with no ORDER BY and no way to advance -- which
        # would make _read_all's `while not seen_empty:` loop over the *same* batch
        # forever whenever that batch is not shorter than `size` (true for every size
        # tried here, since 1/2/6/7 all divide evenly into or equal the 7-row table).
        rows = _read_all(pg_connector, pg_config, schema, "plain", size, cursor_column="id")
        assert len(rows) == 7, f"batch_size={size}: got {len(rows)} of 7"
        ids = [r["id"] for r in rows]
        assert len(ids) == len(set(ids)), f"batch_size={size}: a row was returned twice"


def test_read_survives_ties_in_the_watermark(pg_connector, pg_config, pg_conn):
    pg_conn.execute(text(
        "CREATE TABLE ties (id int PRIMARY KEY, updated_at timestamptz)"))
    # Six rows share exactly one timestamp — a bulk update's signature.
    pg_conn.execute(text(
        "INSERT INTO ties SELECT g, '2026-01-01T00:00:00Z' FROM generate_series(1, 6) g"))
    pg_conn.commit()
    schema = pg_conn.execute(text("SELECT current_schema()")).scalar_one()

    for size in (1, 2, 5):
        rows = _read_all(pg_connector, pg_config, schema, "ties", size,
                          cursor_column="updated_at")
        assert len(rows) == 6, (
            f"batch_size={size}: {6 - len(rows)} of 6 tied rows were lost"
        )


def test_read_does_not_strand_null_watermarks(pg_connector, pg_config, pg_conn):
    pg_conn.execute(text(
        "CREATE TABLE nullwm (id int PRIMARY KEY, updated_at timestamptz)"))
    pg_conn.execute(text(
        "INSERT INTO nullwm VALUES (1, NULL), (2, NULL), (3, '2026-01-01T00:00:00Z')"))
    pg_conn.commit()
    schema = pg_conn.execute(text("SELECT current_schema()")).scalar_one()

    for size in (1, 2, 3):
        rows = _read_all(pg_connector, pg_config, schema, "nullwm", size,
                          cursor_column="updated_at")
        assert len(rows) == 3, f"batch_size={size}: got {len(rows)} of 3"


def test_read_survives_a_delimiter_in_the_primary_key(pg_connector, pg_config, pg_conn):
    pg_conn.execute(text(
        "CREATE TABLE delimkey (id text PRIMARY KEY, updated_at timestamptz)"))
    pg_conn.execute(text(
        "INSERT INTO delimkey VALUES ('a|1', now()), ('b', now()), ('c', now())"))
    pg_conn.commit()
    schema = pg_conn.execute(text("SELECT current_schema()")).scalar_one()

    rows = _read_all(pg_connector, pg_config, schema, "delimkey", 1,
                      cursor_column="updated_at")
    assert len(rows) == 3, f"got {len(rows)} of 3 — a pipe in the key corrupted the cursor"


def test_read_is_resumable_from_a_cursor(pg_connector, pg_config, pg_conn):
    pg_conn.execute(text(
        "CREATE TABLE resumable (id int PRIMARY KEY, updated_at timestamptz)"))
    for i in range(5):
        pg_conn.execute(text(
            "INSERT INTO resumable VALUES (:i, now() + (:i || ' seconds')::interval)"),
            {"i": i})
    pg_conn.commit()
    schema = pg_conn.execute(text("SELECT current_schema()")).scalar_one()

    first = list(pg_connector.read(pg_config, {
        "schema_name": schema, "object": "resumable", "limit": 1,
        "cursor_column": "updated_at",
    }))
    assert len(first) == 1
    cursor = _encode_cursor(first[0]["updated_at"], first[0]["id"])

    rest = list(pg_connector.read(pg_config, {
        "schema_name": schema, "object": "resumable", "limit": 10_000,
        "cursor_column": "updated_at", "cursor": cursor,
    }))
    assert len(rest) == 4, f"resuming from a cursor returned {len(rest)}, expected 4"


def test_discover_fk_query_gates_on_select_privilege(pg_connector, pg_config, pg_conn):
    pg_conn.execute(text("CREATE TABLE t_parent (id int PRIMARY KEY)"))
    pg_conn.execute(
        text("CREATE TABLE t_child (id int PRIMARY KEY, parent_id int REFERENCES t_parent(id))")
    )
    pg_conn.commit()

    objects = pg_connector.discover(pg_config)
    child = next(o for o in objects if o.object_name == "t_child")
    assert any(fk["referred_table"] == "t_parent" for fk in child.declared_foreign_keys)
