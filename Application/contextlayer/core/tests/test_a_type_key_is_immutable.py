"""Renaming a type key must be refused, because a frozen bundle renders it live.

F8. The two registries are the only inputs to a served bundle that no pinning
mechanism reaches — no temporal columns, no per-revision ids — and the exporter
reads them live::

    SELECT ..., nt.key AS node_type
      FROM helix_concepts c
      JOIN helix_node_type_registry nt ON nt.id = c.node_type_id

So a rename changes what every already-frozen version renders. Making the
registries bitemporal would also fix it and costs far more, for the ability to
have two bundles disagree about what an `Entity` is — which nobody wants.

What is asserted here is the trigger's actual behaviour against PostgreSQL,
not its definition: `key` refused, everything else allowed, and the escape
hatch working for a migration that means it.

Needs PostgreSQL; skips without it. Every write is rolled back.
"""
from __future__ import annotations

import os

import pytest

_URL = os.environ.get("HELIX_DATABASE_URL") or os.environ.get("HELIX_MIGRATION_DATABASE_URL")
needs_db = pytest.mark.skipif(
    not _URL, reason="HELIX_DATABASE_URL is not set; this needs PostgreSQL."
)

REGISTRIES = ("helix_node_type_registry", "helix_edge_type_registry")


def _engine():
    import sqlalchemy as sa
    return sa.create_engine(_URL, future=True)


@needs_db
@pytest.mark.parametrize("table", REGISTRIES)
def test_renaming_a_key_is_refused(table):
    import sqlalchemy as sa

    with _engine().connect() as con:
        row = con.execute(
            sa.text(f"SELECT id, key FROM {table} LIMIT 1")  # noqa: S608
        ).first()
        if row is None:
            pytest.skip(f"{table} is empty")
        try:
            with pytest.raises(sa.exc.IntegrityError) as caught:
                con.execute(
                    sa.text(f"UPDATE {table} SET key = :k WHERE id = :i"),  # noqa: S608
                    {"k": row.key + "_renamed", "i": row.id},
                )
            assert "immutable" in str(caught.value.orig).lower()
        finally:
            con.rollback()


@needs_db
@pytest.mark.parametrize("table", REGISTRIES)
def test_the_key_actually_survives_the_attempt(table):
    """The refusal is worth nothing if the row changed anyway."""
    import sqlalchemy as sa

    eng = _engine()
    with eng.connect() as con:
        row = con.execute(
            sa.text(f"SELECT id, key FROM {table} LIMIT 1")  # noqa: S608
        ).first()
        if row is None:
            pytest.skip(f"{table} is empty")
        try:
            con.execute(
                sa.text(f"UPDATE {table} SET key = 'clobbered' WHERE id = :i"),  # noqa: S608
                {"i": row.id},
            )
        except sa.exc.IntegrityError:
            pass
        finally:
            con.rollback()

    with eng.connect() as con:
        after = con.execute(
            sa.text(f"SELECT key FROM {table} WHERE id = :i"),  # noqa: S608
            {"i": row.id},
        ).scalar()
    assert after == row.key


@needs_db
@pytest.mark.parametrize("table", REGISTRIES)
def test_renaming_the_LABEL_is_still_allowed(table):
    """The distinction that makes this liveable.

    `label` does not reach the bundle — the exporter selects `key` and nothing
    else from either registry — so renaming for display must keep working. A
    trigger that froze the whole row would be the wrong fix wearing the right
    name.
    """
    import sqlalchemy as sa

    with _engine().connect() as con:
        row = con.execute(
            sa.text(f"SELECT id, label FROM {table} LIMIT 1")  # noqa: S608
        ).first()
        if row is None:
            pytest.skip(f"{table} is empty")
        try:
            con.execute(
                sa.text(f"UPDATE {table} SET label = :l WHERE id = :i"),  # noqa: S608
                {"l": "A Renamed Label", "i": row.id},
            )
            now = con.execute(
                sa.text(f"SELECT label FROM {table} WHERE id = :i"),  # noqa: S608
                {"i": row.id},
            ).scalar()
            assert now == "A Renamed Label"
        finally:
            con.rollback()


@needs_db
def test_a_migration_that_means_it_can_still_rename():
    """The escape hatch, asserted rather than trusted.

    Without a way through, the next developer who genuinely needs to correct a
    key drops the trigger — and then nothing guards it at all.
    """
    import sqlalchemy as sa

    table = "helix_node_type_registry"
    with _engine().connect() as con:
        row = con.execute(
            sa.text(f"SELECT id, key FROM {table} LIMIT 1")  # noqa: S608
        ).first()
        if row is None:
            pytest.skip(f"{table} is empty")
        try:
            con.execute(sa.text("SET LOCAL helix.allow_type_rename = 'on'"))
            con.execute(
                sa.text(f"UPDATE {table} SET key = :k WHERE id = :i"),  # noqa: S608
                {"k": row.key + "_deliberate", "i": row.id},
            )
            now = con.execute(
                sa.text(f"SELECT key FROM {table} WHERE id = :i"),  # noqa: S608
                {"i": row.id},
            ).scalar()
            assert now == row.key + "_deliberate"
        finally:
            con.rollback()


@needs_db
def test_the_hatch_does_not_leak_into_the_next_transaction():
    """`SET LOCAL` is transaction-scoped, and this proves it here rather than
    trusting the reader to know which SET was written."""
    import sqlalchemy as sa

    table = "helix_node_type_registry"
    eng = _engine()
    with eng.connect() as con:
        con.execute(sa.text("SET LOCAL helix.allow_type_rename = 'on'"))
        con.rollback()

    with eng.connect() as con:
        row = con.execute(
            sa.text(f"SELECT id, key FROM {table} LIMIT 1")  # noqa: S608
        ).first()
        if row is None:
            pytest.skip(f"{table} is empty")
        try:
            with pytest.raises(sa.exc.IntegrityError):
                con.execute(
                    sa.text(f"UPDATE {table} SET key = 'leaked' WHERE id = :i"),  # noqa: S608
                    {"i": row.id},
                )
        finally:
            con.rollback()


@needs_db
@pytest.mark.parametrize("table", REGISTRIES)
def test_adding_a_new_type_is_unaffected(table):
    """The trigger is BEFORE UPDATE OF key. Inserting must not be caught by it —
    adding a type is the remedy this rule points people at."""
    import sqlalchemy as sa

    with _engine().connect() as con:
        cols = {
            r[0]
            for r in con.execute(
                sa.text(
                    "SELECT column_name FROM information_schema.columns "
                    " WHERE table_name = :t"
                ),
                {"t": table},
            )
        }
        org = con.execute(sa.text(f"SELECT org_id FROM {table} LIMIT 1")).scalar()  # noqa: S608
        if org is None:
            pytest.skip(f"{table} is empty")
        # `family` carries its own CHECK; `domain` is a real value. A made-up
        # one fails on that constraint and says nothing about the trigger.
        extra = ", family" if "family" in cols else ""
        extra_v = ", 'domain'" if "family" in cols else ""
        try:
            con.execute(
                sa.text(
                    f"INSERT INTO {table} (org_id, key, label{extra}) "  # noqa: S608
                    f"VALUES (:o, 'zz_test_type', 'ZZ Test'{extra_v})"
                ),
                {"o": org},
            )
            n = con.execute(
                sa.text(f"SELECT count(*) FROM {table} WHERE key = 'zz_test_type'")  # noqa: S608
            ).scalar()
            assert n == 1
        finally:
            con.rollback()
