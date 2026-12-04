"""The version selector has to change the answer, or it is decoration.

A dropdown that reports "UAT" while reading Dev is worse than no dropdown: it
converts "I have not checked" into "I checked and it was fine". So the checks
here are about what the pin actually constrains, not about what the response
says it constrained.

Three properties:

* A pinned read sees the version's MEMBERSHIP and nothing else. Dev is the
  whole Lake; a version is the subset frozen into it.
* A version id belonging to another product is refused. It is client input and
  it lands directly in the temporal pin, so without this a grant could name one
  product and answer from another's frozen contents.
* Absence of a version means Dev, live — not "whatever Prod is". That fallback
  made the draft unreadable on any product that had ever been promoted, on the
  one screen built for checking drafts.
"""
from __future__ import annotations

import os
import re
from pathlib import Path

import pytest

ROUTES = Path(__file__).resolve().parents[1] / "app" / "api" / "playground_routes.py"

_URL = os.environ.get("HELIX_DATABASE_URL") or os.environ.get("HELIX_MIGRATION_DATABASE_URL")
needs_db = pytest.mark.skipif(not _URL, reason="HELIX_DATABASE_URL is not set.")


def _ask_body(*, code_only: bool = False) -> str:
    src = ROUTES.read_text(encoding="utf-8")
    start = src.index("def playground_ask(")
    body = src[start : src.index(chr(10) + "@router.", start)]
    if not code_only:
        return body
    # CODE, NOT PROSE. This file explains at length what it no longer does, and
    # a substring test over the whole function fires on the sentence describing
    # the bug as though the bug were still there. Same false positive as
    # `approval_status=` matching a search for `status=`.
    return "\n".join(
        ln for ln in body.splitlines() if not ln.lstrip().startswith("#")
    )


def test_a_version_is_verified_to_belong_to_this_product():
    body = _ask_body()
    m = re.search(
        r"SELECT id, version, stage FROM helix_product_versions\s*\"?\s*\n?\s*\"?\s*"
        r"WHERE id = :v AND product_id = :p",
        body,
    )
    assert m, (
        "the chosen version is not scoped to this product — an id from another "
        "product would pin the read to its frozen membership"
    )


def test_dev_is_not_silently_prod():
    """`or product.current_prod_version_id` is the shape of the old bug."""
    body = _ask_body(code_only=True)
    assert "current_prod_version_id" not in body, (
        "asking with no version falls back to Prod again, so the draft cannot "
        "be read on a product that has been promoted"
    )
    assert 'product_version_id=reading["version_id"]' in body, (
        "the Grant is not built from the verified choice"
    )


def test_the_grants_own_pin_is_honoured():
    """Acting-as means the grant decides. A grant pinned to 0.1.0 that answers
    from Dev is not that consumer's view."""
    body = _ask_body(code_only=True)
    assert "grant.product_version_id" in body, (
        "a consumer grant pinned to a version is ignored, so testing as that "
        "consumer shows something they would never receive"
    )


def test_the_answer_says_what_it_read():
    body = _ask_body()
    assert '"reading": reading' in body, "the response does not report the version it read"
    src = ROUTES.read_text(encoding="utf-8")
    assert '"reading": (r.package or {}).get("reading")' in src, (
        "a replayed transcript cannot tell a Dev answer from a UAT one"
    )


@needs_db
def test_a_pin_reads_membership_and_dev_reads_the_lake():
    """The load-bearing one. Everything above is about wiring; this is about
    whether the pin narrows the read at all."""
    import sqlalchemy as sa

    from app.graph.asof import TemporalCoordinate, temporal_sql

    eng = sa.create_engine(_URL, future=True)
    with eng.connect() as con:
        rows = con.execute(
            sa.text(
                "SELECT v.id, v.pinned_recorded_at, v.org_id,"
                "       (SELECT count(*) FROM helix_product_version_concepts m"
                "         WHERE m.version_id = v.id) AS members"
                "  FROM helix_product_versions v"
                " WHERE EXISTS (SELECT 1 FROM helix_product_version_concepts m"
                "                WHERE m.version_id = v.id)"
                " LIMIT 4"
            )
        ).mappings().all()
        if not rows:
            pytest.skip("no version records its contents yet")

        for r in rows:
            # `set_config`, not `SET LOCAL`: a utility statement takes no bound
            # parameter, and interpolating an org id into SQL is the one place
            # not to start.
            con.execute(
                sa.text("SELECT set_config('helix.org_id', :o, true)"),
                {"o": str(r["org_id"])},
            )

            def visible(coord):
                sql, params = temporal_sql("k", coord, kind="concept")
                return con.execute(
                    sa.text(f"SELECT count(*) FROM helix_concepts k WHERE {sql}"), params
                ).scalar()

            pinned = visible(
                TemporalCoordinate(
                    recorded_at=r["pinned_recorded_at"], product_version_id=r["id"]
                )
            )
            live = visible(TemporalCoordinate.live())

            assert pinned == r["members"], (
                f"version {r['id']} has {r['members']} concepts but a pinned read "
                f"sees {pinned} — the pin is not reading membership"
            )
            assert live >= pinned, (
                "the live Lake sees fewer concepts than a frozen subset of it, "
                "which cannot be true"
            )
