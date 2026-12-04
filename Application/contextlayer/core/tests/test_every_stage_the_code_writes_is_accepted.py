"""Every stage the code writes must be one the database accepts.

THIS TEST EXISTS BECAUSE THREE SEPARATE CONSTRAINTS GATE ONE COLUMN, and
widening `uat` into the schema took three attempts — each failing at runtime,
on an UPDATE, after the previous fix looked complete:

    1. domain `helix_stage_t`                     dev | test | prod
    2. table  `ck_helix_product_versions_stage`   test | prod
    3. table  `ck_..._stage_not_dev`              test | prod  ← despite its name

Reading found the first. Running found the second. Running again found the
third, because the query used to look for "the" stage constraint called
`.scalar()` and silently took the first of several.

So the check is not "is constraint X correct" — that is the question that got
answered wrongly twice. It is **"does the database accept the value the code
writes"**, asked of the database, for every stage the code can write.

Needs PostgreSQL; skips without it. Writes nothing: each value is tested inside
a transaction that is rolled back.
"""
from __future__ import annotations

import os
import re
from pathlib import Path

import pytest

ROUTES = Path(__file__).resolve().parents[1] / "app" / "api" / "release_routes.py"

#: What a version row may legitimately hold. `dev` is deliberately absent —
#: Dev is the Lake itself and has no version row, which is the rule
#: `ck_..._stage_not_dev` exists to state.
#:
#: `test` is absent because there are THREE environments. It was never a
#: fourth one — it meant UAT-before-approval, and that fact now lives in
#: `approved_at`. See `test_test_is_refused_everywhere` below.
VERSION_STAGES = ("uat", "prod")

_URL = os.environ.get("HELIX_DATABASE_URL") or os.environ.get("HELIX_MIGRATION_DATABASE_URL")
needs_db = pytest.mark.skipif(
    not _URL, reason="HELIX_DATABASE_URL is not set; this needs PostgreSQL."
)


def test_the_code_only_writes_stages_this_test_knows_about():
    """Guard the guard: a new stage in the code must reach VERSION_STAGES.

    Otherwise the database test below passes while saying nothing about the
    value that was actually added.
    """
    src = ROUTES.read_text(encoding="utf-8")
    written = set(re.findall(r"SET stage = '(\w+)'", src))
    assert written, "no `SET stage = '...'` found — has the file moved?"
    unknown = written - set(VERSION_STAGES)
    assert not unknown, (
        f"release_routes.py writes stage(s) {sorted(unknown)} that this test does "
        f"not cover; add them to VERSION_STAGES so the database is asked about them"
    )


@needs_db
@pytest.mark.parametrize("stage", VERSION_STAGES)
def test_postgres_accepts_every_stage_a_version_can_hold(stage):
    """Ask the DATABASE, not the constraint definitions.

    Three constraints gate this column and a reader can see at most one of them
    at a time. An UPDATE either succeeds or it does not, and that is the only
    answer that matters.
    """
    import sqlalchemy as sa

    eng = sa.create_engine(_URL, future=True)
    with eng.connect() as con:
        row = con.execute(
            sa.text("SELECT id, stage FROM helix_product_versions LIMIT 1")
        ).first()
        if row is None:
            pytest.skip("no version row to exercise the constraints against")

        # Rolled back afterwards: the point is whether PostgreSQL ACCEPTS the
        # value, not to leave it behind. SQLAlchemy 2.0 autobegins on connect,
        # so an explicit `con.begin()` here raises InvalidRequestError.
        try:
            con.execute(
                sa.text("UPDATE helix_product_versions SET stage = :s WHERE id = :i"),
                {"s": stage, "i": row.id},
            )
        except sa.exc.IntegrityError as exc:  # pragma: no cover - the failure path
            pytest.fail(
                f"the database refuses stage={stage!r}, which the code writes: "
                f"{str(exc.orig)[:200]}"
            )
        finally:
            con.rollback()

    # And the row is untouched.
    with eng.connect() as con:
        after = con.execute(
            sa.text("SELECT stage FROM helix_product_versions WHERE id = :i"),
            {"i": row.id},
        ).scalar()
    assert after == row.stage


@needs_db
def test_dev_is_still_refused_on_a_version_row():
    """The rule `ck_..._stage_not_dev` is named for, asserted rather than read.

    Widening for `uat` must not have widened for `dev`: Dev is the Lake itself,
    and a version row claiming to be Dev would make "which version is Dev"
    answerable when it must not be.
    """
    import sqlalchemy as sa

    eng = sa.create_engine(_URL, future=True)
    with eng.connect() as con:
        row = con.execute(
            sa.text("SELECT id FROM helix_product_versions LIMIT 1")
        ).first()
        if row is None:
            pytest.skip("no version row to exercise the constraints against")
        try:
            with pytest.raises(sa.exc.IntegrityError):
                con.execute(
                    sa.text("UPDATE helix_product_versions SET stage = 'dev' WHERE id = :i"),
                    {"i": row.id},
                )
        finally:
            con.rollback()


@needs_db
def test_test_is_refused_everywhere_a_stage_is_stored():
    """`test` is gone, and the DOMAIN is what makes that true.

    Narrowing one table's CHECK would leave the word legal on the five other
    columns typed `helix_stage_t` — any future writer could put it back, and
    the fourth environment would quietly return on a surface nobody was
    watching. So this asks the domain, through every table that uses it.

    Asserted by WRITING, not by reading a constraint definition: three separate
    constraints gate this column, and reading found the wrong one twice.
    """
    import sqlalchemy as sa

    eng = sa.create_engine(_URL, future=True)
    tables = ("helix_product_versions", "helix_consumption_grants",
              "helix_ci_dev_shaped_as_a_version")
    checked = 0
    with eng.connect() as con:
        for table in tables:
            row = con.execute(sa.text(f"SELECT id FROM {table} LIMIT 1")).first()
            if row is None:
                continue
            checked += 1
            try:
                with pytest.raises(sa.exc.IntegrityError):
                    con.execute(
                        sa.text(f"UPDATE {table} SET stage = 'test' WHERE id = :i"),
                        {"i": row.id},
                    )
            finally:
                con.rollback()
    if not checked:
        pytest.skip("no rows anywhere to exercise the domain against")


@needs_db
def test_a_prod_version_cannot_claim_it_was_never_approved():
    """Prod implies the UAT gate was cleared, and the DATABASE says so.

    The old vocabulary could not express this: `prod` carried no claim about
    approval, so "promoted without ever being reviewed" was a state the schema
    permitted and only route code prevented. Now it is a CHECK, which is the
    difference between a rule and a habit.
    """
    import sqlalchemy as sa

    eng = sa.create_engine(_URL, future=True)
    with eng.connect() as con:
        row = con.execute(
            sa.text("SELECT id FROM helix_product_versions WHERE stage = 'prod' LIMIT 1")
        ).first()
        if row is None:
            pytest.skip("no prod version to exercise the constraint against")
        try:
            with pytest.raises(sa.exc.IntegrityError):
                con.execute(
                    sa.text("UPDATE helix_product_versions "
                            "   SET approved_at = NULL WHERE id = :i"),
                    {"i": row.id},
                )
        finally:
            con.rollback()
