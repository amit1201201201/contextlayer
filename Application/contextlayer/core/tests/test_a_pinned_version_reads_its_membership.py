"""A pinned version resolves by MEMBERSHIP, and survives Dev moving.

The property this pins is the one the whole versioning change exists for:

    edit a concept in Dev, and a frozen version's answer does not move.

Under the old mechanism that held only while every reader remembered a
temporal predicate — and roughly 230 places in this tree do not. Under
membership it holds because the version names its rows.

Section 3 is the one that matters: it supersedes a concept for real, inside a
rolled-back transaction, and asserts the pinned read is unchanged while the
live read has moved.

Needs PostgreSQL; skips without it. Writes nothing that survives.
"""
from __future__ import annotations

import os

import pytest

_URL = os.environ.get("HELIX_DATABASE_URL") or os.environ.get("HELIX_MIGRATION_DATABASE_URL")
needs_db = pytest.mark.skipif(
    not _URL, reason="HELIX_DATABASE_URL is not set; this needs PostgreSQL."
)


# --------------------------------------------------------------------------- #
#  1. the fragment itself
# --------------------------------------------------------------------------- #

def _coord(**kw):
    from app.graph.asof import TemporalCoordinate
    return TemporalCoordinate(**kw)


def test_a_pinned_coordinate_emits_a_membership_join():
    from app.graph.asof import temporal_sql

    sql, params = temporal_sql("c", _coord(product_version_id="v-1"))
    assert "helix_product_version_concepts" in sql
    assert params["ver"] == "v-1"


def test_the_edge_kind_uses_the_edge_member_table():
    """A site that forgets `kind` would ask the concept table about an edge id
    and match nothing at all — silently."""
    from app.graph.asof import temporal_sql

    sql, _ = temporal_sql("e", _coord(product_version_id="v-1"), kind="edge")
    assert "helix_product_version_edges" in sql
    assert "helix_product_version_concepts" not in sql


def test_an_unpinned_coordinate_is_unchanged():
    """Dev and ad-hoc as-of queries must keep the timestamp behaviour."""
    from app.graph.asof import temporal_sql

    live, _ = temporal_sql("c", _coord())
    assert "c.recorded_to IS NULL" in live
    assert "helix_product_version" not in live

    from datetime import datetime, timezone
    asof, p = temporal_sql("c", _coord(recorded_at=datetime(2026, 1, 1, tzinfo=timezone.utc)))
    assert "c.recorded_from <= :rec_at" in asof
    assert "helix_product_version" not in asof
    assert p["rec_at"].year == 2026


def test_valid_time_is_untouched_in_every_mode():
    """`effective_from/to` answers a different question and must not move."""
    from app.graph.asof import temporal_sql

    for coord in (_coord(), _coord(product_version_id="v-1")):
        sql, params = temporal_sql("c", coord)
        assert "c.effective_from IS NULL OR c.effective_from <= :val_at" in sql
        assert "c.effective_to IS NULL OR c.effective_to > :val_at" in sql
        assert "val_at" in params


def test_the_orm_twin_refuses_what_it_cannot_express():
    from app.graph.asof import temporal_predicate

    with pytest.raises(NotImplementedError):
        temporal_predicate(None, _coord(product_version_id="v-1"))


# --------------------------------------------------------------------------- #
#  2 & 3. against PostgreSQL
# --------------------------------------------------------------------------- #

def _pinned_version(con):
    import sqlalchemy as sa
    return con.execute(
        sa.text(
            """
            SELECT v.id, v.pinned_recorded_at, count(m.concept_id) AS members
              FROM helix_product_versions v
              JOIN helix_product_version_concepts m ON m.version_id = v.id
             GROUP BY v.id, v.pinned_recorded_at
             ORDER BY count(m.concept_id) DESC
             LIMIT 1
            """
        )
    ).first()


@needs_db
def test_the_pinned_read_returns_exactly_the_recorded_members():
    import sqlalchemy as sa

    from app.graph.asof import TemporalCoordinate, temporal_sql

    eng = sa.create_engine(_URL, future=True)
    with eng.connect() as con:
        v = _pinned_version(con)
        if v is None:
            pytest.skip("no version has recorded members yet")

        coord = TemporalCoordinate(recorded_at=v.pinned_recorded_at,
                                   product_version_id=v.id)
        frag, params = temporal_sql("c", coord)
        n = con.execute(
            sa.text(f"SELECT count(*) FROM helix_concepts c WHERE {frag}"),  # noqa: S608
            params,
        ).scalar()

    assert n == v.members, f"pinned read returned {n}, membership records {v.members}"


@needs_db
def test_a_frozen_version_does_not_move_when_dev_does():
    """THE PROPERTY. Supersede a concept for real; the version must not notice."""
    import sqlalchemy as sa

    from app.graph.asof import TemporalCoordinate, temporal_sql

    eng = sa.create_engine(_URL, future=True)
    with eng.connect() as con:
        v = _pinned_version(con)
        if v is None:
            pytest.skip("no version has recorded members yet")

        coord = TemporalCoordinate(recorded_at=v.pinned_recorded_at,
                                   product_version_id=v.id)
        pinned_frag, pinned_params = temporal_sql("c", coord)
        live_frag, live_params = temporal_sql("c", TemporalCoordinate.live())

        def count(frag, params):
            return con.execute(
                sa.text(f"SELECT count(*) FROM helix_concepts c WHERE {frag}"),  # noqa: S608
                params,
            ).scalar()

        before_pinned = count(pinned_frag, pinned_params)
        before_live = count(live_frag, live_params)

        # One of the version's own concepts is superseded — the exact thing a
        # steward does when they reword a definition.
        victim = con.execute(
            sa.text("SELECT concept_id FROM helix_product_version_concepts "
                    " WHERE version_id = :v LIMIT 1"),
            {"v": v.id},
        ).scalar()
        try:
            con.execute(
                sa.text("UPDATE helix_concepts SET recorded_to = now() WHERE id = :c"),
                {"c": victim},
            )
            after_pinned = count(pinned_frag, pinned_params)
            after_live = count(live_frag, live_params)
        finally:
            con.rollback()

    assert after_live == before_live - 1, (
        "the live read should have lost the superseded concept"
    )
    assert after_pinned == before_pinned, (
        f"the FROZEN version moved: {before_pinned} -> {after_pinned}. A version "
        f"that follows Dev is the defect this whole mechanism exists to prevent."
    )
